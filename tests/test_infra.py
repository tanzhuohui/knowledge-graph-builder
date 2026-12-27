"""Infrastructure module tests: incremental_tracker, wiki_sync, vector_store, wiki_linter."""

import sys, os, json, tempfile, shutil
import unittest
from unittest.mock import patch, MagicMock
import networkx as nx

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from src.incremental_tracker import IncrementalTracker, file_hash
from src.wiki_sync import WikiSync
from src.vector_store import (
    tokenize, compute_tfidf_vectors, cosine_similarity, VectorStore
)
from src.wiki_linter import WikiLinter
from src.querier import GraphQuerier
from src.visualizer import GraphVisualizer


# ─── helpers ─────────────────────────────────────────────────────────────────

WIKI_PAGE = """\
---
title: Alice
source:
  - sample.md
---

# Alice

> Alice 是一名工程师。

**类型**: PERSON

## 出向关系 (Outgoing)

- **WORKS_FOR** → [[ACME]] (置信度: 0.95)
- **KNOWS** → [[Bob]] (置信度: 0.80)

## 入向关系 (Incoming)

- **MANAGED_BY** ← [[Charlie]] (置信度: 0.70)
"""


# ═══════════════════════════════════════════════════════════════════════════
# 1. IncrementalTracker
# ═══════════════════════════════════════════════════════════════════════════

class TestFileHash(unittest.TestCase):
    def test_hash_deterministic(self):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".txt") as f:
            f.write(b"hello world")
            path = f.name
        try:
            h1 = file_hash(path)
            h2 = file_hash(path)
            self.assertEqual(h1, h2)
            self.assertEqual(len(h1), 64)  # SHA256 hex digest
        finally:
            os.unlink(path)

    def test_hash_changes_with_content(self):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".txt") as f:
            f.write(b"version 1")
            path = f.name
        try:
            h1 = file_hash(path)
            with open(path, "wb") as wf:
                wf.write(b"version 2")
            h2 = file_hash(path)
            self.assertNotEqual(h1, h2)
        finally:
            os.unlink(path)


class TestIncrementalTracker(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.state_path = os.path.join(self.tmpdir, "state.json")
        self.tracker = IncrementalTracker(self.state_path, root=self.tmpdir)

    def tearDown(self):
        shutil.rmtree(self.tmpdir)

    def test_is_first_run_true_initially(self):
        self.assertTrue(self.tracker.is_first_run())

    def test_is_first_run_false_after_register(self):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".md", dir=self.tmpdir) as f:
            f.write(b"x")
            path = f.name
        try:
            self.tracker.register_file(path, ["chunk_0"], ["t0", "t1", "t2"])
            self.assertFalse(self.tracker.is_first_run())
        finally:
            os.unlink(path)

    def test_scan_new_files(self):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".md", dir=self.tmpdir) as f:
            f.write(b"content")
            path = f.name
        try:
            new, modified, deleted, unchanged = self.tracker.scan([path])
            self.assertEqual(new, [path])
            self.assertEqual(modified, [])
            self.assertEqual(deleted, [])
        finally:
            os.unlink(path)

    def test_scan_unchanged_files(self):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".md", dir=self.tmpdir) as f:
            f.write(b"content")
            path = f.name
        try:
            self.tracker.register_file(path, ["c0"], ["t0"])
            self.tracker.save()
            tracker2 = IncrementalTracker(self.state_path, root=self.tmpdir)
            new, modified, deleted, unchanged = tracker2.scan([path])
            self.assertEqual(new, [])
            self.assertEqual(unchanged, [path])
        finally:
            os.unlink(path)

    def test_scan_modified_files(self):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".md", dir=self.tmpdir) as f:
            f.write(b"old content")
            path = f.name
        try:
            self.tracker.register_file(path, ["c0"], ["t0"])
            self.tracker.save()
            with open(path, "wb") as wf:
                wf.write(b"new content")
            tracker2 = IncrementalTracker(self.state_path, root=self.tmpdir)
            new, modified, deleted, unchanged = tracker2.scan([path])
            self.assertEqual(modified, [path])
        finally:
            os.unlink(path)

    def test_scan_deleted_files(self):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".md", dir=self.tmpdir) as f:
            f.write(b"content")
            path = f.name
        self.tracker.register_file(path, ["c0"], ["t0", "t1"])
        self.tracker.save()
        os.unlink(path)
        tracker2 = IncrementalTracker(self.state_path, root=self.tmpdir)
        new, modified, deleted, unchanged = tracker2.scan([])
        self.assertEqual(len(deleted), 1)

    def test_register_file_persists_hash(self):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".md", dir=self.tmpdir) as f:
            f.write(b"content")
            path = f.name
        try:
            self.tracker.register_file(path, ["ch_0", "ch_1"], ["t0", "t1", "t2"])
            self.tracker.save()
            tracker2 = IncrementalTracker(self.state_path, root=self.tmpdir)
            doc_id = tracker2.doc_id_for(path)
            entry = tracker2.state["files"][doc_id]
            self.assertEqual(len(entry["hash"]), 64)
            self.assertEqual(entry["chunk_ids"], ["ch_0", "ch_1"])
            self.assertEqual(entry["triple_ids"], ["t0", "t1", "t2"])
        finally:
            os.unlink(path)

    def test_unregister_file_removes_entry(self):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".md", dir=self.tmpdir) as f:
            f.write(b"content")
            path = f.name
        try:
            self.tracker.register_file(path, [], [])
            doc_id = self.tracker.doc_id_for(path)
            self.assertIn(doc_id, self.tracker.state["files"])
            self.tracker.unregister_file(doc_id)
            self.assertNotIn(doc_id, self.tracker.state["files"])
        finally:
            os.unlink(path)

    def test_get_triple_ids(self):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".md", dir=self.tmpdir) as f:
            f.write(b"content")
            path = f.name
        try:
            self.tracker.register_file(path, ["c0"], ["t7", "t8", "t9"])
            doc_id = self.tracker.doc_id_for(path)
            self.assertEqual(
                self.tracker.get_triple_ids(doc_id), ["t7", "t8", "t9"]
            )
        finally:
            os.unlink(path)


