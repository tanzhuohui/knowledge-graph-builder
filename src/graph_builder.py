import networkx as nx
import json
import os
import copy


class GraphBuilder:
    def __init__(self):
        self.graph = nx.DiGraph()

    def add_triples(self, triples):
        for triple in triples:
            subject = triple.get("subject", "").strip()
            obj = triple.get("object", "").strip()
            relation = triple.get("relation", "RELATED_TO").strip()

            if not subject or not obj:
                continue

            rel_entry = {
                "relation": relation,
                "confidence": triple.get("confidence", 0.0),
                "source_text": triple.get("source_text", ""),
                "source_chunk": triple.get("source_chunk", ""),
            }

            if not self.graph.has_edge(subject, obj):
                self.graph.add_edge(subject, obj, relations=[rel_entry])
                self._update_primary_edge(subject, obj)
            else:
                new_conf = rel_entry["confidence"]
                existing_conf = self.graph.edges[subject, obj].get("confidence", 0)
                if new_conf > existing_conf:
                    self.graph.edges[subject, obj].update({
                        "relation": relation,
                        "confidence": new_conf,
                        "source_text": rel_entry["source_text"],
                        "source_chunk": rel_entry["source_chunk"],
                    })
                relations = self.graph.edges[subject, obj].setdefault("relations", [])
                existing_names = {r["relation"] for r in relations}
                if relation not in existing_names:
                    relations.append(rel_entry)
                else:
                    for r in relations:
                        if r["relation"] == relation and new_conf > r["confidence"]:
                            r.update(rel_entry)
                self.graph.edges[subject, obj]["relations"] = relations

    def _update_primary_edge(self, subject, obj):
        """Set primary edge fields from the highest-confidence relation"""
        relations = self.graph.edges[subject, obj].get("relations", [])
        if not relations:
            return
        best = max(relations, key=lambda r: r["confidence"])
        self.graph.edges[subject, obj].update({
            "relation": best["relation"],
            "confidence": best["confidence"],
            "source_text": best["source_text"],
            "source_chunk": best["source_chunk"],
        })

    def add_node_attrs(self, entity_name, entity_type):
        if self.graph.has_node(entity_name):
            current_types = self.graph.nodes[entity_name].get("types", set())
            if isinstance(current_types, str):
                current_types = {t.strip() for t in current_types.split(",") if t.strip()}
            current_types.add(entity_type)
            self.graph.nodes[entity_name]["types"] = current_types
        else:
            self.graph.add_node(entity_name, types={entity_type})

    def build_from_triples(self, triples):
        for triple in triples:
            self.add_triples([triple])
            self.add_node_attrs(triple.get("subject", ""), triple.get("subject_type", ""))
            self.add_node_attrs(triple.get("object", ""), triple.get("object_type", ""))
        return self.graph

    def get_stats(self):
        return {
            "nodes": self.graph.number_of_nodes(),
            "edges": self.graph.number_of_edges(),
            "density": round(nx.density(self.graph), 4),
            "total_relations": sum(
                len(self.graph.edges[u, v].get("relations", [{}]))
                for u, v in self.graph.edges()
            ),
        }

    def save_graphml(self, filepath):
        os.makedirs(os.path.dirname(filepath) if os.path.dirname(filepath) else ".", exist_ok=True)
        g = copy.deepcopy(self.graph)
        for node, attrs in g.nodes(data=True):
            if "types" in attrs and isinstance(attrs["types"], (set, list)):
                attrs["types"] = ", ".join(sorted(list(attrs["types"])))
        for u, v, attrs in g.edges(data=True):
            for k, val in list(attrs.items()):
                if isinstance(val, (set, list, dict)):
                    attrs[k] = json.dumps(
                        sorted(list(val)) if isinstance(val, set) else val,
                        ensure_ascii=False,
                    )
        nx.write_graphml(g, filepath)
        print(f"  Saved GraphML: {filepath}")

    def save_gexf(self, filepath):
        os.makedirs(os.path.dirname(filepath) if os.path.dirname(filepath) else ".", exist_ok=True)
        g = copy.deepcopy(self.graph)
        for node, attrs in g.nodes(data=True):
            if "types" in attrs and isinstance(attrs["types"], (set, list)):
                attrs["types"] = ", ".join(sorted(list(attrs["types"])))
        for u, v, attrs in g.edges(data=True):
            for k, val in list(attrs.items()):
                if isinstance(val, (set, list, dict)):
                    attrs[k] = json.dumps(
                        sorted(list(val)) if isinstance(val, set) else val,
                        ensure_ascii=False,
                    )
        nx.write_gexf(g, filepath)
        print(f"  Saved GEXF: {filepath}")

    def get_node_lists(self):
        return list(self.graph.nodes(data=True))

    def get_edge_list(self):
        return list(self.graph.edges(data=True))