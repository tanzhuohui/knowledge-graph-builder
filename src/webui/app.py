"""Flask Web UI 应用工厂：鉴权、API 路由与事务式编辑。"""

import copy
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import tempfile
import threading

import networkx as nx
from flask import Flask, jsonify, request, send_from_directory, make_response

from src.relation_model import all_relation_types, derive_primary_edge
from src.webui.graph_store import (
    BASE_DIR, GRAPHS_DIR, WIKI_DIR, ENTITIES_DIR, CHUNKS_DIR,
    load_graph, load_insights, load_wiki_entity, stats, save_graph,
)


STATIC_DIR = os.path.join(BASE_DIR, "scripts", "static")


def _read_page(filename):
    with open(os.path.join(STATIC_DIR, filename), "r", encoding="utf-8") as f:
        return f.read()


INDEX_HTML = _read_page("index.html")
LOGIN_HTML = _read_page("login.html")


def create_app(write_token=None, auto_login=None):
    if write_token is None:
        write_token = secrets.token_urlsafe(32)
        if auto_login is None:
            auto_login = True
    else:
        write_token = str(write_token).strip()
        if not write_token:
            raise ValueError("write_token 不能为空")
        if auto_login is None:
            auto_login = False

    from src.wiki_sync import WikiSync
    from src.vector_store import VectorStore

    G = load_graph()
    ins = load_insights()
    st = stats(G)
    all_entities = sorted(G.nodes()) if G.nodes() else []
    all_relations = all_relation_types(G)

    # 社区检测映射（来自 insights.json）：实体名 -> 社区 id
    community_map = {}
    community_count = ins.get("community_count", 0) or 0
    for c in ins.get("communities", []):
        cid = c.get("community_id")
        for m in c.get("members", []):
            community_map[m] = cid

    ws = WikiSync(G, WIKI_DIR)
    graph_lock = threading.RLock()

    # Flask 内置 static 路由必须指向拆分后的 scripts/static，否则会以默认的
    # src/webui/static（不存在）抢先匹配 /static/* 并返回 404。
    app = Flask(__name__, static_folder=STATIC_DIR, static_url_path="/static")
    app.config["WRITE_TOKEN"] = write_token
    app.config["AUTO_LOGIN"] = bool(auto_login)
    session_cookie = "kgb_write_session"

    def _token_digest(token):
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def _secure_equals(left, right):
        return hmac.compare_digest(
            str(left).encode("utf-8"), str(right).encode("utf-8")
        )

    def _header_token():
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return request.headers.get("X-Access-Token")

    def _has_valid_token():
        expected = app.config.get("WRITE_TOKEN") or ""
        if not expected:
            return False
        provided = _header_token()
        if provided is not None:
            return _secure_equals(provided, expected)
        cookie = request.cookies.get(session_cookie, "")
        return bool(cookie) and _secure_equals(cookie, _token_digest(expected))

    def _set_session_cookie(response):
        response.set_cookie(
            session_cookie,
            _token_digest(app.config["WRITE_TOKEN"]),
            max_age=7 * 24 * 3600,
            httponly=True,
            samesite="Strict",
            secure=request.is_secure,
            path="/",
        )
        return response

    def _check_write():
        """写接口要求有效会话/请求头令牌，并防跨站请求伪造。"""
        if not _has_valid_token():
            return jsonify({"error": "未认证：请先登录或提供访问令牌"}), 401
        if _header_token() is None:
            if request.headers.get("X-Requested-With") != "XMLHttpRequest":
                return jsonify({"error": "缺少同源写请求标记（CSRF 防护）"}), 403
            origin = request.headers.get("Origin")
            if origin and origin.rstrip("/") != request.host_url.rstrip("/"):
                return jsonify({"error": "跨站写请求已拒绝"}), 403
            fetch_site = request.headers.get("Sec-Fetch-Site")
            if fetch_site and fetch_site not in ("same-origin", "none"):
                return jsonify({"error": "跨站写请求已拒绝"}), 403
        return None

    def _refresh_derived():
        nonlocal st, all_entities, all_relations
        st = stats(G)
        all_entities = sorted(G.nodes()) if G.nodes() else []
        all_relations = all_relation_types(G)

    def _commit(mutator):
        """在深拷贝上完成修改并落盘，成功后一次性替换内存图，失败则不改原图。"""
        nonlocal G, ws
        with graph_lock:
            candidate = copy.deepcopy(G)
            result = mutator(candidate)
            save_graph(candidate)
            G = candidate
            ws = WikiSync(G, WIKI_DIR)
            _refresh_derived()
            return result

    @app.before_request
    def _protect_api():
        if request.path.startswith("/api/") and request.path != "/api/auth":
            if not _has_valid_token():
                return jsonify({"error": "未认证：请先登录或提供访问令牌"}), 401
        return None

    @app.after_request
    def _security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if request.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    def _normalize_edges(raw, endpoint_key):
        if raw is None:
            return None
        if not isinstance(raw, list):
            raise ValueError(f"{endpoint_key} 必须是数组")
        if len(raw) > 5000:
            raise ValueError("关系数量过多")
        rows = {}
        for item in raw:
            if not isinstance(item, dict):
                raise ValueError("关系项必须是对象")
            endpoint = item.get(endpoint_key)
            if not isinstance(endpoint, str) or not endpoint.strip() or len(endpoint.strip()) > 500:
                raise ValueError(f"无效的实体名: {endpoint_key}")
            endpoint = endpoint.strip()
            relation = item.get("relation", "RELATED_TO")
            if not isinstance(relation, str) or not relation.strip() or len(relation.strip()) > 100:
                raise ValueError("无效的关系类型")
            relation = relation.strip()
            confidence = item.get("confidence", 0)
            if isinstance(confidence, bool):
                raise ValueError("置信度必须是 0 到 1 的数字")
            try:
                confidence = float(confidence)
            except (TypeError, ValueError):
                raise ValueError("置信度必须是 0 到 1 的数字")
            if not math.isfinite(confidence) or not 0 <= confidence <= 1:
                raise ValueError("置信度必须是 0 到 1 的数字")
            spec = {"relation": relation, "confidence": confidence}
            for field, limit in (("source_text", 50000), ("source_chunk", 500)):
                if field in item:
                    value = item[field]
                    if not isinstance(value, str) or len(value) > limit:
                        raise ValueError(f"无效的 {field}")
                    spec[field] = value
            rows[endpoint] = spec
        return rows

    def _update_edge_attrs(edge, spec):
        source_text = spec.get("source_text", edge.get("source_text", ""))
        source_chunk = spec.get("source_chunk", edge.get("source_chunk", ""))
        entry = {
            "relation": spec["relation"],
            "confidence": spec["confidence"],
            "source_text": source_text,
            "source_chunk": source_chunk,
            "origin": "wiki",
            "wiki_updated": True,
        }
        edge.update({
            "relation": entry["relation"],
            "confidence": entry["confidence"],
            "source_text": source_text,
            "source_chunk": source_chunk,
            "wiki_updated": True,
        })
        relations = edge.get("relations")
        if isinstance(relations, list) and relations:
            matched = False
            for item in relations:
                if isinstance(item, dict) and item.get("relation") == entry["relation"]:
                    item.update(entry)
                    matched = True
            if not matched:
                relations.append(entry)
            edge["relations"] = relations
        else:
            edge["relations"] = [entry]
        derive_primary_edge(edge)

    def _apply_edge_rows(graph, entity, rows, outgoing):
        if outgoing:
            existing = set(graph.successors(entity))
            for target in existing - set(rows):
                graph.remove_edge(entity, target)
            for target, spec in rows.items():
                if not graph.has_node(target):
                    graph.add_node(target, types=set())
                if graph.has_edge(entity, target):
                    _update_edge_attrs(graph.edges[entity, target], spec)
                else:
                    entry = {
                        "relation": spec["relation"], "confidence": spec["confidence"],
                        "source_text": spec.get("source_text", ""),
                        "source_chunk": spec.get("source_chunk", ""),
                        "origin": "wiki", "wiki_updated": True,
                    }
                    graph.add_edge(
                        entity, target, wiki_updated=True,
                        source_text=entry["source_text"], source_chunk=entry["source_chunk"],
                        relation=entry["relation"], confidence=entry["confidence"],
                        relations=[entry],
                    )
                    derive_primary_edge(graph.edges[entity, target])
        else:
            existing = set(graph.predecessors(entity))
            for source in existing - set(rows):
                graph.remove_edge(source, entity)
            for source, spec in rows.items():
                if not graph.has_node(source):
                    graph.add_node(source, types=set())
                if graph.has_edge(source, entity):
                    _update_edge_attrs(graph.edges[source, entity], spec)
                else:
                    entry = {
                        "relation": spec["relation"], "confidence": spec["confidence"],
                        "source_text": spec.get("source_text", ""),
                        "source_chunk": spec.get("source_chunk", ""),
                        "origin": "wiki", "wiki_updated": True,
                    }
                    graph.add_edge(
                        source, entity, wiki_updated=True,
                        source_text=entry["source_text"], source_chunk=entry["source_chunk"],
                        relation=entry["relation"], confidence=entry["confidence"],
                        relations=[entry],
                    )
                    derive_primary_edge(graph.edges[source, entity])

    def _node_obj(n, attrs):
        t = attrs.get("types", set())
        if isinstance(t, set):
            t = ", ".join(sorted(t)) if t else "ENTITY"
        else:
            t = str(t) or "ENTITY"
        sz = 5 + G.degree(n) * 2
        comm = community_map.get(n, -1)
        return {"id": n, "type": t, "size": min(sz, 40),
                "community": comm, "degree": G.degree(n)}

    # ---- Routes ----

    @app.route("/")
    def index():
        if not _has_valid_token():
            if app.config.get("AUTO_LOGIN"):
                response = make_response(INDEX_HTML)
                return _set_session_cookie(response)
            return LOGIN_HTML, 401
        return INDEX_HTML

    @app.route("/api/auth", methods=["POST"])
    def api_auth():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "需要 JSON 请求体"}), 400
        provided = str(data.get("token", "")).strip()
        if not _secure_equals(provided, app.config["WRITE_TOKEN"]):
            return jsonify({"error": "访问令牌错误"}), 403
        return _set_session_cookie(jsonify({"ok": True}))

    @app.route("/api/logout", methods=["POST"])
    def api_logout():
        response = jsonify({"ok": True})
        response.delete_cookie(session_cookie, path="/")
        return response

    @app.route("/vendor/<path:name>")
    def serve_vendor(name):
        vend = os.path.join(STATIC_DIR, "vendor")
        return send_from_directory(vend, name)

    @app.route("/api/stats")
    def api_stats():
        return jsonify(st)

    @app.route("/api/insights")
    def api_insights():
        return jsonify(ins)

    @app.route("/api/entities")
    def api_entities():
        q = request.args.get("q", "").strip().lower()
        page = int(request.args.get("page", 1))
        per = int(request.args.get("per", 50))
        type_filter = request.args.get("type", "").strip()

        items = []
        for n in all_entities:
            if q and q not in n.lower():
                continue
            nd = G.nodes[n]
            t = nd.get("types", set())
            if isinstance(t, set):
                t = ", ".join(sorted(t)) if t else ""
            else:
                t = str(t)
            if type_filter and type_filter not in t:
                continue
            items.append({
                "name": n,
                "type": t,
                "out_degree": G.out_degree(n),
                "in_degree": G.in_degree(n),
                "total_degree": G.degree(n),
            })

        items.sort(key=lambda x: x["total_degree"], reverse=True)
        total = len(items)
        start = (page - 1) * per
        return jsonify({"entities": items[start:start + per], "total": total, "page": page, "per": per})

    @app.route("/api/entity/<path:name>")
    def api_entity(name):
        if name not in G:
            return jsonify({"error": "Entity not found"}), 404

        nd = G.nodes[name]
        t = nd.get("types", set())
        if isinstance(t, set):
            t = ", ".join(sorted(t)) if t else "ENTITY"

        outgoing = []
        for s in G.successors(name):
            e = G.edges[name, s]
            outgoing.append({
                "relation": e.get("relation", "RELATED_TO"),
                "target": s,
                "confidence": e.get("confidence", 0),
                "source_text": e.get("source_text", ""),
                "source_chunk": e.get("source_chunk", ""),
            })
        outgoing.sort(key=lambda x: -x["confidence"])

        incoming = []
        for p in G.predecessors(name):
            e = G.edges[p, name]
            incoming.append({
                "relation": e.get("relation", "RELATED_TO"),
                "source": p,
                "confidence": e.get("confidence", 0),
                "source_text": e.get("source_text", ""),
                "source_chunk": e.get("source_chunk", ""),
            })
        incoming.sort(key=lambda x: -x["confidence"])

        wiki = load_wiki_entity(name)

        return jsonify({
            "name": name,
            "type": t,
            "outgoing": outgoing,
            "incoming": incoming,
            "degree": G.degree(name),
            "wiki_content": wiki,
        })

    @app.route("/api/entity/<path:name>/update", methods=["POST"])
    def api_update_entity(name):
        err = _check_write()
        if err:
            return err
        if len(name) > 500:
            return jsonify({"error": "实体名过长"}), 400
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "需要 application/json 对象"}), 400
        try:
            entity_type = data.get("type")
            if entity_type is not None:
                if (not isinstance(entity_type, str) or not entity_type.strip()
                        or len(entity_type.strip()) > 200):
                    raise ValueError("无效的实体类型")
                entity_type = entity_type.strip()
            outgoing = _normalize_edges(data.get("outgoing"), "target") if "outgoing" in data else None
            incoming = _normalize_edges(data.get("incoming"), "source") if "incoming" in data else None
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        def mutate(graph):
            if name not in graph:
                graph.add_node(name, types=set())
            if entity_type is not None:
                graph.nodes[name]["types"] = {entity_type}
            if outgoing is not None:
                _apply_edge_rows(graph, name, outgoing, outgoing=True)
            if incoming is not None:
                _apply_edge_rows(graph, name, incoming, outgoing=False)

        try:
            _commit(mutate)
        except Exception as exc:
            print(f"Update entity failed, in-memory graph unchanged: {type(exc).__name__}: {exc}")
            return jsonify({"error": "保存失败，图谱未修改"}), 500
        return jsonify({"ok": True, "stats": st})

    @app.route("/api/entity/<path:name>/delete", methods=["POST"])
    def api_delete_entity(name):
        err = _check_write()
        if err:
            return err
        if name not in G:
            return jsonify({"error": "not found"}), 404
        try:
            _commit(lambda graph: graph.remove_node(name))
        except Exception as exc:
            print(f"Delete entity failed, in-memory graph unchanged: {type(exc).__name__}: {exc}")
            return jsonify({"error": "保存失败，图谱未修改"}), 500
        return jsonify({"ok": True, "stats": st})

    @app.route("/api/relations")
    def api_relations():
        return jsonify(sorted(all_relations))

    @app.route("/api/graph-data")
    def api_graph_data():
        limit = request.args.get("limit", default=500, type=int)
        sample = request.args.get("sample", default="1") != "0"

        nodes_list = list(G.nodes(data=True))
        if sample and limit and len(nodes_list) > limit:
            # 取度数最高的 limit 个节点，连同它们之间的边，避免一次性灌入超大图谱
            top = sorted(nodes_list, key=lambda x: -G.degree(x[0]))[:limit]
            top_ids = {n for n, _ in top}
            nodes_data = [_node_obj(n, attrs) for n, attrs in top]
            edges_data = [
                {"source": u, "target": v, "relation": a.get("relation", "RELATED_TO"), "confidence": a.get("confidence", 0)}
                for u, v, a in G.edges(data=True)
                if u in top_ids and v in top_ids
            ]
            sampled = True
        else:
            nodes_data = [_node_obj(n, attrs) for n, attrs in nodes_list]
            edges_data = [
                {"source": u, "target": v, "relation": a.get("relation", "RELATED_TO"), "confidence": a.get("confidence", 0)}
                for u, v, a in G.edges(data=True)
            ]
            sampled = False

        return jsonify({
            "nodes": nodes_data,
            "edges": edges_data,
            "sampled": sampled,
            "total_nodes": G.number_of_nodes(),
            "total_edges": G.number_of_edges(),
        })

    @app.route("/api/graph-full")
    def api_graph_full():
        """返回完整图谱（全部节点/边），供 WebGL 全量渲染使用，不做采样。"""
        nodes_data = [_node_obj(n, attrs) for n, attrs in G.nodes(data=True)]
        edges_data = [
            {"source": u, "target": v, "relation": a.get("relation", "RELATED_TO"),
             "confidence": a.get("confidence", 0)}
            for u, v, a in G.edges(data=True)
        ]
        return jsonify({
            "nodes": nodes_data,
            "edges": edges_data,
            "sampled": False,
            "total_nodes": G.number_of_nodes(),
            "total_edges": G.number_of_edges(),
        })

    @app.route("/api/ego/<path:name>")
    def api_ego(name):
        """返回以 name 为中心的 ego 邻域子图（N 跳）。用于「局部图谱」视图。"""
        hops = int(request.args.get("hops", 2))
        hops = max(1, min(hops, 3))
        if name not in G:
            return jsonify({"error": "Entity not found"}), 404

        visited = {name}
        frontier = {name}
        for _ in range(hops):
            nxt = set()
            for n in frontier:
                for nb in set(G.successors(n)) | set(G.predecessors(n)):
                    if nb not in visited:
                        visited.add(nb)
                        nxt.add(nb)
            frontier = nxt

        sub = G.subgraph(visited)
        nodes_data = [_node_obj(n, sub.nodes[n]) for n in sub.nodes()]
        edges_data = [
            {"source": u, "target": v, "relation": a.get("relation", "RELATED_TO"), "confidence": a.get("confidence", 0)}
            for u, v, a in sub.edges(data=True)
        ]
        return jsonify({
            "nodes": nodes_data,
            "edges": edges_data,
            "center": name,
            "hops": hops,
            "sampled": False,
            "total_nodes": G.number_of_nodes(),
        })

    # ---- RAG Search ----
    @app.route("/api/rag-search")
    def api_rag_search():
        q = request.args.get("q", "").strip()
        k = int(request.args.get("k", 5))
        if not q:
            return jsonify({"error": "missing q"}), 400

        vs_path = os.path.join(BASE_DIR, "data", "chunks", "vector_index.json")
        vs = VectorStore.load(vs_path)

        vector_results = []
        if vs.vectors is not None and len(vs.chunks) > 0:
            hits = vs.query(q, k=k)
            for r in hits:
                vector_results.append({
                    "source": r["chunk"].get("source", ""),
                    "text": r["chunk"]["text"][:300],
                    "score": r["score"],
                })

        graph_results = []
        ql = q.lower()
        for n in G.nodes():
            if ql in n.lower():
                nd = G.nodes[n]
                t = nd.get("types", set())
                if isinstance(t, set):
                    t = ", ".join(sorted(t)) if t else "ENTITY"
                graph_results.append({
                    "name": n,
                    "type": t,
                    "degree": G.degree(n),
                })
                if len(graph_results) >= 10:
                    break

        return jsonify({
            "vector": vector_results,
            "graph": graph_results,
        })

    @app.route("/api/entity/<path:name>/sync-wiki", methods=["POST"])
    def api_sync_wiki(name):
        err = _check_write()
        if err:
            return err
        if name not in G:
            return jsonify({"error": "not found"}), 404

        entities_dir = os.path.join(WIKI_DIR, "entities")
        safe = re.sub(r'[^\w\u4e00-\u9fff\s-]', '', name)
        safe = re.sub(r'\s+', '_', safe.strip())
        fp = os.path.join(entities_dir, safe + ".md") if safe else None

        if not fp or not os.path.isfile(fp):
            return jsonify({"error": "Wiki page not found"}), 404

        def mutate(graph):
            syncer = WikiSync(graph, WIKI_DIR)
            changes = syncer.diff_entity(name, filepath=fp)
            if changes and syncer._has_changes(changes):
                return syncer.apply_changes(changes, dry_run=False)
            return None

        try:
            applied = _commit(mutate)
        except Exception as exc:
            print(f"Sync wiki failed, in-memory graph unchanged: {type(exc).__name__}: {exc}")
            return jsonify({"error": "同步失败，图谱未修改"}), 500
        actions = applied["actions"] if applied else []
        return jsonify({"ok": True, "actions": actions})

    return app
