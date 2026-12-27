"""多关系/多证据模型与 Wiki 双端同步的端到端测试。"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from src.graph_builder import GraphBuilder
from src.inferencer import GraphInferencer
from src.querier import GraphQuerier
from src.relation_model import add_evidence, get_edge_evidence
from src.wiki_builder import WikiBuilder
from src.wiki_sync import WikiSync


TRIPLES = [
    {"subject": "Alice", "subject_type": "PERSON", "object": "Beta", "object_type": "ORG",
     "relation": "WROTE", "confidence": 0.8, "source_chunk": "c0", "triple_id": "t1",
     "source_text": "A wrote the first document"},
    {"subject": "Alice", "subject_type": "PERSON", "object": "Beta", "object_type": "ORG",
     "relation": "WROTE", "confidence": 0.7, "source_chunk": "c1", "triple_id": "t2",
     "source_text": "A wrote the second document"},
    {"subject": "Alice", "subject_type": "PERSON", "object": "Beta", "object_type": "ORG",
     "relation": "MANAGES", "confidence": 0.9, "source_chunk": "c2", "triple_id": "t3",
     "source_text": "A manages B"},
    {"subject": "Beta", "subject_type": "ORG", "object": "Corp", "object_type": "ORG",
     "relation": "FOUNDED", "confidence": 0.85, "source_chunk": "c3", "triple_id": "t4",
     "source_text": "B founded C"},
    {"subject": "Dana", "subject_type": "PERSON", "object": "Alice", "object_type": "PERSON",
     "relation": "REVIEWS", "confidence": 0.6, "source_chunk": "c4", "triple_id": "t5",
     "source_text": "D reviews A"},
]


class TestMultiRelationWikiTruth(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="kgb-wiki-truth-")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.chunks = os.path.join(self.tmpdir, "chunks")
        self.wiki = os.path.join(self.tmpdir, "wiki")
        os.makedirs(self.chunks)

        self.builder = GraphBuilder()
        self.builder.build_from_triples(TRIPLES)
        self.graph = self.builder.graph
        self.pages_dir = os.path.join(self.wiki, "entities")
        self.wiki_builder = WikiBuilder(
            self.graph, self.wiki, config_path="/nonexistent",
            chunks_dir=self.chunks, max_workers=1,
        )
        self.wiki_builder.compile(resume=False, force=True)

    def _page(self, name):
        return os.path.join(self.pages_dir, self.wiki_builder._safe_filename(name) + ".md")

    def _read(self, name):
        with open(self._page(name), encoding="utf-8") as f:
            return f.read()

    def _write(self, name, text):
        with open(self._page(name), "w", encoding="utf-8") as f:
            f.write(text)

    def _sync(self):
        sync = WikiSync(self.graph, self.wiki, chunks_dir=self.chunks)
        sync._valid_relations = None
        return sync

    def test_graph_preserves_multiple_evidence_and_derives_primary(self):
        edge = self.graph.edges["Alice", "Beta"]
        self.assertEqual(len(edge["relations"]), 3)
        self.assertEqual(edge["confidence"], 0.9)
        self.assertEqual(edge["relation"], "MANAGES")
        self.assertEqual({e["source_chunk"] for e in edge["relations"]}, {"c0", "c1", "c2"})

        querier = GraphQuerier()
        querier.set_graph(self.graph)
        wrote = querier.find_relations(subject="Alice", relation="WROTE")
        self.assertEqual(len(wrote), 2)
        self.assertEqual({row["source_chunk"] for row in wrote}, {"c0", "c1"})
        self.assertEqual(querier.get_relation_count_by_type()["WROTE"], 2)

    def test_graphml_roundtrip_restores_all_evidence(self):
        path = os.path.join(self.tmpdir, "graph.graphml")
        self.builder.save_graphml(path)
        querier = GraphQuerier(graph_path=path)
        wrote = querier.find_relations(subject="Alice", relation="WROTE")
        self.assertEqual(len(wrote), 2)
        self.assertEqual({row["source_chunk"] for row in wrote}, {"c0", "c1"})
        self.assertTrue(all(row["evidence_id"].startswith("ev_") for row in wrote))

    def test_inferencer_uses_all_relation_evidence(self):
        inferred = GraphInferencer(self.graph).find_transitive_relations()
        relations = {
            (item["subject"], item["relation"], item["object"]) for item in inferred
        }
        self.assertIn(("Alice", "WROTE_VIA_FOUNDED", "Corp"), relations)
        self.assertIn(("Alice", "MANAGES_VIA_FOUNDED", "Corp"), relations)

    def test_wiki_builder_renders_all_evidence_and_roundtrips(self):
        parsed = self._sync().parse_entity_page(self._page("Alice"))
        self.assertEqual(len(parsed["outgoing"]), 3)
        self.assertEqual({item["source_chunk"] for item in parsed["outgoing"]}, {"c0", "c1", "c2"})
        self.assertTrue(all(item.get("evidence_id") for item in parsed["outgoing"]))
        incoming = self._sync().parse_entity_page(self._page("Beta"))["incoming"]
        self.assertEqual(len(incoming), 3)
        self.assertEqual(self._sync().diff_all_pages(), [])

    def test_removing_one_evidence_line_converges_without_other_page_resurrecting(self):
        removed_eid = next(
            entry["evidence_id"]
            for entry in get_edge_evidence(self.graph.edges["Alice", "Beta"])
            if entry["source_chunk"] == "c1"
        )
        lines = self._read("Alice").splitlines()
        kept = []
        skip_detail = False
        for line in lines:
            if f"eid:{removed_eid}" in line:
                skip_detail = True
                continue
            if skip_detail and line.startswith("  - "):
                skip_detail = False
                continue
            kept.append(line)
        self._write("Alice", "\n".join(kept))

        sync = self._sync()
        diffs = sync.diff_all_pages()
        self.assertEqual(len(diffs), 1)
        self.assertIn(removed_eid, {e["evidence_id"] for e in diffs[0]["removed_outgoing"]})
        sync.sync_all()

        remaining = {
            entry["evidence_id"]
            for entry in get_edge_evidence(self.graph.edges["Alice", "Beta"])
            if entry["relation"] == "WROTE"
        }
        self.assertEqual(len(remaining), 1)
        self.assertNotIn(removed_eid, remaining)
        self.assertNotIn(removed_eid, self._read("Alice"))
        self.assertNotIn(removed_eid, self._read("Beta"))
        self.assertEqual(self._sync().diff_all_pages(), [])

    def test_add_relation_on_one_page_rewrites_both_endpoints_and_converges(self):
        text = self._read("Alice").replace(
            "\n## 入向关系", "\n- **MENTIONS** → [[Corp]] (置信度: 0.88)\n\n## 入向关系", 1
        )
        self._write("Alice", text)
        sync = self._sync()
        sync.sync_all()
        self.assertTrue(self.graph.has_edge("Alice", "Corp"))
        self.assertEqual(self.graph.edges["Alice", "Corp"]["relation"], "MENTIONS")
        self.assertIn("**MENTIONS** ← [[Alice]]", self._read("Corp"))
        self.assertEqual(self._sync().diff_all_pages(), [])

    def test_confidence_edit_only_changes_target_evidence(self):
        target = next(
            entry for entry in get_edge_evidence(self.graph.edges["Alice", "Beta"])
            if entry["source_chunk"] == "c1"
        )
        eid = target["evidence_id"]
        text = self._read("Alice")
        old = f"(置信度: 0.70) <!-- eid:{eid} -->"
        new = f"(置信度: 0.91) <!-- eid:{eid} -->"
        self.assertIn(old, text)
        self._write("Alice", text.replace(old, new, 1))
        self._sync().sync_all()
        evidence = {
            entry["evidence_id"]: entry
            for entry in get_edge_evidence(self.graph.edges["Alice", "Beta"])
        }
        self.assertAlmostEqual(evidence[eid]["confidence"], 0.91)
        self.assertAlmostEqual(evidence[next(e["evidence_id"] for e in evidence.values()
                                              if e["source_chunk"] == "c0")]["confidence"], 0.8)
        self.assertEqual(self._sync().diff_all_pages(), [])

    def test_legacy_coarse_page_does_not_delete_hidden_evidence(self):
        content = """\