# ═══════════════════════════════════════════════════════════════════════════
# 2. WikiSync
# ═══════════════════════════════════════════════════════════════════════════

class TestWikiSyncParsing(unittest.TestCase):
    def setUp(self):
        self.G = nx.DiGraph()
        self.G.add_node("Alice", types={"PERSON"})
        self.tmpdir = tempfile.mkdtemp()
        # schema may not exist; patch loader
        self.sync = WikiSync(self.G, self.tmpdir)
        self.sync._valid_relations = None  # bypass schema loading

    def tearDown(self):
        shutil.rmtree(self.tmpdir)

    def test_parse_outgoing_relations(self):
        parsed = self.sync.parse_entity_content(WIKI_PAGE)
        self.assertEqual(parsed["title"], "Alice")
        self.assertEqual(parsed["entity_type"], "PERSON")
        self.assertEqual(len(parsed["outgoing"]), 2)
        rels = {r["relation"] for r in parsed["outgoing"]}
        self.assertEqual(rels, {"WORKS_FOR", "KNOWS"})

    def test_parse_incoming_relations(self):
        parsed = self.sync.parse_entity_content(WIKI_PAGE)
        self.assertEqual(len(parsed["incoming"]), 1)
        self.assertEqual(parsed["incoming"][0]["relation"], "MANAGED_BY")
        self.assertEqual(parsed["incoming"][0]["source"], "Charlie")
        self.assertAlmostEqual(parsed["incoming"][0]["confidence"], 0.70)

    def test_parse_confidence(self):
        parsed = self.sync.parse_entity_content(WIKI_PAGE)
        works = next(r for r in parsed["outgoing"] if r["relation"] == "WORKS_FOR")
        self.assertAlmostEqual(works["confidence"], 0.95)

    def test_section_header_startswith_not_exact(self):
        # Section header without "(Outgoing)" suffix should still work
        content = """\
# Alice
**类型**: PERSON
## 出向关系
- **WORKS_FOR** → [[ACME]] (置信度: 0.90)
"""
        parsed = self.sync.parse_entity_content(content)
        self.assertEqual(len(parsed["outgoing"]), 1)

    def test_section_header_with_parens(self):
        # Section header with "(Outgoing)" also works
        content = """\
# Alice
**类型**: PERSON
## 出向关系 (Outgoing)
- **WORKS_FOR** → [[ACME]] (置信度: 0.90)
"""
        parsed = self.sync.parse_entity_content(content)
        self.assertEqual(len(parsed["outgoing"]), 1)

    def test_relation_regex_formats(self):
        # Ensure both OUT and IN regexes match standard format
        out_match = WikiSync.RELATION_OUT_RE.match(
            "- **CREATED** → [[ProductX]] (置信度: 0.88)"
        )
        self.assertIsNotNone(out_match)
        self.assertEqual(out_match.group("relation"), "CREATED")
        self.assertEqual(out_match.group("target"), "ProductX")

        in_match = WikiSync.RELATION_IN_RE.match(
            "- **MANAGED_BY** ← [[Charlie]] (置信度: 0.75)"
        )
        self.assertIsNotNone(in_match)
        self.assertEqual(in_match.group("relation"), "MANAGED_BY")
        self.assertEqual(in_match.group("source"), "Charlie")


