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
import yaml

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from src.chunker import DocumentChunker
from src.extractor import EntityExtractor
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
from src.identity import extraction_config_fingerprint
from src.extraction_pipeline import (
    _print_progress as _print_extract_progress,
    run_incremental_extraction,
)
from src.schema_paths import resolve_schema_path
from src.relation_model import normalize_graph_relations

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


# 抽取/prompt 发生不兼容变更时递增此版本号，强制全量重抽
EXTRACTION_PROMPT_VERSION = "1"


def compute_config_fingerprint(chunking_config=None, llm_config=None, schema=None, rag=False):
    """影响抽取结果的配置指纹（prompt/Schema/分块/模型/抽取参数）。"""
    if chunking_config is None:
        with open(os.path.join(BASE_DIR, "config", "chunking_config.yaml"), encoding="utf-8") as f:
            chunking_config = (yaml.safe_load(f) or {}).get("chunking", {})
    if llm_config is None:
        with open(os.path.join(BASE_DIR, "config", "llm_config.yaml"), encoding="utf-8") as f:
            llm_config = yaml.safe_load(f) or {}
    if schema is None:
        with open(resolve_schema_path(), encoding="utf-8") as f:
            schema = json.load(f)
    return extraction_config_fingerprint(
        EXTRACTION_PROMPT_VERSION,
        chunking_config=chunking_config,
        llm_config=llm_config,
        schema=schema,
        extra={"rag": bool(rag)},
    )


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

                normalize_graph_relations(G)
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
    tracker = IncrementalTracker(state_path, root=raw_dir)
    chunker = DocumentChunker()
    extractor = EntityExtractor()
    current_schema = extractor.schema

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
    all_files = sorted(set(
        md_files + txt_files + csv_files + docx_files + xlsx_files
        + pptx_files + pdf_files + image_files
    ))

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
    current_fp = compute_config_fingerprint(
        chunking_config=chunker.config,
        llm_config=extractor.llm_config,
        schema=current_schema,
        rag=args.rag,
    )
    stored_fp = tracker.get_config_fingerprint()
    current_pv = EXTRACTION_PROMPT_VERSION
    stored_pv = tracker.get_prompt_version()
    if tracker.was_migrated:
        # v1 状态没有新指纹语义，先按 prompt 版本迁移；本次成功后写入新指纹。
        config_changed = (stored_pv is not None and not tracker.is_first_run()
                          and stored_pv != current_pv)
    else:
        config_changed = (stored_fp is not None and not tracker.is_first_run()
                          and stored_fp != current_fp)
    print(
        f"# [config] prompt_version={current_pv} stored={stored_pv} "
        f"fingerprint={current_fp[:12]} stored={str(stored_fp)[:12]} "
        f"config_changed={config_changed}"
    )

    if args.full or tracker.is_first_run() or config_changed:
        if config_changed and not args.full and not tracker.is_first_run():
            print("\n>>> 抽取配置指纹已变更（prompt/Schema/分块/模型/抽取参数），放弃增量、强制全量重建")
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
        for rec in deleted_files:
            print(f"  [-删除] {rec.get('path', rec.get('doc_id', ''))}")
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
                tracker.set_prompt_version(current_pv)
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
    schema_changed = False
    should_analyze = (
        args.schema_update
        or (not incremental_mode and not args.wiki_only)
        or (incremental_mode and files_to_process)
    ) and not args.no_schema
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
                    schema_changed = True
                    current_schema = new_schema
                    print("  Schema 已更新，将使用新 schema 进行后续抽取")
                else:
                    print("  Schema 未更改")
            else:
                print("  当前 schema 已足够覆盖文档内容")

    if schema_changed:
        extractor = EntityExtractor()
        current_schema = extractor.schema
        current_fp = compute_config_fingerprint(
            chunking_config=chunker.config,
            llm_config=extractor.llm_config,
            schema=current_schema,
            rag=args.rag,
        )
        if incremental_mode and not tracker.is_first_run():
            print("\n>>> Schema 已变化，旧三元组不可复用，转为全量重建")
            incremental_mode = False
            files_to_process = all_files

    # ---- Step 1/2: Chunking + Extraction ----
    print("\n[1/9] Chunking documents...")
    print("\n[2/9] Extracting entity-relation triples...")
    low_conf = []

    def _prepare_vector_store(new_chunks):
        if not args.rag or not new_chunks:
            print("\n[RAG] No chunks to index, skipping vector store")
            return None
        from src.vector_store import VectorStore
        vs_path = os.path.join(BASE_DIR, "data", "chunks", "vector_index.json")
        store = VectorStore.load(vs_path)
        if store.needs_rebuild(new_chunks):
            print("\n[RAG] Building vector index for chunk semantic search...")
            store = VectorStore()
            store.build_index(new_chunks)
            store.save(vs_path)
            print(f"  [RAG] Vector index saved ({len(new_chunks)} chunks)")
        else:
            print(f"\n[RAG] Using cached vector index ({len(store.chunks)} chunks)")
            store.chunks = new_chunks
        return store

    removed_doc_ids = {rec["doc_id"] for rec in deleted_files}
    if incremental_mode:
        for filepath in modified_files:
            removed_doc_ids.add(tracker.doc_id_for(filepath))

    concurrency = int(extractor.llm_config.get("extraction", {}).get("concurrency", 1))
    extraction_result = run_incremental_extraction(
        tracker=tracker,
        chunker=chunker,
        extractor=extractor,
        files_to_process=files_to_process,
        chunks_dir=chunks_dir,
        triples_dir=triples_dir,
        config_fingerprint=current_fp,
        full_rebuild=not incremental_mode,
        removed_doc_ids=removed_doc_ids,
        write_json=_atomic_write_json,
        vector_store_factory=_prepare_vector_store if args.rag else None,
        concurrency=concurrency,
        low_conf=low_conf,
    )
    all_triples = extraction_result["triples"]
    failed_chunk_ids = extraction_result["failed_chunk_ids"]
    checkpoint = extraction_result["checkpoint"]
    if extraction_result["skipped_doc_ids"]:
        print(f"  [跳过] {len(extraction_result['skipped_doc_ids'])} 个文件（格式不支持、空内容或读取失败）")
    print(f"  Total chunks: {len(extraction_result['chunks'])}")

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

    # 文档注册已由抽取层按 doc_id/triple_id 完成；这里只提交配置元数据。
    tracker.set_config_fingerprint(current_fp)
    if tracker.get_prompt_version() != current_pv:
        tracker.set_prompt_version(current_pv)
    tracker.save()

    # 整轮管线成功且没有失败 chunk 时才清空断点；否则失败/部分成功的
    # chunk 结果仍可安全续跑（抽取层按稳定身份去重，不会重复追加）。
    if checkpoint is not None:
        if failed_chunk_ids:
            print(f"  [checkpoint] {len(failed_chunk_ids)} 个 chunk 失败，保留断点供重试")
        else:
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
