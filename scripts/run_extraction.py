#!/usr/bin/env python3
"""主流程脚本：文档 -> 分块 -> 抽取 -> 对齐 -> 建图 -> 推理 -> 导出
支持增量更新：仅处理新增/修改的文档，复用已有图谱数据。
支持双向同步：从 Wiki Markdown 页面的修改反馈回图谱。
"""

import os
import sys
import json
import glob
import time
import copy
import hashlib
import yaml
import concurrent.futures
import threading

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from src.chunker import DocumentChunker
from src.extractor import EntityExtractor, CheckpointManager
from src.resolver import EntityResolver
from src.graph_builder import GraphBuilder
from src.inferencer import GraphInferencer
from src.visualizer import GraphVisualizer
from src.wiki_builder import WikiBuilder
from src.wiki_linter import WikiLinter
from src.wiki_sync import WikiSync
from src.incremental_tracker import IncrementalTracker
from src.vector_store import VectorStore
from src.schema_analyzer import SchemaAnalyzer

# 并发抽取时保护共享状态的锁（all_triples 累积、断点写盘、失败集合）
_extract_lock = threading.Lock()


def _process_one(extractor, vector_store, chunk, low_conf):
    """单 chunk 的抽取工作单元：RAG 检索 + 三元组抽取。供线程池并发调用。"""
    related_contexts = None
    if vector_store:
        related_contexts = vector_store.query(chunk["text"], k=3)
        related_contexts = [rc for rc in related_contexts if rc["chunk"]["id"] != chunk["id"]]
    return extractor.extract(chunk["text"], chunk["id"], related_contexts,
                             image_path=chunk.get("image_path"), low_conf_out=low_conf)


def _print_extract_progress(done_count, total, last_reported_pct):
    """按 2% 档位打印并发抽取完成度（不具体到哪个 chunk）。

    返回最近一次已打印的百分比档位，以避免重复打印。
    只在完成度跨过整数 2% 档时输出一行。
    """
    if total <= 0:
        return last_reported_pct
    pct = int(done_count * 100 / total)
    # 取整 2% 档位：2/4/6/.../100
    bucket = (pct // 2) * 2
    if bucket > last_reported_pct:
        print(f"  [进度] 已完成 {done_count}/{total} chunk ({bucket}%)", flush=True)
        return bucket
    return last_reported_pct


def _json_default(o):
    """json.dump 遇到不可序列化对象时的兜底转换。

    图谱节点属性（如 types）在内存中以 set 存储，GraphML/GEXF 原生支持，
    但 json.dump 不支持 set → 崩溃（TypeError: set is not JSON serializable）。
    这里统一把集合类转成排序后的 list（确定性、可 diff），其余兜底转 str。
    """
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    if isinstance(o, tuple):
        return list(o)
    if isinstance(o, bytes):
        return o.decode("utf-8", "replace")
    return str(o)


def _atomic_write_json(path, obj, retries=8, backoff=1.5, indent=2):
    """原子写 JSON：先写临时文件再 os.replace 落盘；对瞬时锁
    (PermissionError / OSError，如 Windows Defender 实时扫描短暂锁定大文件)
    做指数退避重试，避免整轮运行在最后一步功亏一篑。

    对 Windows WinError 5（目标文件被占用 / 只读位）额外处理：先尝试清除只读位
    并删除被占目标，若目标仍无法删除（被其他进程独占）则改用备用文件名
    (.fallback_<rand>) 落盘，保证数据绝不静默丢弃；任何失败都会清理临时文件。
    """
    import tempfile as _tf
    d = os.path.dirname(path) or "."

    def _dump_to(tmp_path):
        fd, tmp = _tf.mkstemp(dir=d, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False, indent=indent, default=_json_default)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, tmp_path)
        finally:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass

    def _fallback_save(reason):
        # 用备用名落盘保住数据；原 path 仍被锁则不动
        alt = path + ".fallback_" + os.urandom(4).hex()
        try:
            _dump_to(alt)
            print(f"  [write-fallback] {os.path.basename(path)} {reason}，"
                  f"已改存 {os.path.basename(alt)}（原文件锁释放后可手动合并）", flush=True)
            return True
        except OSError:
            return False

    last_err = None
    for attempt in range(retries):
        fd, tmp = _tf.mkstemp(dir=d, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False, indent=indent, default=_json_default)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.replace(tmp, path)
                return
            except (PermissionError, OSError) as e:
                last_err = e
                # 目标被占用/只读位：清只读并尝试删除目标，下轮重试；
                # 若目标仍删不掉（被进程独占）则立即改备用名落盘，避免整轮崩溃丢数据
                if isinstance(e, PermissionError) and os.path.exists(path):
                    try:
                        os.chmod(path, 0o666)
                    except OSError:
                        pass
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                    if os.path.exists(path) and _fallback_save("被其他进程占用"):
                        return
                if attempt < retries - 1:
                    print(f"  [write-retry] {os.path.basename(path)} 被锁({type(e).__name__})，"
                          f"{backoff * (2 ** attempt):.1f}s 后重试 ({attempt + 1}/{retries})", flush=True)
                    time.sleep(backoff * (2 ** attempt))
                    continue
        finally:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
    # 全部重试耗尽：兜底保存到备用名，绝不静默丢弃数据
    if _fallback_save("多次重试失败"):
        return
    raise last_err