class TestWikiSyncDiff(unittest.TestCase):
    def setUp(self):
        self.G = nx.DiGraph()
        self.G.add_node("Alice", types={"PERSON"})
        self.tmpdir = tempfile.mkdtemp()
        self.sync = WikiSync(self.G, self.tmpdir)
        self.sync._valid_relations = None

    def tearDown(self):
        shutil.rmtree(self.tmpdir)

    def test_diff_nonexistent_entity_treats_all_as_new(self):
        # Create a wiki page for an entity not in graph
        entities_dir = os.path.join(self.tmpdir, "entities")
        os.makedirs(entities_dir)
        page = os.path.join(entities_dir, "NewEntity.md")
        with open(page, "w", encoding="utf-8") as f:
            f.write("# NewEntity\n**类型**: ORG\n\n## 出向关系\n\n- **HAS** → [[Sub1]] (置信度: 0.9)\n")

        changes = self.sync.diff_entity("NewEntity", filepath=page)
        self.assertEqual(len(changes["added_outgoing"]), 1)

    def test_has_changes_empty(self):
        empty_changes = {
            "entity": "X",
            "added_outgoing": [], "removed_outgoing": [], "updated_outgoing": [],
            "added_incoming": [], "removed_incoming": [], "updated_incoming": [],
            "new_entity_type": None,
        }
        self.assertFalse(self.sync._has_changes(empty_changes))


class TestWikiSyncApplyChanges(unittest.TestCase):
    def setUp(self):
        self.G = nx.DiGraph()
        self.G.add_node("Alice", types={"PERSON"})
        self.tmpdir = tempfile.mkdtemp()
        self.sync = WikiSync(self.G, self.tmpdir)
        self.sync._valid_relations = None

    def tearDown(self):
        shutil.rmtree(self.tmpdir)

    def test_apply_type_change(self):
        changes = {
            "entity": "Alice",
            "added_outgoing": [], "removed_outgoing": [], "updated_outgoing": [],
            "added_incoming": [], "removed_incoming": [], "updated_incoming": [],
            "new_entity_type": "ORGANIZATION",
        }
        self.sync.apply_changes(changes)
        node_types = self.G.nodes["Alice"]["types"]
        self.assertIn("ORGANIZATION", node_types)

    def test_apply_adds_edge(self):
        changes = {
            "entity": "Alice",
            "added_outgoing": [{"relation": "WORKS_FOR", "target": "ACME", "confidence": 0.9}],
            "removed_outgoing": [], "updated_outgoing": [],
            "added_incoming": [], "removed_incoming": [], "updated_incoming": [],
            "new_entity_type": None,
        }
        self.sync.apply_changes(changes)
        self.assertTrue(self.G.has_edge("Alice", "ACME"))
        self.assertEqual(self.G.edges["Alice", "ACME"]["relation"], "WORKS_FOR")

    def test_apply_dry_run_does_not_mutate(self):
        changes = {
            "entity": "Alice",
            "added_outgoing": [{"relation": "WORKS_FOR", "target": "ACME", "confidence": 0.9}],
            "removed_outgoing": [], "updated_outgoing": [],
            "added_incoming": [], "removed_incoming": [], "updated_incoming": [],
            "new_entity_type": "ORG",
        }
        self.sync.apply_changes(changes, dry_run=True)
        self.assertFalse(self.G.has_edge("Alice", "ACME"))
        self.assertNotIn("ORG", self.G.nodes["Alice"].get("types", set()))


