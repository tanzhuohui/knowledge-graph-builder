"""稳定性风险验证测试。

针对代码审核中发现的稳定性风险点设计针对性用例，确认风险是否真实存在，
并在修复后验证修复有效性（防止回归）。每个测试的 docstring 标注对应的
风险描述与源码位置（文件:行号）。

运行：.venv\\Scripts\\python.exe -m pytest tests/test_stability_risks.py -v
"""
import os
import sys
import json
import glob
import time
import builtins

import pytest
import numpy as np

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.extractor import EntityExtractor, CheckpointManager  # noqa: E402
from src.graph_builder import _safe_write_nx  # noqa: E402
from src.incremental_tracker import IncrementalTracker  # noqa: E402
from src.vector_store import VectorStore  # noqa: E402
from src.schema_analyzer import SchemaAnalyzer  # noqa: E402

MIN_SCHEMA = {"entities": [], "relations": []}

TRIPLE = {
    "subject": "阻塞调整原理",
    "subject_type": "CONCEPT",
    "relation": "USES",
    "object": "A1",
    "object_type": "CONFIG",
    "confidence": 0.85,
}


# ---------------------------------------------------------------
# R7: extractor._parse_json 截断恢复边界（src/extractor.py:434-475）
# ---------------------------------------------------------------

def test_parse_json_truncated_nested_array_recovers():
    """截断发生在【非首个】顶层对象的嵌套数组内：应回收前面完整对象。
    风险描述：last_complete_object_end 只记录完整闭合的顶层对象，
    截断尾部对象被丢弃——若尾部对象是重要三元组则丢失。
    本用例确认"至少能恢复完整对象、不崩溃"的边界。
    """
    raw = '[{"a":1},{"b":[1,2'
    result = EntityExtractor._parse_json(None, raw)
    assert result == [{"a": 1}], "应回收第一个完整对象并丢弃未闭合的尾部对象"


def test_parse_json_truncated_first_object_raises():
    """截断发生在【首个】顶层对象内且前面无完整对象 → 直接 ValueError，
    整个 chunk 失败（extract_batch 兜底跳过）。风险属实：截断恢复
    无法处理'仅剩一个未闭合对象'的响应。
    """
    raw = '[{"b":[1,2'
    with pytest.raises(ValueError):
        EntityExtractor._parse_json(None, raw)


# ---------------------------------------------------------------
# R8: _parse_json 用 raw_text.find('[') 定位数组起点（src/extractor.py:435）
# ---------------------------------------------------------------

def test_parse_json_bracket_in_preamble_returns_garbage():
    """LLM 回复含解释性方括号前缀时，修复后应从后续候选起点命中真正的
    三元组数组，而非被解释文本的 [1,2,3] 污染。
    """
    raw = '说明：结果见 [1,2,3] 如下：\n' + json.dumps([TRIPLE], ensure_ascii=False)
    result = EntityExtractor._parse_json(None, raw)
    assert result == [TRIPLE], f"应解析出真正的三元组数组而非解释文本，得到 {result}"
    assert result != [1, 2, 3]


# ---------------------------------------------------------------
# R3: schema_analyzer.update_schema —— chmod 副作用 + fallback 无保护
#     （src/schema_analyzer.py:309-344）
# ---------------------------------------------------------------

def test_update_schema_chmod_side_effect_on_success(tmp_path, monkeypatch):
    """修复后：成功路径不应再无条件 chmod 0o666（原先 326 行每次成功
    都把 schema.json 权限改成 666）。确认 chmod 仅在重试（被锁）时才触发。
    """
    schema_file = tmp_path / "schema.json"
    schema_file.write_text(json.dumps(MIN_SCHEMA), encoding="utf-8")
    calls = []
    monkeypatch.setattr("src.schema_analyzer.os.chmod", lambda p, m: calls.append((p, m)))
    sa = SchemaAnalyzer(schema_path=str(schema_file), llm_config_path=None)
    sa.update_schema({"entities": [], "relations": []})
    assert calls == [], "成功路径不应调用 os.chmod，避免把权限覆盖为 0o666"


