import networkx as nx
import os
import json
import copy


def _scalarize(g):
    """将图副本中的 set/list/dict 属性转为标量字符串，供 GraphML/GEXF 导出使用。"""
    for _, attrs in g.nodes(data=True):
        for k, v in list(attrs.items()):
            if isinstance(v, set):
                attrs[k] = ", ".join(sorted(v))
            elif isinstance(v, (list, dict)):
                attrs[k] = json.dumps(v, ensure_ascii=False)
    for _, _, attrs in g.edges(data=True):
        for k, v in list(attrs.items()):
            if isinstance(v, set):
                attrs[k] = ", ".join(sorted(v))
            elif isinstance(v, (list, dict)):
                attrs[k] = json.dumps(v, ensure_ascii=False)


class GraphVisualizer:
    def __init__(self, graph):
        self.graph = graph

    def export_graphml(self, filepath):
        os.makedirs(os.path.dirname(filepath) if os.path.dirname(filepath) else ".", exist_ok=True)
        g = copy.deepcopy(self.graph)
        _scalarize(g)
        # Gephi 用 attr.name="label" 显示节点名；networkx 默认不写该键，故补 label=节点名
        for node, attrs in g.nodes(data=True):
            attrs.setdefault("label", node)
        nx.write_graphml(g, filepath)
        print(f"  Exported GraphML: {filepath}")
        return filepath

    def export_gexf(self, filepath):
        """Export graph to GEXF format; convert set/list attributes to strings."""
        os.makedirs(os.path.dirname(filepath) if os.path.dirname(filepath) else ".", exist_ok=True)
        g = copy.deepcopy(self.graph)
        _scalarize(g)
        nx.write_gexf(g, filepath)
        print(f"  Exported GEXF: {filepath}")
        return filepath

    def export_json(self, filepath):
        os.makedirs(os.path.dirname(filepath) if os.path.dirname(filepath) else ".", exist_ok=True)
        data = {
            "nodes": [
                {"id": n, **attrs}
                for n, attrs in self.graph.nodes(data=True)
            ],
            "edges": [
                {"source": u, "target": v, **attrs}
                for u, v, attrs in self.graph.edges(data=True)
            ],
        }
        for node in data["nodes"]:
            if "types" in node and isinstance(node["types"], set):
                node["types"] = list(node["types"])
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False, default=str)
        print(f"  Exported JSON: {filepath}")
        return filepath

    def summary(self):
        stats = {
            "total_nodes": self.graph.number_of_nodes(),
            "total_edges": self.graph.number_of_edges(),
            "density": round(nx.density(self.graph), 4),
            "is_connected": nx.is_weakly_connected(self.graph) if self.graph.number_of_nodes() > 0 else False,
        }

        if self.graph.number_of_nodes() > 0:
            degrees = [d for _, d in self.graph.degree()]
            stats["avg_degree"] = round(sum(degrees) / len(degrees), 2)
            stats["max_degree"] = max(degrees)
            stats["min_degree"] = min(degrees)

        return stats