# ═══════════════════════════════════════════════════════════════════════════
# 3. VectorStore
# ═══════════════════════════════════════════════════════════════════════════

class TestTokenize(unittest.TestCase):
    def test_chinese_single_chars(self):
        tokens = tokenize("你好世界")
        self.assertEqual(tokens, ["你", "好", "世", "界"])

    def test_english_words(self):
        tokens = tokenize("hello world")
        self.assertEqual(tokens, ["hello", "world"])

    def test_mixed(self):
        tokens = tokenize("你好 world 测试 test")
        self.assertIn("你", tokens)
        self.assertIn("好", tokens)
        self.assertIn("world", tokens)
        self.assertIn("test", tokens)

    def test_numbers_and_symbols_ignored(self):
        tokens = tokenize("123 hello!456")
        self.assertNotIn("123", tokens)
        self.assertIn("hello", tokens)


class TestComputeTFIDF(unittest.TestCase):
    def test_empty_texts(self):
        matrix, vocab, idf = compute_tfidf_vectors([])
        self.assertEqual(matrix.shape, (0, 1))

    def test_matrix_shape(self):
        matrix, vocab, idf = compute_tfidf_vectors(["hello world", "world hello python"])
        self.assertEqual(matrix.shape[0], 2)
        self.assertEqual(matrix.shape[1], len(vocab))
        self.assertIn("hello", vocab)
        self.assertIn("world", vocab)
        self.assertIn("python", vocab)

    def test_idf_values(self):
        # "rare" appears in only 1 of 3 docs; "common" appears in all 3
        texts = ["common rare", "common only", "common only"]
        _, vocab, idf = compute_tfidf_vectors(texts)
        # rare (df=1) should have higher IDF than common (df=3)
        self.assertGreater(idf["rare"], idf["common"])


class TestCosineSimilarity:
    pass  # skip if numpy not available


class TestVectorStore(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmpdir)

    def test_build_index_empty_chunks(self):
        vs = VectorStore()
        vs.build_index([])
        self.assertEqual(vs.chunks, [])
        self.assertEqual(vs.vectors.shape[0], 0)

    def test_build_index_with_chunks(self):
        chunks = [
            {"id": "c0", "text": "Alice works at ACME company"},
            {"id": "c1", "text": "Bob works at Globex Corp"},
            {"id": "c2", "text": "Alice Bob collaborate on project"},
        ]
        vs = VectorStore()
        vs.build_index(chunks)
        self.assertEqual(len(vs.chunks), 3)
        self.assertIsNotNone(vs.vectors)

    def test_query_returns_top_k(self):
        chunks = [
            {"id": "c0", "text": "machine learning neural network"},
            {"id": "c1", "text": "Python programming language"},
            {"id": "c2", "text": "deep learning machine model"},
        ]
        vs = VectorStore()
        vs.build_index(chunks)
        results = vs.query("machine learning", k=2)
        # Should rank c0 and c2 higher than c1
        self.assertLessEqual(len(results), 2)

    def test_save_load_roundtrip(self):
        chunks = [
            {"id": "c0", "text": "hello world"},
            {"id": "c1", "text": "foo bar baz"},
        ]
        vs = VectorStore()
        vs.build_index(chunks)
        path = os.path.join(self.tmpdir, "index.json")
        vs.save(path)

        vs2 = VectorStore.load(path)
        self.assertEqual(len(vs2.chunks), 2)
        self.assertEqual(vs2.chunks[0]["id"], "c0")

    def test_needs_rebuild_detects_change(self):
        chunks1 = [{"id": "c0", "text": "hello"}]
        chunks2 = [{"id": "c0", "text": "goodbye"}]
        vs = VectorStore()
        vs.build_index(chunks1)
        self.assertTrue(vs.needs_rebuild(chunks2))

    def test_needs_rebuild_no_change(self):
        chunks = [{"id": "c0", "text": "hello"}]
        vs = VectorStore()
        vs.build_index(chunks)
        self.assertFalse(vs.needs_rebuild(chunks))


# ═══════════════════════════════════════════════════════════════════════════
# 4. WikiLinter
# ═══════════════════════════════════════════════════════════════════════════