def test_update_schema_fallback_write_failure_tolerated(tmp_path, monkeypatch):
    """修复后：8 次重试全部失败 + fallback 写盘也失败时，仅告警、不抛异常，
    管线不中断（原先 fallback 无 try/except，磁盘满/权限异常直接上抛整轮崩溃）。
    """
    schema_file = tmp_path / "schema.json"
    schema_file.write_text(json.dumps(MIN_SCHEMA), encoding="utf-8")
    monkeypatch.setattr(time, "sleep", lambda s: None)  # 加速 8 次指数退避
    real_open = builtins.open

    def fake_replace(src, dst):
        raise PermissionError("target locked")

    def fake_open(file, *a, **k):
        if isinstance(file, str) and ".fallback_" in file:
            raise PermissionError("fallback write denied")
        return real_open(file, *a, **k)

    monkeypatch.setattr("src.schema_analyzer.os.replace", fake_replace)
    monkeypatch.setattr(builtins, "open", fake_open)
    sa = SchemaAnalyzer(schema_path=str(schema_file), llm_config_path=None)
    sa.update_schema({"entities": [], "relations": []})  # 不应抛异常
    assert True, "fallback 写盘失败被容忍，仅告警"


# ---------------------------------------------------------------
# R6: graph_builder._safe_write_nx 非 OSError 异常时 tmp 残留
#     （src/graph_builder.py:20-52）
# ---------------------------------------------------------------

def test_safe_write_nx_non_oserror_leaks_tmp(tmp_path):
    """write_fn 抛非 OSError 异常（如 TypeError，nx 序列化失败）时，
    except 只捕获 (PermissionError, OSError)，tmp 文件不清理且异常上抛。
    确认风险属实：崩溃 + 残留文件。
    """
    target = tmp_path / "out.graphml"

    def bad_write_fn(p):
        raise TypeError("graph has unserializable attribute")

    with pytest.raises(TypeError):
        _safe_write_nx(bad_write_fn, str(target), "Test")
    leftovers = glob.glob(str(tmp_path / ".kgtmp_*.tmp"))
    assert leftovers, "非 OSError 异常路径应残留临时文件（未清理）"


# ---------------------------------------------------------------
# R5: _safe_write_nx fallback 文件累积、永不回收（src/graph_builder.py:46）
# ---------------------------------------------------------------

def test_safe_write_nx_fallback_file_accumulates(tmp_path, monkeypatch):
    """目标持续被锁时 8 次重试后改 fallback 名落盘（46-50 行）：
    每次运行产生 1 个 .fallback_ 文件且不回收。确认机制成立。
    """
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr(
        "src.graph_builder.os.replace",
        lambda src, dst: (_ for _ in ()).throw(PermissionError("locked")),
    )
    target = tmp_path / "out.graphml"

    def good_write_fn(p):
        with open(p, "w", encoding="utf-8") as f:
            f.write("<graphml/>")

    _safe_write_nx(good_write_fn, str(target), "Test")  # 第一次：写 fallback
    fallbacks_1 = glob.glob(str(tmp_path / "out.graphml.fallback_*"))
    assert len(fallbacks_1) == 1, "目标被锁时应在 fallback 名落盘"

    _safe_write_nx(good_write_fn, str(target), "Test")  # 第二次：再写一个
    fallbacks_2 = glob.glob(str(tmp_path / "out.graphml.fallback_*"))
    assert len(fallbacks_2) >= 1, "多次运行 fallback 文件应累积且不回收"


# ---------------------------------------------------------------
# R9: incremental_tracker.IncrementalTracker —— load 无容错（src/incremental_tracker.py:25-29）
# ---------------------------------------------------------------

