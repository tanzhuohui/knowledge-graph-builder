"""Web UI 保存一致性、鉴权与 CSRF 防护的集成测试。"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

import networkx as nx

import src.webui.app as webui
import src.webui.graph_store as graph_store


class TestWebUIEditAndAuth(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="kgb-webui-")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.graphs = os.path.join(self.tmpdir, "graphs")
        self.wiki = os.path.join(self.tmpdir, "wiki")
        self.entities = os.path.join(self.wiki, "entities")
        self.chunks = os.path.join(self.tmpdir, "chunks")
        os.makedirs(self.graphs)
        os.makedirs(self.entities)
        os.makedirs(self.chunks)
        for name in ("GRAPHS_DIR", "WIKI_DIR", "ENTITIES_DIR", "CHUNKS_DIR"):
            patcher = patch.object(graph_store, name, {
                "GRAPHS_DIR": self.graphs, "WIKI_DIR": self.wiki,
                "ENTITIES_DIR": self.entities, "CHUNKS_DIR": self.chunks,
            }[name])
            patcher.start()
            self.addCleanup(patcher.stop)

        graph = nx.DiGraph()
        graph.add_node("A", types={"PERSON"})
        graph.add_node("B", types={"ORG"})
        graph.add_node("C", types={"ORG"})
        graph.add_edge(
            "A", "B", relation="WROTE", confidence=0.8,
            source_text="original outgoing evidence", source_chunk="chunk-out",
            relations=[{
                "relation": "WROTE", "confidence": 0.8,
                "source_text": "original outgoing evidence", "source_chunk": "chunk-out",
            }],
        )
        graph.add_edge(
            "C", "A", relation="REVIEWS", confidence=0.6,
            source_text="original incoming evidence", source_chunk="chunk-in",
            relations=[{
                "relation": "REVIEWS", "confidence": 0.6,
                "source_text": "original incoming evidence", "source_chunk": "chunk-in",
            }],
        )
        graph_store.save_graph(graph)

    def _header(self):
        return {"Authorization": "Bearer test-token-123"}

    def test_explicit_token_requires_login_and_sets_hardened_cookie(self):
        app = webui.create_app(write_token="test-token-123", auto_login=False)
        client = app.test_client()
        self.assertEqual(client.get("/api/stats").status_code, 401)
        self.assertEqual(client.get("/?token=test-token-123").status_code, 401)
        self.assertEqual(client.get("/").status_code, 401)
        self.assertEqual(
            client.post("/api/auth", json={"token": "wrong"}).status_code, 403
        )
        response = client.post("/api/auth", json={"token": "test-token-123"})
        self.assertEqual(response.status_code, 200)
        cookie = response.headers.get("Set-Cookie", "")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertNotIn("test-token-123", cookie)
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.get("/api/stats").status_code, 200)

    def test_local_auto_login_and_cookie_csrf_rules(self):
        app = webui.create_app()
        client = app.test_client()
        self.assertEqual(client.get("/api/stats").status_code, 401)
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.get("/api/stats").status_code, 200)

        payload = {"type": "ORG"}
        self.assertEqual(client.post("/api/entity/A/update", json=payload).status_code, 403)
        evil = client.post(
            "/api/entity/A/update", json=payload,
            headers={"X-Requested-With": "XMLHttpRequest", "Origin": "http://evil.example"},
        )
        self.assertEqual(evil.status_code, 403)
        ok = client.post(
            "/api/entity/A/update", json=payload,
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        self.assertEqual(ok.status_code, 200)

    def test_header_token_allows_api_write_without_browser_csrf_header(self):
        app = webui.create_app(write_token="test-token-123", auto_login=False)
        client = app.test_client()
        response = client.post(
            "/api/entity/A/update", json={"type": "ORG"}, headers=self._header()
        )
        self.assertEqual(response.status_code, 200)

    def test_update_preserves_outgoing_and_incoming_provenance(self):
        app = webui.create_app(write_token="test-token-123", auto_login=False)
        client = app.test_client()
        payload = {
            "type": "PERSON",
            "outgoing": [
                {"relation": "WROTE", "target": "B", "confidence": 0.95}
            ],
            "incoming": [
                {"relation": "REVIEWS", "source": "C", "confidence": 0.7},
                {"relation": "MENTIONS", "source": "D", "confidence": 0.5},
            ],
        }
        response = client.post(
            "/api/entity/A/update", json=payload, headers=self._header()
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))

        # 重新创建应用，确认内容已经落盘且来源字段没有丢失。
        client2 = webui.create_app(
            write_token="test-token-123", auto_login=False
        ).test_client()
        detail = client2.get("/api/entity/A", headers=self._header()).get_json()
        outgoing = {e["target"]: e for e in detail["outgoing"]}
        incoming = {e["source"]: e for e in detail["incoming"]}
        self.assertEqual(outgoing["B"]["confidence"], 0.95)
        self.assertEqual(outgoing["B"]["source_text"], "original outgoing evidence")
        self.assertEqual(outgoing["B"]["source_chunk"], "chunk-out")
        self.assertEqual(incoming["C"]["confidence"], 0.7)
        self.assertEqual(incoming["C"]["source_text"], "original incoming evidence")
        self.assertEqual(incoming["C"]["source_chunk"], "chunk-in")
        self.assertIn("D", incoming)
        self.assertEqual(incoming["D"]["source_text"], "")
        self.assertEqual(client2.get("/api/stats", headers=self._header()).get_json()["edges"], 3)

    def test_update_rejects_bad_payload_without_changing_graph(self):
        app = webui.create_app(write_token="test-token-123", auto_login=False)
        client = app.test_client()
        bad = client.post(
            "/api/entity/A/update",
            json={"outgoing": [{"target": "B", "relation": "WROTE", "confidence": "high"}]},
            headers=self._header(),
        )
        self.assertEqual(bad.status_code, 400)
        detail = client.get("/api/entity/A", headers=self._header()).get_json()
        self.assertEqual(detail["outgoing"][0]["target"], "B")
        self.assertEqual(detail["outgoing"][0]["source_text"], "original outgoing evidence")

    def test_save_failure_rolls_back_in_memory_graph(self):
        app = webui.create_app(write_token="test-token-123", auto_login=False)
        client = app.test_client()
        with patch.object(webui, "save_graph", side_effect=OSError("disk full")):
            failed = client.post(
                "/api/entity/A/update", json={"outgoing": []}, headers=self._header()
            )
        self.assertEqual(failed.status_code, 500)
        detail = client.get("/api/entity/A", headers=self._header()).get_json()
        self.assertEqual({e["target"] for e in detail["outgoing"]}, {"B"})

    def test_frontend_edit_form_no_longer_uses_unexecuted_inline_script(self):
        html = webui.INDEX_HTML
        with open(os.path.join(webui.STATIC_DIR, "app.js"), encoding="utf-8") as f:
            script = f.read()
        self.assertNotIn("<script>initEditForm", html)
        self.assertIn("if (state.editing) initEditForm(d);", script)
        self.assertIn('id="save-entity-btn"', script)
        self.assertNotIn("authParam", script)
        self.assertIn("'X-Requested-With': 'XMLHttpRequest'", script)
        self.assertIn("escapeHtml(r)", script)
        self.assertIn('/static/app.js', html)

    def test_static_assets_and_vendor_are_served(self):
        app = webui.create_app()
        client = app.test_client()
        for path in ("/static/app.js", "/static/app.css", "/static/login.js",
                     "/static/login.css", "/vendor/sigma.min.js"):
            response = client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertGreater(len(response.data), 0)
            response.close()
        index = client.get("/")
        self.assertEqual(index.status_code, 200)
        self.assertIn(b'/static/app.js', index.data)
        index.close()


if __name__ == "__main__":
    unittest.main()