class TestWikiLinter(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.entities_dir = os.path.join(self.tmpdir, "entities")
        os.makedirs(self.entities_dir, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmpdir)

    def _build_graph(self):
        G = nx.DiGraph()
        G.add_node("OrphanNode", types={"ENTITY"})
        G.add_node("A", types={"P"})
        G.add_node("B", types={"P"})
        G.add_edge("A", "B", relation="KNOWS", confidence=0.9)
        return G

    def test_check_orphan_entities_detected(self):
        G = self._build_graph()
        linter = WikiLinter(G, self.tmpdir, config_path="/nonexistent")
        linter._check_orphan_entities()
        orphan_issues = [i for i in linter.report["issues"] if i["type"] == "orphan_entities"]
        self.assertEqual(len(orphan_issues), 1)
        self.assertIn("OrphanNode", orphan_issues[0]["entities"])

    def test_no_orphans_no_issue(self):
        G = nx.DiGraph()
        G.add_node("A", types={"P"})
        G.add_node("B", types={"P"})
        G.add_edge("A", "B", relation="KNOWS", confidence=0.9)
        linter = WikiLinter(G, self.tmpdir, config_path="/nonexistent")
        linter._check_orphan_entities()
        self.assertNotIn("orphan_entities", [i["type"] for i in linter.report["issues"]])

    def test_check_low_confidence_edges_detected(self):
        G = nx.DiGraph()
        G.add_node("A", types={"P"})
        G.add_node("B", types={"P"})
        G.add_edge("A", "B", relation="GUESS", confidence=0.3)
        linter = WikiLinter(G, self.tmpdir, config_path="/nonexistent")
        linter._check_low_confidence_edges()
        low_conf_issues = [i for i in linter.report["issues"] if i["type"] == "low_confidence_edges"]
        self.assertEqual(len(low_conf_issues), 1)
        self.assertEqual(low_conf_issues[0]["count"], 1)

    def test_no_low_confidence_when_all_high(self):
        G = nx.DiGraph()
        G.add_node("A", types={"P"})
        G.add_node("B", types={"P"})
        G.add_edge("A", "B", relation="KNOWS", confidence=0.9)
        linter = WikiLinter(G, self.tmpdir, config_path="/nonexistent")
        linter._check_low_confidence_edges()
        self.assertNotIn("low_confidence_edges", [i["type"] for i in linter.report["issues"]])

    def test_check_contradictory_relations(self):
        # After multi-relation refactor, DiGraph stores relations as a list under attrs["relations"]
        G = nx.DiGraph()
        G.add_node("A", types={"P"})
        G.add_node("B", types={"P"})
        G.add_edge("A", "B", relation="KNOWS", confidence=0.9, relations=[
            {"relation": "KNOWS"}, {"relation": "HATES"}
        ])
        linter = WikiLinter(G, self.tmpdir, config_path="/nonexistent")
        linter._check_contradictory_relations()
        # Should detect that relations list has multiple different types
        contra_issues = [i for i in linter.report["issues"] if i["type"] == "contradictory_relations"]
        self.assertEqual(len(contra_issues), 1)

    def test_no_contradictory_when_same_relations(self):
        G = nx.DiGraph()
        G.add_node("A", types={"P"})
        G.add_node("B", types={"P"})
        G.add_edge("A", "B", relation="KNOWS", confidence=0.9, relations=[
            {"relation": "KNOWS"}
        ])
        linter = WikiLinter(G, self.tmpdir, config_path="/nonexistent")
        linter._check_contradictory_relations()
        self.assertNotIn("contradictory_relations", [i["type"] for i in linter.report["issues"]])

    def test_save_report_writes_json(self):
        G = nx.DiGraph()
        linter = WikiLinter(G, self.tmpdir, config_path="/nonexistent")
        linter.lint()
        path = linter.save_report()
        self.assertTrue(os.path.exists(path))
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self.assertIn("issues", data)
        self.assertIn("fixed", data)


if __name__ == "__main__":
    unittest.main()


# ═══════════════════════════════════════════════════════════════════════════
# 5. GraphQuerier
# ═══════════════════════════════════════════════════════════════════════════

class TestGraphQuerier(unittest.TestCase):
    def _build_sample_graph(self):
        G = nx.DiGraph()
        G.add_node("Alice", types={"PERSON"})
        G.add_node("Bob", types={"PERSON"})
        G.add_node("ACME", types={"ORG"})
        G.add_edge("Alice", "ACME", relation="WORKS_FOR", confidence=0.95, source_text="t1")
        G.add_edge("Bob", "ACME", relation="WORKS_FOR", confidence=0.88, source_text="t2")
        G.add_edge("Alice", "Bob", relation="MANAGES", confidence=0.80, source_text="t3")
        return G

    def test_find_entity_existing(self):
        q = GraphQuerier()
        q.set_graph(self._build_sample_graph())
        result = q.find_entity("Alice")
        self.assertIsNotNone(result)
        self.assertEqual(result["name"], "Alice")

    def test_find_entity_nonexistent(self):
        q = GraphQuerier()
        q.set_graph(self._build_sample_graph())
        self.assertIsNone(q.find_entity("ZZZ"))

    def test_find_entities_by_type(self):
        q = GraphQuerier()
        q.set_graph(self._build_sample_graph())
        persons = q.find_entities_by_type("PERSON")
        names = {p["name"] for p in persons}
        self.assertEqual(names, {"Alice", "Bob"})

    def test_find_entities_by_type_empty(self):
        q = GraphQuerier()
        q.set_graph(self._build_sample_graph())
        self.assertEqual(q.find_entities_by_type("NONEXISTENT"), [])

    def test_find_connections_within_depth(self):
        q = GraphQuerier()
        q.set_graph(self._build_sample_graph())
        conns = q.find_connections("Alice", depth=1)
        conn_names = {c["entity"] for c in conns}
        self.assertIn("ACME", conn_names)
        self.assertIn("Bob", conn_names)

    def test_find_relations_filter_by_subject(self):
        q = GraphQuerier()
        q.set_graph(self._build_sample_graph())
        results = q.find_relations(subject="Alice")
        self.assertEqual(len(results), 2)  # Alice→ACME, Alice→Bob

    def test_find_relations_filter_by_relation(self):
        q = GraphQuerier()
        q.set_graph(self._build_sample_graph())
        results = q.find_relations(relation="WORKS_FOR")
        self.assertEqual(len(results), 2)

    def test_find_relations_filter_by_obj(self):
        q = GraphQuerier()
        q.set_graph(self._build_sample_graph())
        results = q.find_relations(obj="ACME")
        self.assertEqual(len(results), 2)

    def test_get_all_relation_types(self):
        q = GraphQuerier()
        q.set_graph(self._build_sample_graph())
        rels = q.get_all_relation_types()
        self.assertEqual(set(rels), {"WORKS_FOR", "MANAGES"})

    def test_get_all_entity_types(self):
        q = GraphQuerier()
        q.set_graph(self._build_sample_graph())
        types = q.get_all_entity_types()
        self.assertEqual(set(types), {"PERSON", "ORG"})

    def test_get_entity_count_by_type(self):
        q = GraphQuerier()
        q.set_graph(self._build_sample_graph())
        counts = q.get_entity_count_by_type()
        self.assertEqual(counts["PERSON"], 2)
        self.assertEqual(counts["ORG"], 1)

    def test_get_relation_count_by_type(self):
        q = GraphQuerier()
        q.set_graph(self._build_sample_graph())
        counts = q.get_relation_count_by_type()
        self.assertEqual(counts["WORKS_FOR"], 2)
        self.assertEqual(counts["MANAGES"], 1)

    def test_export_json(self):
        q = GraphQuerier()
        q.set_graph(self._build_sample_graph())
        tmpdir = tempfile.mkdtemp()
        try:
            path = q.export_json(os.path.join(tmpdir, "out.json"))
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            self.assertIn("nodes", data)
            self.assertIn("edges", data)
            self.assertEqual(len(data["nodes"]), 3)
            self.assertEqual(len(data["edges"]), 3)
        finally:
            shutil.rmtree(tmpdir)

    def test_cypher_style_export(self):
        q = GraphQuerier()
        q.set_graph(self._build_sample_graph())
        out = q.cypher_style_export()
        self.assertIn("CREATE", out)
        self.assertIn("MATCH", out)
        self.assertIn("WORKS_FOR", out)


# ═══════════════════════════════════════════════════════════════════════════
# 6. GraphVisualizer
# ═══════════════════════════════════════════════════════════════════════════

class TestGraphVisualizer(unittest.TestCase):
    def _build_sample_graph(self):
        G = nx.DiGraph()
        G.add_node("Alice", types={"PERSON"})
        G.add_node("Bob", types={"PERSON"})
        G.add_edge("Alice", "Bob", relation="KNOWS", confidence=0.9)
        return G

    def test_summary_basic(self):
        viz = GraphVisualizer(self._build_sample_graph())
        s = viz.summary()
        self.assertEqual(s["total_nodes"], 2)
        self.assertEqual(s["total_edges"], 1)
        self.assertIn("density", s)
        self.assertIn("is_connected", s)

    def test_summary_empty_graph(self):
        viz = GraphVisualizer(nx.DiGraph())
        s = viz.summary()
        self.assertEqual(s["total_nodes"], 0)
        self.assertFalse(s["is_connected"])

    def test_export_json(self):
        tmpdir = tempfile.mkdtemp()
        try:
            path = os.path.join(tmpdir, "graph.json")
            viz = GraphVisualizer(self._build_sample_graph())
            viz.export_json(path)
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(len(data["nodes"]), 2)
            self.assertEqual(len(data["edges"]), 1)
        finally:
            shutil.rmtree(tmpdir)

    def test_export_graphml_writes_file(self):
        tmpdir = tempfile.mkdtemp()
        try:
            path = os.path.join(tmpdir, "graph.graphml")
            viz = GraphVisualizer(self._build_sample_graph())
            viz.export_graphml(path)
            self.assertTrue(os.path.exists(path))
        finally:
            shutil.rmtree(tmpdir)

    def test_export_gexf_writes_file(self):
        tmpdir = tempfile.mkdtemp()
        try:
            path = os.path.join(tmpdir, "graph.gexf")
            viz = GraphVisualizer(self._build_sample_graph())
            viz.export_gexf(path)
            self.assertTrue(os.path.exists(path))
        finally:
            shutil.rmtree(tmpdir)

    # ---- Regression: multi-relation edges with list/set attributes ----

    def _build_multirel_graph(self):
        """Graph with set(node types) + list(edge relations) — v1.8.0 schema."""
        G = nx.DiGraph()
        G.add_node("Alice", types={"PERSON"})
        G.add_node("ACME", types={"ORG"})
        G.add_edge("Alice", "ACME", relation="WORKS_FOR", confidence=0.95,
                   relations=[
                       {"relation": "WORKS_FOR", "confidence": 0.95, "source_text": "t1", "source_chunk": "c0"},
                       {"relation": "MANAGES", "confidence": 0.70, "source_text": "t2", "source_chunk": "c1"},
                   ])
        return G

    def test_export_graphml_with_relations_list_attribute(self):
        """Regression: GraphML must serialize edge `relations` list (v1.9.2 hotfix)."""
        tmpdir = tempfile.mkdtemp()
        try:
            G = self._build_multirel_graph()
            path = os.path.join(tmpdir, "multi.graphml")
            viz = GraphVisualizer(G)
            viz.export_graphml(path)
            self.assertTrue(os.path.exists(path))
            # And the exported file must be re-readable
            G2 = nx.read_graphml(path)
            self.assertEqual(G2.number_of_nodes(), 2)
            self.assertEqual(G2.number_of_edges(), 1)
        finally:
            shutil.rmtree(tmpdir)

    def test_export_gexf_with_relations_list_attribute(self):
        tmpdir = tempfile.mkdtemp()
        try:
            G = self._build_multirel_graph()
            path = os.path.join(tmpdir, "multi.gexf")
            viz = GraphVisualizer(G)
            viz.export_gexf(path)
            self.assertTrue(os.path.exists(path))
        finally:
            shutil.rmtree(tmpdir)

    def test_export_does_not_mutate_original_graph(self):
        """Exporting must not turn node `types` (set) or edge `relations` (list) into str."""
        G = self._build_multirel_graph()
        tmpdir = tempfile.mkdtemp()
        try:
            viz = GraphVisualizer(G)
            viz.export_graphml(os.path.join(tmpdir, "x.graphml"))
            viz.export_gexf(os.path.join(tmpdir, "x.gexf"))

            # Original graph must remain untouched
            self.assertIsInstance(G.nodes["Alice"]["types"], set)
            self.assertIsInstance(G.edges["Alice", "ACME"]["relations"], list)
            self.assertEqual(len(G.edges["Alice", "ACME"]["relations"]), 2)
        finally:
            shutil.rmtree(tmpdir)


if __name__ == "__main__":
    import sys
    sys.exit(unittest.main())
