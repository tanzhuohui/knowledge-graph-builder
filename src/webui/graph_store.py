"""Web UI 图谱存取层：加载、归一化、统计与原子保存。"""

import copy
import json
import os
import re
import tempfile

import networkx as nx

from src.relation_model import normalize_graph_relations


BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
GRAPHS_DIR = os.path.join(BASE_DIR, "data", "graphs")
WIKI_DIR = os.path.join(BASE_DIR, "data", "wiki")
ENTITIES_DIR = os.path.join(WIKI_DIR, "entities")
CHUNKS_DIR = os.path.join(BASE_DIR, "data", "chunks")


def load_graph():
    """加载图谱"""
    gml = os.path.join(GRAPHS_DIR, "knowledge_graph.graphml")
    js = os.path.join(GRAPHS_DIR, "knowledge_graph.json")

    if os.path.exists(gml):
        try:
            G = nx.read_graphml(gml)
            for n, attrs in G.nodes(data=True):
                t = attrs.get("types", "")
                if isinstance(t, str) and t:
                    attrs["types"] = set(x.strip() for x in t.split(",") if x.strip())
                elif not isinstance(t, set):
                    attrs["types"] = set()
            normalize_graph_relations(G)
            return G
        except Exception as e:
            print(f"Read graphml failed: {e}")

    if os.path.exists(js):
        try:
            G = nx.node_link_graph(json.load(open(js, encoding="utf-8")), directed=True)
            normalize_graph_relations(G)
            return G
        except Exception as e:
            print(f"Read json failed: {e}")

    return nx.DiGraph()


def load_insights():
    p = os.path.join(GRAPHS_DIR, "insights.json")
    if os.path.exists(p):
        return json.load(open(p, encoding="utf-8"))
    return {"key_entities": [], "communities": [], "community_count": 0}


def load_wiki_entity(name):
    safe = re.sub(r'[^\w\u4e00-\u9fff\s-]', '', name)
    safe = re.sub(r'\s+', '_', safe.strip())
    if not safe:
        return None
    path = os.path.join(ENTITIES_DIR, safe + ".md")
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        return f.read()


def stats(graph):
    n = graph.number_of_nodes()
    e = graph.number_of_edges()
    d = round(nx.density(graph), 4) if n > 0 else 0
    degs = [d for _, d in graph.degree()] if n > 0 else []
    return {
        "nodes": n,
        "edges": e,
        "density": d,
        "avg_degree": round(sum(degs) / len(degs), 2) if degs else 0,
        "max_degree": max(degs) if degs else 0,
    }


def save_graph(G):
    """原子写入 JSON/GraphML；优先保证重启时读取的 GraphML 不会处于半写状态。"""
    os.makedirs(GRAPHS_DIR, exist_ok=True)
    g = copy.deepcopy(G)
    normalize_graph_relations(g)
    for n, attrs in g.nodes(data=True):
        t = attrs.get("types", set())
        if isinstance(t, set):
            attrs["types"] = ", ".join(sorted(t)) if t else ""
        for key, value in list(attrs.items()):
            if key != "types" and isinstance(value, (list, dict, set)):
                attrs[key] = json.dumps(
                    sorted(value) if isinstance(value, set) else value,
                    ensure_ascii=False,
                )
    for _, _, attrs in g.edges(data=True):
        for key, value in list(attrs.items()):
            if isinstance(value, (list, dict, set)):
                attrs[key] = json.dumps(
                    sorted(value) if isinstance(value, set) else value,
                    ensure_ascii=False,
                )
    gml = os.path.join(GRAPHS_DIR, "knowledge_graph.graphml")
    js = os.path.join(GRAPHS_DIR, "knowledge_graph.json")
    data = {
        "nodes": [{"id": n, **{k: list(v) if isinstance(v, set) else v for k, v in attrs.items()}}
                   for n, attrs in g.nodes(data=True)],
        "edges": [{"source": u, "target": v, **attrs} for u, v, attrs in g.edges(data=True)],
    }

    fd, tmp_json = tempfile.mkstemp(dir=GRAPHS_DIR, suffix=".json.tmp")
    fd2, tmp_gml = tempfile.mkstemp(dir=GRAPHS_DIR, suffix=".graphml.tmp")
    os.close(fd2)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        nx.write_graphml(g, tmp_gml)
        # JSON 先替换，GraphML 最后替换：启动加载优先 GraphML，失败时仍读旧图。
        os.replace(tmp_json, js)
        os.replace(tmp_gml, gml)
    finally:
        for tmp in (tmp_json, tmp_gml):
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