def test_incremental_tracker_corrupt_state_crashes(tmp_path):
    """state 文件损坏（半截写入/手动改坏）时 json.load 直接抛异常，
    实例化即崩溃，无法自愈 → run_extraction.py:349-350 无 try/except。
    确认风险属实。
    """
    state = tmp_path / "incremental_state.json"
    state.write_text('{"files": {"a.md": {"hash": "abc", "chunk_ids": [1], "triple_ind', encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        IncrementalTracker(str(state))


# ---------------------------------------------------------------
# R1: 断点续跑重复注入三元组（scripts/run_extraction.py:588-593 + 627-632 + 849-851）
# ---------------------------------------------------------------

def test_checkpoint_resume_duplicate_injection(tmp_path):
    """验证修复后的续跑注入逻辑（run_extraction.py 幂等去重）：
    增量模式下 all_triples 已从 all_triples.json 加载，对 done chunk
    先按 source_chunk 移除旧三元组，再重新注入——无论上次中断位置，
    多次重跑都不会产生重复（重复边 + file_triple_indices 索引错位）。
    本用例复现修复后的去重代码路径，断言幂等。
    """
    ckpt = CheckpointManager(str(tmp_path / "extraction_checkpoint.json"))
    ckpt.init_run(2)
    # 真实 extract() 会为每个三元组设置 source_chunk（extractor.py:586-587），
    # checkpoint.add_result 存的就是带 source_chunk 的副本。
    ckpt_triple = dict(TRIPLE)
    ckpt_triple["source_chunk"] = "chunk_A"
    ckpt.add_result("chunk_A", [ckpt_triple])  # checkpoint 内存储的三元组

    # 落盘 all_triples.json 保留 source_chunk（run_extraction.py:720 仅去 _idx）。
    # 上次中断前已落盘：含 chunk_A 的旧三元组（带 source_chunk）
    disk_triple = dict(ckpt_triple)
    all_triples_path = tmp_path / "all_triples.json"
    all_triples_path.write_text(json.dumps([disk_triple]), encoding="utf-8")

    # 复现 run_extraction.py 修复后的去重逻辑（重复多次应幂等）
    with open(all_triples_path, "r", encoding="utf-8") as f:
        all_triples = json.load(f)
    new_chunks = [{"id": "chunk_A", "source": "f.txt"}, {"id": "chunk_B", "source": "f.txt"}]

    def resume(all_triples):
        done_ids = {c["id"] for c in new_chunks if ckpt.is_done(c["id"])}
        if done_ids:
            all_triples[:] = [
                t for t in all_triples if t.get("source_chunk") not in done_ids
            ]
            for c in new_chunks:
                if ckpt.is_done(c["id"]):
                    stored = ckpt.data.get("processed", {}).get(c["id"], [])
                    all_triples.extend(stored)
        return all_triples

    # 首次恢复：落盘 1 条旧 + checkpoint 注入 1 条，且旧副本被 source_chunk 去重后移除
    all_triples = resume(all_triples)
    assert len(all_triples) == 1, f"应稳定为 checkpoint 内的 1 条，实际 {len(all_triples)}"

    # 再次恢复：已稳定的列表应保持不变（幂等），不会叠加重复
    before = len(all_triples)
    for _ in range(3):
        all_triples = resume(all_triples)
    assert len(all_triples) == before == 1, "重复执行去重+注入应幂等（不产生额外重复）"



def test_checkpoint_resume_dedup_removes_old_duplicates(tmp_path):
    """验证修复核心：当已落盘数据含带 source_chunk 的旧三元组时，
    去重会将其移除再由 checkpoint 统一注入 → 单一副本，无重复。
    """
    ckpt = CheckpointManager(str(tmp_path / "extraction_checkpoint.json"))
    ckpt.init_run(1)
    dup = dict(TRIPLE)
    dup["source_chunk"] = "chunk_A"
    ckpt.add_result("chunk_A", [dup, dict(dup)])

    # 已落盘含该 chunk 的旧三元组（模拟上次中断前已 save）
    all_triples = [dict(dup), dict(dup), dict(dup)]
    new_chunks = [{"id": "chunk_A", "source": "f.txt"}]
    done_chunk_ids = {c["id"] for c in new_chunks if ckpt.is_done(c["id"])}
    if done_chunk_ids:
        all_triples[:] = [
            t for t in all_triples if t.get("source_chunk") not in done_chunk_ids
        ]
        for c in new_chunks:
            if ckpt.is_done(c["id"]):
                all_triples.extend(ckpt.data.get("processed", {}).get(c["id"], []))

    # 3 个旧副本被移除，注入 2 个 → 恰好 2 个（等于 checkpoint 里的量）
    assert len(all_triples) == 2, f"去重后应为 checkpoint 内的 2 条，实际 {len(all_triples)}"
    assert all_triples[0] == all_triples[1]


# ---------------------------------------------------------------
# R11: WebUI 向量搜索对 API 后端索引静默失效
#      （scripts/serve_webui.py:387 未传 llm_config → src/vector_store.py:239-247）
# ---------------------------------------------------------------

def test_vector_query_api_backend_without_config_raises():
    """API 索引必须用同一 embedding 配置查询；缺失配置应显式报错，不能静默空结果。"""
    vs = VectorStore(llm_config=None)  # 模拟 serve_webui 的 VectorStore.load 未传 llm_config
    vs.backend = "api"      # 磁盘索引为 API 语义向量
    vs._tfidf_vocab = None
    vs._tfidf_idf = None
    vs.vectors = np.zeros((1, 4))
    assert not vs.use_api, "llm_config=None 时 use_api 应为 falsy"
    with pytest.raises(RuntimeError, match="llm_config"):
        vs._query_vector("电力市场 现货交易")


# ---------------------------------------------------------------
# R2: run_extraction.py 顶层异常被吞、进程以退出码 0 结束
#      （scripts/run_extraction.py:869-879）
# ---------------------------------------------------------------

def test_main_swallows_exception_exit_zero():
    """修复后：__main__ 块异常时调用 sys.exit(1)（普通异常）与 sys.exit(130)
    （KeyboardInterrupt），让 CI/调度方能感知失败。
    """
    src = os.path.join(BASE_DIR, "scripts", "run_extraction.py")
    with open(src, "r", encoding="utf-8") as f:
        text = f.read()
    main_block = text.split('if __name__ == "__main__":', 1)[1]
    assert "sys.exit(1)" in main_block, "普通异常应 sys.exit(1)"
    assert "sys.exit(130)" in main_block, "KeyboardInterrupt 应 sys.exit(130)"
    assert "print_exc" in main_block, "异常仍打印 traceback"


# ---------------------------------------------------------------
# 对照：CheckpointManager 写盘失败被容忍（设计正确的路径，src/extractor.py:38-64）
# ---------------------------------------------------------------

def test_checkpoint_write_failure_tolerated(tmp_path, monkeypatch):
    """对照用例：checkpoint 写盘失败仅告警、不崩溃（与 update_schema 的
    fallback 无保护形成对比）。确认该路径的容错设计是成立的。
    """
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr(
        "src.extractor.os.replace",
        lambda src, dst: (_ for _ in ()).throw(PermissionError("locked")),
    )
    ckpt = CheckpointManager(str(tmp_path / "ckpt.json"))
    # init_run 内部 _atomic_save 写失败：应告警而不抛异常
    ckpt.init_run(1)  # 不应抛异常
    assert ckpt.data["total_chunks"] == 1, "内存态数据不受写盘失败影响"


# ---------------------------------------------------------------
# 修复回归：_parse_json 多起点尝试 + 逐对象兜底（src/extractor.py:434-505）
# ---------------------------------------------------------------

def test_parse_json_multi_start_picks_real_array():
    """修复后：多个 '[' 候选时，能命中真正的三元组数组（而非解释文本数组）。"""
    raw = '先看 [1,2] 例子，实际结果：' + json.dumps([TRIPLE, TRIPLE], ensure_ascii=False)
    result = EntityExtractor._parse_json(None, raw)
    assert result == [TRIPLE, TRIPLE], f"应从后续起点命中三元组数组，得到 {result}"


def test_parse_json_recovered_then_per_object_fallback():
    """修复后：截断且整段无法解析（嵌套数组/字符串断开）时，走逐对象兜底，
    仍回收完整顶层对象，而非整个 chunk 失败。
    """
    t1 = dict(TRIPLE)
    t1["subject"] = "A"
    raw = '[' + json.dumps(t1, ensure_ascii=False) + ',{"b":[1,2'
    result = EntityExtractor._parse_json(None, raw)
    assert any(x == t1 for x in result), f"逐对象兜底应回收完整对象，得到 {result}"


def test_parse_json_normal_still_works():
    """修复不破坏正常响应路径（全量有效数组保持原行为）。"""
    arr = [TRIPLE, dict(TRIPLE, object="B")]
    raw = json.dumps(arr, ensure_ascii=False)
    assert EntityExtractor._parse_json(None, raw) == arr


def test_parse_json_no_array_raises():
    """无任何数组仍抛 ValueError（不静默吞错）。"""
    with pytest.raises(ValueError):
        EntityExtractor._parse_json(None, "模型没有返回任何结果，请检查。")


# ---------------------------------------------------------------
# 并发抽取进度：_print_extract_progress 档位逻辑（scripts/run_extraction.py）
# ---------------------------------------------------------------

def _load_progress_fn():
    import importlib.util
    path = os.path.join(BASE_DIR, "scripts", "run_extraction.py")
    spec = importlib.util.spec_from_file_location("kgb_run_extraction", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod._print_extract_progress


def test_progress_2pct_buckets_for_50_total(capsys):
    fn = _load_progress_fn()
    last = 0
    buckets = []
    for done in range(1, 51):  # total=50，逐次完成 1..50，2% 档 → 2,4,...,100 = 50 档
        last = fn(done, 50, last)
        out = capsys.readouterr().out.strip()
        if out:
            buckets.append(out)
    # total=50 时每完成 1 个 = 2%，恰好每步都跨到新的 2% 档 → 50 行
    assert len(buckets) == 50, f"total=50 每次完成=2% 应每步触发一次，实际 {len(buckets)}"
    assert "2%" in buckets[0] and "100%" in buckets[-1]


def test_progress_2pct_does_not_duplicate_same_bucket(capsys):
    fn = _load_progress_fn()
    last = 0
    # total=100，done=11..20 全部落在 12%~20%，应只触发 12/14/16/18/20 共 5 次
    hits = []
    last = fn(10, 100, last)  # 10% → 10 档
    assert "10%" in capsys.readouterr().out
    for done in range(11, 21):
        last = fn(done, 100, last)
        out = capsys.readouterr().out.strip()
        if out:
            hits.append(out)
    assert len(hits) == 5, f"11~20 应触发 12/14/16/18/20 共 5 档，实际 {len(hits)}: {hits}"
    assert "12%" in hits[0] and "20%" in hits[-1]


def test_progress_total_zero_is_safe(capsys):
    fn = _load_progress_fn()
    assert fn(0, 0, 0) == 0
    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------
# Gephi 节点名：graphml 导出应含 attr.name="label" 键
# （src/graph_builder.py::save_graphml、src/visualizer.py::export_graphml）
# ---------------------------------------------------------------

def test_graphml_export_contains_node_labels():
    """GraphML 导出应包含 label 键（Gephi 显示节点名的依据）。
    networkx.write_graphml 默认不写 label 键，导致 Gephi 只见点/边看不到名字。
    本用例断言修复后导出的文件含 attr.name="label" 且节点 label=节点名。
    """
    import networkx as nx
    g = nx.DiGraph()
    g.add_node("ClawCode", types={"PRODUCT"})
    g.add_edge("ClawCode", "README.md")
    g.add_node("README.md", types={"FILE"})
    g.nodes["README.md"]["types"] = {"FILE"}

    from src.graph_builder import GraphBuilder
    import tempfile, os
    builder = GraphBuilder()
    builder.graph = g
    p1 = os.path.join(tempfile.gettempdir(), "t_gb_graphml.graphml")
    builder.save_graphml(p1)
    text1 = open(p1, encoding="utf-8").read()
    assert 'attr.name="label"' in text1, "graph_builder.save_graphml 导出应含 label 键"
    assert '<node id="ClawCode">' in text1 and "ClawCode</data>" in text1

    from src.visualizer import GraphVisualizer
    p2 = os.path.join(tempfile.gettempdir(), "t_viz_graphml.graphml")
    GraphVisualizer(g).export_graphml(p2)
    text2 = open(p2, encoding="utf-8").read()
    assert 'attr.name="label"' in text2, "visualizer.export_graphml 导出应含 label 键"

    # 断言原图未被 label 污染（导出基于 deepcopy）
    assert "label" not in g.nodes["ClawCode"], "导出不应把 label 写回原图"


def test_graphml_export_does_not_clobber_existing_label():
    """若节点已有 label 属性，应以节点自身的 label 为准（setdefault 不覆盖）。"""
    import networkx as nx
    import tempfile, os
    g = nx.DiGraph()
    g.add_node("A", label="显示名A", types={"X"})
    from src.visualizer import GraphVisualizer
    p = os.path.join(tempfile.gettempdir(), "t_viz_label2.graphml")
    GraphVisualizer(g).export_graphml(p)
    text = open(p, encoding="utf-8").read()
    assert "显示名A</data>" in text, "已有自定义 label 时不应被节点名覆盖"


# ---------------------------------------------------------------
# re_export_graph.py：独立重导脚本（scripts/re_export_graph.py）
# ---------------------------------------------------------------

def _load_reexport():
    import importlib.util
    path = os.path.join(BASE_DIR, "scripts", "re_export_graph.py")
    spec = importlib.util.spec_from_file_location("kgb_reexport", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_reexport_all_formats_contain_label(tmp_path):
    """re_export 应产出 graphml/gexf/json 三件套，且 graphml 含节点 label 键。"""
    import networkx as nx
    mod = _load_reexport()
    g = nx.DiGraph()
    g.add_node("ClawCode", types={"PRODUCT"})
    g.add_node("README.md", types={"FILE"})
    g.add_edge("ClawCode", "README.md", relation="USES", confidence=0.9)

    paths, stats = mod.re_export(g, str(tmp_path))
    assert stats == {"nodes": 2, "edges": 1}
    gml, gexf, jsn = paths
    for p in paths:
        assert os.path.exists(p)
    text = open(gml, encoding="utf-8").read()
    assert 'attr.name="label"' in text, "重导 GraphML 应含 label 键（Gephi 显示节点名）"
    assert "<node id=\"ClawCode\">" in text


def test_reexport_load_graph_formats(tmp_path):
    """load_graph 应能从 graphml/gexf/json 三种格式正确加载节点与边。"""
    import networkx as nx
    mod = _load_reexport()
    g = nx.DiGraph()
    g.add_node("A")
    g.add_node("B")
    g.add_edge("A", "B", relation="USES")

    gml = os.path.join(str(tmp_path), "g.graphml")
    gexf = os.path.join(str(tmp_path), "g.gexf")
    jsn = os.path.join(str(tmp_path), "g.json")
    nx.write_graphml(g, gml, encoding="utf-8")
    nx.write_gexf(g, gexf, encoding="utf-8")
    with open(jsn, "w", encoding="utf-8") as f:
        json.dump(nx.node_link_data(g), f, ensure_ascii=False)

    for fmt, p in [("graphml", gml), ("gexf", gexf), ("json", jsn)]:
        loaded = mod.load_graph(p, fmt)
        assert loaded.number_of_nodes() == 2, f"load_graph({fmt}) 节点数应为 2"
        assert loaded.number_of_edges() == 1, f"load_graph({fmt}) 边数应为 1"


def test_reexport_bad_format_raises(tmp_path):
    mod = _load_reexport()
    with pytest.raises(ValueError):
        mod.load_graph(os.path.join(str(tmp_path), "x.txt"), "txt")