# Alice
**类型**: PERSON

## 出向关系 (Outgoing)
- **WROTE** → [[Beta]] (置信度: 0.80)
- **MANAGES** → [[Beta]] (置信度: 0.90)

## 入向关系 (Incoming)
- **REVIEWS** ← [[Dana]] (置信度: 0.60)
"""
        changes = self._sync().diff_entity("Alice", page_content=content)
        self.assertFalse(changes["removed_outgoing"])
        self.assertFalse(changes["updated_outgoing"])
        self.assertFalse(self._sync()._has_changes(changes))

    def test_wiki_checkpoint_skips_unchanged_and_regenerates_changed_entities(self):
        builder = WikiBuilder(
            self.graph, self.wiki, config_path="/nonexistent",
            chunks_dir=self.chunks, max_workers=1,
        )
        with patch.object(builder, "_llm_summary", wraps=builder._llm_summary) as summary:
            builder.compile(resume=True, force=False)
            self.assertEqual(summary.call_count, 0)

        add_evidence(self.graph, "Alice", "Corp", {
            "relation": "MENTIONS", "confidence": 0.5, "source_chunk": "c5",
            "triple_id": "t6", "origin": "extraction",
        })
        with patch.object(builder, "_llm_summary", wraps=builder._llm_summary) as summary:
            builder.compile(resume=True, force=False)
            regenerated = {call.args[0] for call in summary.call_args_list}
        self.assertEqual(regenerated, {"Alice", "Corp"})
        self.assertIn("**MENTIONS** ← [[Alice]]", self._read("Corp"))


if __name__ == "__main__":
    unittest.main()