class _Tee:
    """同时将输出写到多个流的 tee，用于把命令行输出同时落盘到日志文件。

    每次 write 后立即 flush，因此即使进程被 Ctrl+C 中断，
    日志文件也已包含到中断点为止的全部输出，便于定位问题。
    """

    def __init__(self, *streams):
        self._streams = list(streams)

    def write(self, data):
        for s in self._streams:
            try:
                s.write(data)
                s.flush()
            except Exception:
                pass

    def flush(self):
        for s in self._streams:
            try:
                s.flush()
            except Exception:
                pass

    def isatty(self):
        return False


def _setup_logging():
    """初始化运行日志：把所有 print 同时写入 logs/run_<时间戳>.log。"""
    log_dir = os.path.join(BASE_DIR, "logs")
    os.makedirs(log_dir, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    log_path = os.path.join(log_dir, f"run_{ts}.log")
    log_file = open(log_path, "w", encoding="utf-8")
    sys.stdout = _Tee(sys.stdout, log_file)
    return log_path


def _log_header(log_path, args):
    print("# ===== LLM Knowledge Graph Builder 运行日志 =====")
    print(f"# 时间:   {time.strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"# 日志:   {log_path}")
    print(f"# 命令:   python {' '.join(sys.argv)}")
    print(f"# CWD:    {os.getcwd()}")
    print(f"# Python: {sys.version.split()[0]}")
    print(f"# 参数:   {vars(args)}")


def _chunk_suffix(filepath):
    """返回 chunk 文件后缀"""
    base = os.path.basename(filepath)
    for ext in (".md", ".txt", ".csv", ".docx", ".xlsx", ".pptx", ".pdf",
                ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"):
        if base.endswith(ext):
            return base[: -len(ext)] + "_chunks.json"
    return base + "_chunks.json"


# 抽取/prompt 发生不兼容变更时递增此版本号，强制全量重抽
EXTRACTION_PROMPT_VERSION = "1"


def compute_config_fingerprint():
    """配置指纹：仅基于【抽取 prompt 版本号】(EXTRACTION_PROMPT_VERSION)。

    用于诊断日志与状态记录。是否强制全量重建的实际判定已改为基于
    IncrementalTracker 单独保存的 prompt_version 字段（见下方主流程），
    以便：
      - 模型/provider 切换（如 DashScope/qwen ↔ DeepSeek）【不再】触发全量
        （它只改变“用哪个 LLM 抽”，不改变抽取口径，旧三元组可复用，应走增量）；
      - 旧 incremental_state.json 无 prompt_version 字段时视为 None → 不触发全量，
        本次按增量跑并落盘当前版本号（平滑迁移）；
      - 今后仅当 prompt 版本号递增时才强制全量。
    模型差异由解析层消歧缓存自行隔离（_disambig_cache.json 按 model 分桶）。

    刻意不纳入：模型名 / provider / vision 模型；也不纳入 schema.json 内容
    （SchemaAnalyzer 运行途中会改写它，纳入会导致每次运行后指纹必变、增量形同虚设；
    schema 演进由“改文件重新抽取”自然覆盖）。
    """
    h = hashlib.sha256()
    h.update(f"prompt={EXTRACTION_PROMPT_VERSION}".encode("utf-8"))
    return h.hexdigest()


def load_existing_graph():
    """尝试从已有图文件加载图谱"""
    graphs_dir = os.path.join(BASE_DIR, "data", "graphs")
    import networkx as nx

    for filename, fmt in [
        ("knowledge_graph.graphml", "graphml"),
        ("knowledge_graph.gexf", "gexf"),
        ("knowledge_graph.json", "json"),
    ]:
        filepath = os.path.join(graphs_dir, filename)
        if os.path.exists(filepath):
            try:
                if fmt == "graphml":
                    G = nx.read_graphml(filepath)
                elif fmt == "gexf":
                    G = nx.read_gexf(filepath)
                else:
                    G = nx.node_link_graph(json.load(open(filepath, encoding="utf-8")), directed=True)

                # 恢复 types 为 set；JSON 写端会把 set 序列化为排序 list，这里兼容 list 输入，
                # 避免误把 list 当成"未知类型"而清空（往返一致）
                for node, attrs in G.nodes(data=True):
                    t = attrs.get("types", "")
                    if isinstance(t, str) and t:
                        attrs["types"] = set(x.strip() for x in t.split(",") if x.strip())
                    elif isinstance(t, (list, set, frozenset)):
                        attrs["types"] = set(t)
                    else:
                        attrs["types"] = set()

                return G
            except Exception as e:
                print(f"  Warning: Failed to load {filepath}: {e}")
                continue

    return None


def save_graph(graph, graphs_dir):
    """保存图谱到多种格式"""
    os.makedirs(graphs_dir, exist_ok=True)

    builder = GraphBuilder()
    builder.graph = graph

    graphml_path = os.path.join(graphs_dir, "knowledge_graph.graphml")
    gexf_path = os.path.join(graphs_dir, "knowledge_graph.gexf")
    json_path = os.path.join(graphs_dir, "knowledge_graph.json")

    builder.save_graphml(graphml_path)
    builder.save_gexf(gexf_path)

    import networkx as nx
    json_data = nx.node_link_data(graph)
    _atomic_write_json(json_path, json_data, indent=1)

    return graphml_path, gexf_path, json_path


def main():
    import argparse

    parser = argparse.ArgumentParser(description="知识图谱构建管线")
    parser.add_argument("--full", action="store_true", help="强制全量重建，忽略已有缓存")
    parser.add_argument("--sync-wiki", action="store_true", help="同步 Wiki 页面的修改到图谱（双向同步）")
    parser.add_argument("--wiki-only", action="store_true", help="仅同步 Wiki，跳过文档抽取管线")
    parser.add_argument("--rag", action="store_true", help="启用向量检索增强抽取（RAG上下文补充）")
    parser.add_argument("--schema-update", action="store_true", help="根据文档内容分析并更新 schema.json")
    parser.add_argument("--no-schema", action="store_true", help="跳过 schema 分析（非交互模式，不修改 schema.json）")
    parser.add_argument("--yes", action="store_true", help="自动确认所有交互提示（非交互模式）")
    parser.add_argument("--rebuild", action="store_true",
                       help="从原始三元组完整重建图谱与 Wiki（含 LLM 消歧与 Wiki 生成，覆盖 No-op 续建）")
    args = parser.parse_args()

    # ---- 初始化运行日志（同时落盘，便于回溯与定位中断点）----
    log_path = _setup_logging()
    _log_header(log_path, args)

    print("=" * 60)
    print("  LLM Knowledge Graph Builder")
    print("=" * 60)

    raw_dir = os.path.join(BASE_DIR, "data", "raw")
    chunks_dir = os.path.join(BASE_DIR, "data", "chunks")
    triples_dir = os.path.join(BASE_DIR, "data", "triples")
    graphs_dir = os.path.join(BASE_DIR, "data", "graphs")
    wiki_dir = os.path.join(BASE_DIR, "data", "wiki")

    for d in [chunks_dir, triples_dir, graphs_dir]:
        os.makedirs(d, exist_ok=True)

    # ---- 双向同步（Wiki → Graph）----
    wiki_changes_pending = False
    if args.sync_wiki or args.wiki_only:
        print("\n[Sync] Checking wiki modifications → graph...")
        entities_dir = os.path.join(wiki_dir, "entities")
        if not os.path.exists(entities_dir):
            print("  No wiki found. Skipping wiki sync.")
        elif args.wiki_only:
            existing_graph = load_existing_graph()
            if existing_graph is None:
                print("  No existing graph to sync into.")
            else:
                syncer = WikiSync(existing_graph, wiki_dir)
                sync_results = syncer.sync_all(dry_run=False)
                if sync_results:
                    print(f"  Applied {len(sync_results)} wiki change(s)")
                    save_graph(existing_graph, graphs_dir)
                else:
                    print("  No wiki changes to apply")
        else:
            print("  Deferring wiki sync — will apply after graph rebuild")
            wiki_changes_pending = True

    if args.wiki_only:
        return

    state_path = os.path.join(triples_dir, "incremental_state.json")
    tracker = IncrementalTracker(state_path)

    # 收集所有文档
    md_files = glob.glob(os.path.join(raw_dir, "**/*.md"), recursive=True)
    txt_files = glob.glob(os.path.join(raw_dir, "**/*.txt"), recursive=True)
    csv_files = glob.glob(os.path.join(raw_dir, "**/*.csv"), recursive=True)
    docx_files = glob.glob(os.path.join(raw_dir, "**/*.docx"), recursive=True)
    xlsx_files = glob.glob(os.path.join(raw_dir, "**/*.xlsx"), recursive=True)
    pptx_files = glob.glob(os.path.join(raw_dir, "**/*.pptx"), recursive=True)
    pdf_files = glob.glob(os.path.join(raw_dir, "**/*.pdf"), recursive=True)
    image_files = glob.glob(os.path.join(raw_dir, "**/*.png"), recursive=True) \
                + glob.glob(os.path.join(raw_dir, "**/*.jpg"), recursive=True) \
                + glob.glob(os.path.join(raw_dir, "**/*.jpeg"), recursive=True) \
                + glob.glob(os.path.join(raw_dir, "**/*.webp"), recursive=True) \
                + glob.glob(os.path.join(raw_dir, "**/*.bmp"), recursive=True) \
                + glob.glob(os.path.join(raw_dir, "**/*.gif"), recursive=True)
    all_files = md_files + txt_files + csv_files + docx_files + xlsx_files + pptx_files + pdf_files + image_files

    if not all_files:
        print("  No documents found in data/raw/")
        print("  Place .md, .txt, .csv, .docx, .xlsx, .pptx, .pdf or image files there and run again.")
        return

    # ---- 增量判断 ----
    new_files, modified_files, deleted_files, unchanged_files = tracker.scan(all_files)

    # 配置变更判定（v1.11.x 修订）：
    # 仅当【抽取 prompt 版本号】变化时才强制全量重建——prompt 版本递增意味着
    # 抽取逻辑/输出结构变化，新旧三元组不可比，需全量重抽。
    # 模型/provider 切换（如 DashScope/qwen ↔ DeepSeek）【不再】触发全量：
    # 它只改变“用哪个 LLM 抽”，不改变抽取口径，旧三元组可复用，应走增量；
    # 模型差异由解析层消歧缓存自行隔离（_disambig_cache.json 按 model 分桶）。
    # 迁移兼容：旧 incremental_state.json 无 prompt_version 字段 → stored_pv 为 None
    # → 不触发全量，本次按增量跑（复用既有三元组），随后落盘当前版本号。
    current_fp = compute_config_fingerprint()
    stored_fp = tracker.get_config_fingerprint()
    current_pv = EXTRACTION_PROMPT_VERSION
    stored_pv = tracker.get_prompt_version()
    config_changed = (stored_pv is not None) and (not tracker.is_first_run()) and stored_pv != current_pv
    print(f"# [config] prompt_version={current_pv} stored={stored_pv} config_changed={config_changed}")

    if args.full or tracker.is_first_run() or config_changed:
        if config_changed and not args.full and not tracker.is_first_run():
            print("\n>>> 抽取 prompt 版本已变更，放弃增量、强制全量重建")
        print("\n>>> 全量模式：处理所有文档")
        files_to_process = all_files
        incremental_mode = False
    else:
        incremental_mode = True
        files_to_process = new_files + modified_files

        print("\n>>> 增量模式：")
        for fp in new_files:
            print(f"  [+新增] {os.path.basename(fp)}")
        for fp in modified_files:
            print(f"  [~修改] {os.path.basename(fp)}")
        for abs_fp in deleted_files:
            print(f"  [-删除] {os.path.basename(tracker.state['files'][abs_fp]['path'])}")
        if unchanged_files:
            print(f"  [=不变] {len(unchanged_files)} 个文件")

        if not files_to_process and not deleted_files:
            print("  无文档变更")

    # ---- No-op / 续建 判定（基于“新鲜度”，而非仅“是否存在”）----
    # 背景：今早那次运行抽出 29186 条三元组(all_triples.json, 7/20)，却在建图前中断；
    # 而 knowledge_graph.json / resolved_triples.json / wiki 仍停在 7/8。
    # 原 No-op 只查“存在且非空”，旧图谱被当成“最新”而跳过建图——
    # 即“未能继续中断前的任务”的根因。
    # 修复原则：
    #   1) 所有产物均较三元组更新 → 真正无事可做 → No-op（0 LLM）。
    #   2) 产物过期但无文档变更：
    #        - 默认（无 --rebuild）：复用既有 resolved_triples.json 本地重建图谱（0 LLM，安全）。
    #        - 显式 --rebuild：从原始 29186 三元组完整重建（含 LLM 消歧 + Wiki，数千次调用）。
    graph_json    = os.path.join(graphs_dir, "knowledge_graph.json")
    triples_json  = os.path.join(triples_dir, "all_triples.json")
    resolved_json = os.path.join(triples_dir, "resolved_triples.json")
    wiki_index    = os.path.join(wiki_dir, "index.md")
    insights_json = os.path.join(graphs_dir, "insights.json")

    have_graph    = os.path.exists(graph_json)    and os.path.getsize(graph_json)    > 0
    have_triples  = os.path.exists(triples_json)  and os.path.getsize(triples_json)  > 0
    have_resolved = os.path.exists(resolved_json) and os.path.getsize(resolved_json) > 0
    have_wiki     = os.path.exists(wiki_index)    and os.path.getsize(wiki_index)    > 0
    have_insights = os.path.exists(insights_json) and os.path.getsize(insights_json) > 0

    def _mt(p):
        return os.path.getmtime(p) if os.path.exists(p) else 0.0

    graph_stale    = have_graph    and _mt(graph_json)    < _mt(triples_json)
    resolved_stale = have_resolved and _mt(resolved_json) < _mt(triples_json)
    wiki_stale     = have_wiki     and _mt(wiki_index)    < _mt(graph_json)
    insights_stale = have_insights and _mt(insights_json) < _mt(graph_json)
    any_stale = graph_stale or resolved_stale or wiki_stale or insights_stale

    no_doc_change = (incremental_mode and not args.full and not args.schema_update
                     and not files_to_process and not deleted_files)

    if no_doc_change:
        if have_graph and have_triples and have_wiki and have_resolved and have_insights and not any_stale:
            # 真正无事可做
            n_triples = 0
            try:
                n_triples = len(json.load(open(triples_json, encoding="utf-8")))
            except Exception:
                pass
            print("\n>>> No-op 早退：无新增/修改/删除文件，且所有产物均较三元组更新")
            print(f"    复用 {n_triples} 条已有三元组与既有图谱/知识库，跳过全部 9 步处理。")
            print(f"    本次 LLM 调用：0 次。如需强制重建，请加 --full 或 --rebuild。")
            if tracker.get_config_fingerprint() != current_fp:
                tracker.set_config_fingerprint(current_fp)
                tracker.save()
            print(f"{'=' * 60}")
            return

        if args.rebuild:
            # —— Option B：从原始三元组完整重建（忠实续建今早中断的任务）——
            print("\n>>> --rebuild：从原始三元组(29186)完整重建图谱 + Wiki（忠实续建今早中断的任务）")
            print("    ⚠️ 将执行实体消歧(LLM) 与 Wiki 生成(每实体一次 LLM，约数千次调用)。")
            print("    请确保 LLM 连接可用；Wiki 支持断点续跑（已生成页面自动跳过）。")
            print("    本次跳过抽取（无文档变更，0 次抽取 LLM），直接进入 解析→建图→推理→Wiki。")
            # 不 return：继续往下走正常流程；new_chunks 为空 → 抽取 0 次 LLM，
            # 随后 resolve(原始三元组) + build + infer + viz + wiki 全跑。
        else:
            # —— Option A：复用既有 resolved_triples.json 本地重建图谱（0 LLM，安全默认）——
            print("\n>>> 检测到产物过期（图谱/Wiki 早于三元组），但无文档变更：")
            print("    默认采用安全续建：复用既有 resolved_triples.json 本地重建图谱（0 次 LLM 调用）。")
            print("    如需从原始三元组忠实重建（含 Wiki 重生成），请加 --rebuild。")
            with open(resolved_json, "r", encoding="utf-8") as f:
                resolved_triples = json.load(f)
            builder = GraphBuilder()
            builder.build_from_triples(resolved_triples)
            stats = builder.get_stats()
            print(f"  Nodes: {stats['nodes']}, Edges: {stats['edges']}, Density: {stats['density']}")
            graphml_path, gexf_path, json_path = save_graph(builder.graph, graphs_dir)

            inferencer = GraphInferencer(builder.graph)
            insights = inferencer.get_key_insights()
            inferred_triples = inferencer.find_transitive_relations()
            inferred_output = os.path.join(triples_dir, "inferred_triples.json")
            _atomic_write_json(inferred_output, inferred_triples, retries=8, backoff=1.5)
            insights_path = os.path.join(graphs_dir, "insights.json")
            _atomic_write_json(insights_path, insights, retries=8, backoff=1.5, indent=2)

            visualizer = GraphVisualizer(builder.graph)
            visualizer.export_graphml(graphml_path)
            visualizer.export_gexf(gexf_path)
            visualizer.export_json(json_path)

            print(f"  ✓ 图谱已从既有 resolved_triples.json 本地重建（0 次 LLM）。")
            print(f"    Wiki 维持既有版本（如需重生成请加 --rebuild）。")
            if tracker.get_config_fingerprint() != current_fp:
                tracker.set_config_fingerprint(current_fp)
            if tracker.get_prompt_version() != current_pv:
                tracker.set_prompt_version(current_pv)
            tracker.save()
            print(f"{'=' * 60}")
            return


    # ---- Schema 分析（可选）----
    should_analyze = (args.schema_update or (not incremental_mode and not args.wiki_only) or (incremental_mode and files_to_process)) and not args.no_schema
    if should_analyze and not args.wiki_only:
        if args.yes or input("\n? 是否根据文档内容分析并优化 schema.json? [Y/n] ").strip().lower() in ("", "y", "yes"):
            print("\n[Schema Analysis] Analyzing documents for schema optimization...")
            analyzer = SchemaAnalyzer()
            suggestions = analyzer.analyze(files_to_process if files_to_process else all_files)
            new_schema, changes = analyzer.merge_suggestions(suggestions)
            has_changes = analyzer.show_diff(changes)
            if has_changes:
                if args.yes or input("  是否应用以上更改到 schema.json? [Y/n] ").strip().lower() in ("", "y", "yes"):
                    analyzer.update_schema(new_schema)
                    print("  Schema 已更新，将使用新 schema 进行后续抽取")
                else:
                    print("  Schema 未更改")
            else:
                print("  当前 schema 已足够覆盖文档内容")

    # ---- Step 1: Chunking ----
    print("\n[1/9] Chunking documents...")
    chunker = DocumentChunker()
    new_chunks = []

    total_files = len(files_to_process)
    skipped_files = 0
    for fi, filepath in enumerate(files_to_process, 1):
        print(f"  Chunking file {fi}/{total_files}: {os.path.basename(filepath)}", flush=True)
        try:
            chunks = chunker.chunk_file(filepath)
        except Exception as e:
            print(f"  [SKIP] 分块失败，跳过该文件: {os.path.basename(filepath)} ({type(e).__name__}: {e})", flush=True)
            skipped_files += 1
            continue
        if not chunks:
            # 不支持的格式（chunk_file 已打印 SKIP）或空内容，不写入、不计入
            skipped_files += 1
            continue
        new_chunks.extend(chunks)

        chunk_path = os.path.join(chunks_dir, _chunk_suffix(filepath))
        _atomic_write_json(chunk_path, chunks, indent=2)
    if skipped_files:
        print(f"  [跳过] {skipped_files} 个文件（不支持的格式或读取失败），已安全跳过", flush=True)

    # 增量模式核心原则：new_chunks 只装“新增/修改”文件的 chunk，
    # 即真正需要 LLM 抽取的部分。
    # 不再把未变更文件的旧 chunk 重新塞回 new_chunks——
    # 旧逻辑会重新加载全部旧 chunk 并再次走 LLM 抽取，
    # 导致无谓重抽与重复三元组，违背“增量只跑变化”的设计原则。
    # 未变更文件的三元组已存在于 all_triples.json，直接复用即可。
    print(f"  Total chunks (to extract): {len(new_chunks)}")

    # ---- RAG: 构建向量索引（可选）----
    vector_store = None
    if args.rag and new_chunks:
        from src.vector_store import VectorStore
        vs_path = os.path.join(BASE_DIR, "data", "chunks", "vector_index.json")
        vector_store = VectorStore.load(vs_path)
        if vector_store.needs_rebuild(new_chunks):
            print("\n[RAG] Building vector index for chunk semantic search...")
            vector_store = VectorStore()
            vector_store.build_index(new_chunks)
            vector_store.save(vs_path)
            print(f"  [RAG] Vector index saved ({len(new_chunks)} chunks)")
        else:
            print(f"\n[RAG] Using cached vector index ({len(vector_store.chunks)} chunks)")
            vector_store.chunks = new_chunks
    elif args.rag:
        print("\n[RAG] No chunks to index, skipping vector store")

    # ---- Step 2: Extract triples ----
    print("\n[2/9] Extracting entity-relation triples...")

    all_triples = []
    low_conf = []  # 低置信三元组：不再静默丢弃，单独导出供人工复核
    checkpoint = None          # 断点管理器（跨运行续跑；只有整轮成功才清空）
    failed_chunk_ids = set()   # 本次抽取报错的 chunk，注册增量状态时要跳过

    if incremental_mode and not args.full and not tracker.is_first_run():
        existing_path = os.path.join(triples_dir, "all_triples.json")
        if os.path.exists(existing_path):
            with open(existing_path, "r", encoding="utf-8") as f:
                all_triples = json.load(f)
            print(f"  Loaded {len(all_triples)} existing triples")

        # 删除已删除文件对应的三元组
        for abs_fp in deleted_files:
            indices = tracker.get_deleted_triple_indices(abs_fp)
            if indices:
                for idx in sorted(indices, reverse=True):
                    if 0 <= idx < len(all_triples):
                        all_triples.pop(idx)
                print(f"  Removed {len(indices)} triples from deleted file")
            tracker.unregister_file(abs_fp)

        # 删除被修改文件的旧三元组
        for filepath in modified_files:
            abs_fp = os.path.abspath(filepath)
            indices = tracker.get_deleted_triple_indices(abs_fp)
            if indices:
                for idx in sorted(indices, reverse=True):
                    if 0 <= idx < len(all_triples):
                        all_triples.pop(idx)
                print(f"  Removed {len(indices)} old triples from modified file")
            tracker.unregister_file(abs_fp)

        # 仅对新 chunks 做 LLM 抽取（断点续跑）
        if new_chunks:
            checkpoint_path = os.path.join(triples_dir, "extraction_checkpoint.json")
            checkpoint = CheckpointManager(checkpoint_path)
            if checkpoint.exists():
                done_count = checkpoint.get_done_count()
                print(f"  Found checkpoint: {done_count}/{len(new_chunks)} chunks done, resuming...")
            checkpoint.init_run(len(new_chunks))

            extractor = EntityExtractor()
            concurrency = int(extractor.llm_config.get("extraction", {}).get("concurrency", 1))
            todo = [c for c in new_chunks if not checkpoint.is_done(c["id"])]
            # 续跑：把已完成 chunk 的已存三元组重新注入，避免静默丢失。
            # 幂等去重：增量模式下 all_triples 已从 all_triples.json 加载（588-593），
            # 上次中断的位置可能不同——若整轮曾落盘成功则该 chunk 三元组已含于加载数据，
            # 直接 extend 会造成重复注入（重复边 + file_triple_indices 索引错位）。
            # 因此先移除 old triples（按 source_chunk == chunk id 精确匹配），再注入，
            # 保证任意断点位置多次重跑都不会产生重复。
            done_chunk_ids = {c["id"] for c in new_chunks if checkpoint.is_done(c["id"])}
            if done_chunk_ids:
                all_triples[:] = [
                    t for t in all_triples
                    if t.get("source_chunk") not in done_chunk_ids
                ]
                for c in new_chunks:
                    if checkpoint.is_done(c["id"]):
                        stored = checkpoint.data.get("processed", {}).get(c["id"], [])
                        all_triples.extend(stored)

            if not todo:
                print(f"  All {len(new_chunks)} chunks already done, skipping extraction")
            elif concurrency <= 1:
                for i, chunk in enumerate(todo):
                    print(f"  Extracting chunk {i+1}/{len(new_chunks)}: {chunk['id']}")
                    try:
                        triples = _process_one(extractor, vector_store, chunk, low_conf)
                        with _extract_lock:
                            all_triples.extend(triples)
                            checkpoint.add_result(chunk["id"], triples)
                    except Exception as e:
                        print(f"  ERROR on chunk {chunk['id']}: {e}")
                        with _extract_lock:
                            failed_chunk_ids.add(chunk["id"])
            else:
                print(f"  Extracting {len(todo)}/{len(new_chunks)} chunks (concurrency={concurrency})...")
                done_count = 0
                last_reported_pct = 0
                with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as ex:
                    fut_map = {ex.submit(_process_one, extractor, vector_store, c, low_conf): c for c in todo}
                    for fut in concurrent.futures.as_completed(fut_map):
                        chunk = fut_map[fut]
                        try:
                            triples = fut.result()
                            with _extract_lock:
                                all_triples.extend(triples)
                                checkpoint.add_result(chunk["id"], triples)
                        except Exception as e:
                            print(f"  ERROR on chunk {chunk['id']}: {e}")
                            with _extract_lock:
                                failed_chunk_ids.add(chunk["id"])
                        done_count += 1
                        last_reported_pct = _print_extract_progress(
                            done_count, len(todo), last_reported_pct
                        )
            print(f"  Incremental extraction finished (see checkpoint for done count)")
        else:
            print("  No new chunks to extract")
            print(f"  ✓ 无新增/修改文件，直接复用 {len(all_triples)} 条已有三元组，跳过抽取（本次 0 次 LLM 调用）")
    else:
        checkpoint_path = os.path.join(triples_dir, "extraction_checkpoint.json")
        checkpoint = CheckpointManager(checkpoint_path)
        if checkpoint.exists():
            done_count = checkpoint.get_done_count()
            print(f"  Found checkpoint: {done_count}/{len(new_chunks)} chunks done, resuming...")
        checkpoint.init_run(len(new_chunks))

        extractor = EntityExtractor()
        concurrency = int(extractor.llm_config.get("extraction", {}).get("concurrency", 1))
        todo = [c for c in new_chunks if not checkpoint.is_done(c["id"])]
        # 续跑：把已完成 chunk 的已存三元组重新注入，避免静默丢失
        for c in new_chunks:
            if checkpoint.is_done(c["id"]):
                stored = checkpoint.data.get("processed", {}).get(c["id"], [])
                all_triples.extend(stored)

        if not todo:
            print(f"  All {len(new_chunks)} chunks already done, skipping extraction")
        elif concurrency <= 1:
            for i, chunk in enumerate(todo):
                print(f"  Extracting chunk {i+1}/{len(new_chunks)}: {chunk['id']}")
                try:
                    triples = _process_one(extractor, vector_store, chunk, low_conf)
                    with _extract_lock:
                        all_triples.extend(triples)
                        checkpoint.add_result(chunk["id"], triples)
                except Exception as e:
                    print(f"  ERROR on chunk {chunk['id']}: {e}")
                    with _extract_lock:
                        failed_chunk_ids.add(chunk["id"])
        else:
            print(f"  Extracting {len(todo)}/{len(new_chunks)} chunks (concurrency={concurrency})...")
            done_count = 0
            last_reported_pct = 0
            with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as ex:
                fut_map = {ex.submit(_process_one, extractor, vector_store, c, low_conf): c for c in todo}
                for fut in concurrent.futures.as_completed(fut_map):
                    chunk = fut_map[fut]
                    try:
                        triples = fut.result()
                        with _extract_lock:
                            all_triples.extend(triples)
                            checkpoint.add_result(chunk["id"], triples)
                    except Exception as e:
                        print(f"  ERROR on chunk {chunk['id']}: {e}")
                        with _extract_lock:
                            failed_chunk_ids.add(chunk["id"])
                    done_count += 1
                    last_reported_pct = _print_extract_progress(
                        done_count, len(todo), last_reported_pct
                    )
        print(f"  Extraction finished (see checkpoint for done count)")
        # 注意：此处【不】调用 checkpoint.clear()，
        # 以便 LLM 连接中断后，断点文件保留、下次运行可从中断处续跑。
        # 仅当整轮管线成功完成后，才在文末统一清空。

    # 保存全量三元组（原子写 + 瞬时锁重试，防止 Defender 等短暂锁文件导致崩溃）
    triples_output = os.path.join(triples_dir, "all_triples.json")
    clean_triples = [{k: v for k, v in t.items() if k != "_idx"} for t in all_triples]
    _atomic_write_json(triples_output, clean_triples, retries=8, backoff=1.5)
    print(f"  ✓ 已写入 {triples_output}（{len(clean_triples)} 条三元组）")

    print(f"  Total triples: {len(all_triples)}")

    # 低置信三元组单独导出（供人工复核，不再静默丢弃）
    if low_conf:
        low_conf_path = os.path.join(triples_dir, "low_confidence.json")
        clean_low = [{k: v for k, v in t.items() if k != "_idx"} for t in low_conf]
        _atomic_write_json(low_conf_path, clean_low, retries=8, backoff=1.5)
        print(f"  Low-confidence triples (review): {len(low_conf)} → {low_conf_path}")

    if not all_triples:
        print("  ⚠️ 未抽取到任何三元组（很可能 LLM 连接失败）。")
        print("     断点文件 extraction_checkpoint.json 已保留，修复连接后重跑")
        print("     将自动从已完成的 chunk 之后继续，无需从头开始。")
        return

    # ---- Step 3: Entity resolution ----
    print("\n[3/9] Resolving entities...")
    resolver = EntityResolver()
    resolved_triples = resolver.resolve(all_triples, progress=True)

    resolved_output = os.path.join(triples_dir, "resolved_triples.json")
    _atomic_write_json(resolved_output, resolved_triples, retries=8, backoff=1.5)
    print(f"  Resolved {len(all_triples)} triples → {len(resolved_triples)} resolved")

    # ---- Step 4: Build graph ----
    print("\n[4/9] Building knowledge graph...")
    builder = GraphBuilder()
    builder.build_from_triples(resolved_triples)
    stats = builder.get_stats()
    print(f"  Nodes: {stats['nodes']}, Edges: {stats['edges']}, Density: {stats['density']}")

    graphml_path, gexf_path, json_path = save_graph(builder.graph, graphs_dir)

    # ---- Step 5: Inference ----
    print("\n[5/9] Running graph inference...")
    inferencer = GraphInferencer(builder.graph)
    insights = inferencer.get_key_insights()

    print(f"  Key entities (by PageRank):")
    for item in insights.get("key_entities", [])[:5]:
        print(f"    - {item['entity']} (PageRank: {item['pagerank']})")
    print(f"  Communities found: {insights.get('community_count', 0)}")

    inferred_triples = inferencer.find_transitive_relations()
    inferred_output = os.path.join(triples_dir, "inferred_triples.json")
    _atomic_write_json(inferred_output, inferred_triples, retries=8, backoff=1.5)
    print(f"  Inferred triples: {len(inferred_triples)}")

    insights_path = os.path.join(graphs_dir, "insights.json")
    _atomic_write_json(insights_path, insights, retries=8, backoff=1.5, indent=2)

    # ---- Step 6: Visualization ----
    print("\n[6/9] Exporting visualization files...")
    visualizer = GraphVisualizer(builder.graph)
    visualizer.export_graphml(graphml_path)
    visualizer.export_gexf(gexf_path)
    visualizer.export_json(json_path)

    summary = visualizer.summary()
    print(f"\n  Graph Summary:")
    print(f"    Nodes: {summary['total_nodes']}")
    print(f"    Edges: {summary['total_edges']}")
    print(f"    Density: {summary['density']}")
    print(f"    Connected: {summary['is_connected']}")

    # ---- Step 7: Wiki ----
    print("\n[7/9] Compiling Markdown Knowledge Base...")
    wiki_builder = WikiBuilder(builder.graph, wiki_dir)
    # 增量/全量模式均基于断点续跑：加载已有 checkpoint、跳过已生成页面，
    # 仅对新增/变更的实体生成 Wiki——避免每次增量都重算全部 ~12000 页（数千次 LLM 调用）。
    # 仅 --rebuild 时 force=True 清空 checkpoint 并全量重生成。
    wiki_builder.compile(resume=True, force=args.rebuild)

    # ---- Step 8: Wiki Lint ----
    print("\n[8/9] Running wiki lint checks...")
    linter = WikiLinter(builder.graph, wiki_dir)
    lint_report = linter.lint()
    linter.save_report()

    # ---- Step 9: Apply deferred wiki sync ----
    if wiki_changes_pending:
        print("\n[9/9] Applying deferred wiki changes to new graph...")
        syncer = WikiSync(builder.graph, wiki_dir)
        sync_results = syncer.sync_all(dry_run=False)
        if sync_results:
            print(f"  Applied {len(sync_results)} wiki change(s)")
            save_graph(builder.graph, graphs_dir)
        else:
            print("  No wiki changes to apply")

    # ---- 更新增量状态 ----
    chunk_to_file = {}
    for chunk in new_chunks:
        chunk_to_file[chunk["id"]] = chunk.get("source", "")

    file_triple_indices = {}
    for idx, t in enumerate(all_triples):
        src_chunk = t.get("source_chunk", "")
        src_file = chunk_to_file.get(src_chunk, "")
        if src_file:
            file_triple_indices.setdefault(src_file, []).append(idx)

    # 本次抽取报错的 chunk 所属文件，不要标记为“已完成”，
    # 下次运行会因哈希未变而进入 unchanged / 因无记录而重新抽取，从而重试。
    failed_files = {
        c.get("source", "")
        for c in new_chunks
        if c["id"] in failed_chunk_ids
    }

    target_files = all_files if not incremental_mode else files_to_process
    for filepath in target_files:
        if os.path.basename(filepath) in failed_files:
            print(f"  [跳过注册] {os.path.basename(filepath)} — 本次抽取失败，保留待重试")
            continue
        file_chunks = [c for c in new_chunks if c.get("source") == os.path.basename(filepath)]
        chunk_ids = [c["id"] for c in file_chunks]
        triple_indices = file_triple_indices.get(os.path.basename(filepath), [])
        tracker.register_file(filepath, chunk_ids, triple_indices)

    tracker.set_config_fingerprint(current_fp)
    if tracker.get_prompt_version() != current_pv:
        tracker.set_prompt_version(current_pv)
    tracker.save()

    # 整轮管线成功完成，清空断点（失败时不会走到这里，断点保留供续跑）
    if checkpoint is not None:
        checkpoint.clear()
    mode_label = "增量" if incremental_mode else "全量"
    print(f"\n  [{mode_label}模式] 增量状态已保存")

    print(f"\n{'=' * 60}")
    print("  Done! Output files:")
    print(f"    GraphML: {graphml_path}")
    print(f"    GEXF:    {gexf_path}")
    print(f"    JSON:    {json_path}")
    print(f"    Insights:{insights_path}")
    print(f"    Wiki:    {wiki_dir}/")
    print(f"    Lint:    {wiki_dir}/lint_report.json")
    print(f"  Open GraphML/GEXF in Gephi or Neo4j Browser for visualization.")
    print(f"  Open {wiki_dir}/index.md in Obsidian/VS Code for browsing.")
    print(f"  Run 'python scripts/sync_wiki_to_graph.py' to sync wiki edits back.")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    try:
        exit_code = main()
        sys.exit(exit_code if isinstance(exit_code, int) else 0)
    except KeyboardInterrupt:
        import traceback
        print("\n[!] 已被用户中断 (KeyboardInterrupt)。日志已落盘，可据此定位中断点。")
        traceback.print_exc(file=sys.stdout)
        sys.exit(130)
    except Exception:
        import traceback
        print("\n[!] 运行异常终止。日志已落盘，可据此回溯问题。")
        traceback.print_exc(file=sys.stdout)
        sys.exit(1)
