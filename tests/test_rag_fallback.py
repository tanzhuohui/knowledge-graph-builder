"""Embedding 降级后索引/查询后端一致性测试。"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from src.vector_store import VectorStore


def _config(model="m1"):
    return {
        "llm": {
            "provider": "openai",
            "model": model,
            "base_url": "https://example.test/v1",
            "embedding": {"model": "embed-1", "base_url": "https://example.test/v1"},
        }
    }


CHUNKS = [
    {"id": "c1", "source": "a.md", "text": "alpha beta gamma"},
    {"id": "c2", "source": "b.md", "text": "beta delta"},
]


class TestRagFallback(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="kgb-rag-")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)

    def _build_fallback(self, config=None):
        store = VectorStore(llm_config=config or _config())
        with patch("src.vector_store.call_embedding_api", side_effect=RuntimeError("offline")) as api, \
                patch("src.vector_store.time.sleep"):
            store.build_index(CHUNKS)
            return store, api

    def test_fallback_index_queries_locally_without_api(self):
        store, api = self._build_fallback()
        self.assertEqual(store.backend, "tfidf-fallback")
        api.reset_mock()
        with patch("src.vector_store.call_embedding_api", side_effect=AssertionError("must not call API")):
            results = store.query("alpha", k=2)
        self.assertTrue(results)
        self.assertEqual(results[0]["chunk"]["id"], "c1")
        self.assertEqual(api.call_count, 0)

    def test_fallback_index_survives_save_load_and_queries(self):
        store, _ = self._build_fallback()
        path = os.path.join(self.tmpdir, "vector.json")
        store.save(path)
        loaded = VectorStore.load(path, _config())
        self.assertEqual(loaded.backend, "tfidf-fallback")
        self.assertFalse(loaded.needs_rebuild(CHUNKS))
        with patch("src.vector_store.call_embedding_api", side_effect=AssertionError("must not call API")):
            results = loaded.query("delta", k=1)
        self.assertEqual(results[0]["chunk"]["id"], "c2")

    def test_api_backend_without_config_or_with_changed_config_raises(self):
        store = VectorStore(llm_config=None)
        store.backend = "api"
        store.vectors = [[0.1, 0.2]]
        with self.assertRaises(RuntimeError):
            store._query_vector("alpha")

        store = VectorStore(llm_config=_config("m2"))
        store.backend = "api"
        store._embedding_signature = __import__(
            "src.vector_store", fromlist=["embedding_signature"]
        ).embedding_signature(_config("m1"))
        with self.assertRaises(RuntimeError):
            store._query_vector("alpha")

    def test_embedding_config_change_marks_index_for_rebuild(self):
        store, _ = self._build_fallback(_config("m1"))
        store.llm_config = _config("m2")
        self.assertTrue(store.needs_rebuild(CHUNKS))


if __name__ == "__main__":
    unittest.main()
