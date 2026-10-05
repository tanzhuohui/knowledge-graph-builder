#!/usr/bin/env python3
"""独立重导脚本：从已存在的图谱文件（graphml/gexf/json 任一）加载图，
重新导出 graphml / gexf / json 三种格式。

典型用途：
  - 改动了图谱导出逻辑（如给 GraphML 补 label 供 Gephi 显示节点名）后，
    想批量重导现有图，而【无需】重跑耗时的 run_extraction.py。
  - 手动在 serve_webui 里改过图、想把改动重新落成 GraphML/GEXF。

用法：
  python scripts/re_export_graph.py                  # 从 data/graphs/knowledge_graph.graphml 加载重导
  python scripts/re_export_graph.py --source-format json
  python scripts/re_export_graph.py -g <path> --source-format gexf -o <outdir>
"""

import os
import sys
import json
import argparse

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

import networkx as nx  # noqa: E402
from src.graph_builder import GraphBuilder  # noqa: E402
from src.visualizer import GraphVisualizer  # noqa: E402

DEFAULT_GRAPHS_DIR = os.path.join(BASE_DIR, "data", "graphs")
_SOURCE_FILES = {
    "graphml": "knowledge_graph.graphml",
    "gexf": "knowledge_graph.gexf",
    "json": "knowledge_graph.json",
}


def load_graph(source_path, source_format):
    """按指定格式加载图谱文件。graphml 用 read_graphml，gexf 用 read_gexf，
    json（node-link）用 nx.node_link_graph。
    """
    source_format = (source_format or "graphml").lower()
    if source_format == "graphml":
        return nx.read_graphml(source_path)
    if source_format == "gexf":
        return nx.read_gexf(source_path)
    if source_format == "json":
        with open(source_path, "r", encoding="utf-8") as f:
            return nx.node_link_graph(json.load(f), directed=True)
    raise ValueError(f"不支持的格式: {source_format}（可选 graphml/gexf/json）")


def re_export(graph, output_dir):
    """把图重新导出为 graphml / gexf / json 三种格式，返回 (paths, stats)。"""
    os.makedirs(output_dir, exist_ok=True)

    gml = os.path.join(output_dir, "knowledge_graph.graphml")
    gexf = os.path.join(output_dir, "knowledge_graph.gexf")
    jsn = os.path.join(output_dir, "knowledge_graph.json")

    # GraphBuilder.save_graphml / save_gexf 复用抗锁原子写（_safe_write_nx），
    # 且 save_graphml 已为节点补 label（供 Gephi 显示节点名）。
    builder = GraphBuilder()
    builder.graph = graph
    builder.save_graphml(gml)
    builder.save_gexf(gexf)

    visualizer = GraphVisualizer(graph)
    visualizer.export_json(jsn)

    stats = {
        "nodes": graph.number_of_nodes(),
        "edges": graph.number_of_edges(),
    }
    return (gml, gexf, jsn), stats


def main():
    parser = argparse.ArgumentParser(description="从已有图谱重新导出 graphml/gexf/json")
    parser.add_argument(
        "-g", "--graph",
        default=os.path.join(DEFAULT_GRAPHS_DIR, "knowledge_graph.graphml"),
        help="源图谱文件路径（默认 data/graphs/knowledge_graph.graphml）",
    )
    parser.add_argument(
        "--source-format",
        choices=["graphml", "gexf", "json"],
        default=None,
        help="源文件格式（默认按扩展名推断，无法推断时按 graphml）",
    )
    parser.add_argument(
        "-o", "--output-dir",
        default=DEFAULT_GRAPHS_DIR,
        help="输出目录（默认 data/graphs，会覆盖同名文件）",
    )
    args = parser.parse_args()

    if not os.path.exists(args.graph):
        print(f"Error: 图谱文件不存在: {args.graph}")
        print("请先运行 scripts/run_extraction.py 构建图谱，或用 -g 指定已有文件。")
        sys.exit(1)

    # 推断源格式：优先显式参数，否则看扩展名
    fmt = args.source_format
    if fmt is None:
        ext = os.path.splitext(args.graph)[1].lower().lstrip(".")
        fmt = ext if ext in ("graphml", "gexf", "json") else "graphml"

    print("=" * 60)
    print(f"  重新导出图谱: {args.graph}  (source-format={fmt})")
    print("=" * 60)

    graph = load_graph(args.graph, fmt)
    print(f"  Loaded graph: {args.graph}")
    print(f"  Nodes: {graph.number_of_nodes()}, Edges: {graph.number_of_edges()}")

    try:
        (gml, gexf, jsn), stats = re_export(graph, args.output_dir)
    except Exception as e:
        print(f"Error: 导出失败: {e}")
        sys.exit(1)

    print(f"\n  输出目录: {args.output_dir}")
    print(f"    GraphML: {gml}")
    print(f"    GEXF:    {gexf}")
    print(f"    JSON:    {jsn}")

    # 校验 GraphML 已含节点 label（供 Gephi 显示）
    try:
        head = open(gml, "r", encoding="utf-8").read()
        has_label = 'attr.name="label"' in head
        print(f"  GraphML 节点标签(label): {'已写入' if has_label else '缺失'}")
    except OSError:
        pass

    print(f"\n  Nodes: {stats['nodes']}, Edges: {stats['edges']}")
    print("  Done!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
