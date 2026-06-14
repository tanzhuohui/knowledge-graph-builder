import networkx as nx
from collections import defaultdict


class GraphInferencer:
    def __init__(self, graph):
        self.graph = graph

    def find_paths(self, source, target, max_depth=3):
        try:
            paths = list(
                nx.all_simple_paths(self.graph, source, target, cutoff=max_depth)
            )
            results = []
            for path in paths:
                edges = []
                for i in range(len(path) - 1):
                    edge_data = self.graph.edges[path[i], path[i+1]]
                    edges.append({
                        "from": path[i],
                        "to": path[i+1],
                        "relation": edge_data.get("relation", ""),
                    })
                results.append({"path": path, "edges": edges})
            return results
        except nx.NetworkXError:
            return []

    def find_transitive_relations(self):
        """Find transitive (2-hop) relations: A --R1--> B --R2--> C  implies  A --R1_VIA_R2--> C."""
        inferred = []
        seen = set()
        for u, v in self.graph.edges():
            edge_uv = self.graph.edges[u, v]
            conf_uv = edge_uv.get("confidence", 0.5)
            rel_uv = edge_uv.get("relation", "RELATED_TO")
            for w in self.graph.successors(v):
                if w == u or self.graph.has_edge(u, w):
                    continue
                key = (u, w)
                if key in seen:
                    continue
                seen.add(key)
                edge_vw = self.graph.edges[v, w]
                conf_vw = edge_vw.get("confidence", 0.5)
                rel_vw = edge_vw.get("relation", "RELATED_TO")
                relation = f"{rel_uv}_VIA_{rel_vw}"
                confidence = round(min(conf_uv, conf_vw) * 0.8, 3)
                inferred.append({
                    "subject": u,
                    "relation": relation,
                    "object": w,
                    "confidence": confidence,
                    "source": "transitive_inference",
                })
        return inferred

    def compute_centrality(self):
        try:
            degree = dict(self.graph.degree())
            pagerank = nx.pagerank(self.graph, alpha=0.85)
            betweenness = nx.betweenness_centrality(self.graph)

            results = []
            for node in self.graph.nodes():
                results.append({
                    "entity": node,
                    "degree": degree.get(node, 0),
                    "pagerank": round(pagerank.get(node, 0), 4),
                    "betweenness": round(betweenness.get(node, 0), 4),
                })

            results.sort(key=lambda x: x["pagerank"], reverse=True)
            return results
        except Exception:
            return []

    def find_communities(self):
        try:
            undirected = self.graph.to_undirected()
            communities = list(
                nx.community.greedy_modularity_communities(undirected)
            )
            return [
                {
                    "community_id": i,
                    "members": list(c),
                    "size": len(c),
                }
                for i, c in enumerate(communities)
            ]
        except Exception:
            return []

    def get_key_insights(self):
        centrality = self.compute_centrality()
        communities = self.find_communities()

        top_nodes = centrality[:5] if centrality else []
        return {
            "key_entities": top_nodes,
            "communities": communities,
            "community_count": len(communities),
        }
