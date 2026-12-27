"""增量身份与断点一致性的端到端回归测试（真实分块器 + 确定性假抽取器）。"""

import json
import os
import shutil
import tempfile
import unittest

from src.chunker import DocumentChunker
from src.extractor import CheckpointManager
from src.extraction_pipeline import run_incremental_extraction
from src.identity import (
    build_chunk_manifest,
    extraction_config_fingerprint,
    make_chunk_id,
    make_doc_id,
    make_triple_id,
)
from src.incremental_tracker import IncrementalTracker, file_hash


class DeterministicExtractor:
    """不调用 LLM；按文本产生稳定三元组，可指定从第 N 次调用起持续失败。"""

    def __init__(self, fail_on_call=None):
        self.calls = []
        self.fail_on_call = fail_on_call

    def extract(self, text, chunk_id="unknown", related_contexts=None,
                image_path=None, low_conf_out=None, doc_id=None):
        self.calls.append(chunk_id)
        if self.fail_on_call is not None and len(self.calls) >= self.fail_on_call:
            raise RuntimeError("simulated chunk failure")
        triple = {
            "subject": f"SUBJ-{doc_id}",
            "relation": "MENTIONS",
            "object": " ".join(text.split())[:80],
            "confidence": 0.95,
            "source_chunk": chunk_id,
            "doc_id": doc_id,
        }
        triple["triple_id"] = make_triple_id(doc_id or chunk_id, chunk_id, triple, 0)
        return [triple]


class Harness:
    def __init__(self, testcase):
        self.root = tempfile.mkdtemp(prefix="kgb-e2e-")
        testcase.addCleanup(shutil.rmtree, self.root, True)
        self.raw = os.path.join(self.root, "raw")
        self.chunks = os.path.join(self.root, "chunks")
        self.triples = os.path.join(self.root, "triples")
        os.makedirs(self.raw)
        os.makedirs(self.chunks)
        os.makedirs(self.triples)
        self.config_path = os.path.join(self.root, "chunking.yaml")
        with open(self.config_path, "w", encoding="utf-8") as f:
            f.write(
                "chunking:\n"
                "  strategy: fixed\n"
                "  chunk_size: 60\n"
                "  overlap: 10\n"
                '  separator: "\\n\\n"\n'
            )
        self.chunker = DocumentChunker(self.config_path)
        self.state_path = os.path.join(self.triples, "incremental_state.json")
        self.tracker = IncrementalTracker(self.state_path, root=self.raw)

    def write(self, relative, text):
        path = os.path.join(self.raw, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def files(self):
        found = []
        for dirpath, _, filenames in os.walk(self.raw):
            found.extend(
                os.path.join(dirpath, name) for name in filenames if name.endswith(".md")
            )
        return sorted(found)

    def run(self, extractor, config_fingerprint="cfg-v1", force_full=None,
            save_tracker=True, clear_checkpoint=True):
        files = self.files()
        new, modified, deleted, _ = self.tracker.scan(files)
        if force_full is None:
            stored = self.tracker.get_config_fingerprint()
            force_full = (
                self.tracker.is_first_run()
                or (stored is not None and stored != config_fingerprint)
            )
        removed = {record["doc_id"] for record in deleted}
        if force_full:
            files_to_process = files
            removed = set()
        else:
            files_to_process = new + modified
            removed.update(self.tracker.doc_id_for(path) for path in modified)

        result = run_incremental_extraction(
            tracker=self.tracker,
            chunker=self.chunker,
            extractor=extractor,
            files_to_process=files_to_process,
            chunks_dir=self.chunks,
            triples_dir=self.triples,
            config_fingerprint=config_fingerprint,
            full_rebuild=force_full,
            removed_doc_ids=removed,
            low_conf=[],
        )
        triples_path = os.path.join(self.triples, "all_triples.json")
        with open(triples_path, "w", encoding="utf-8") as f:
            json.dump(result["triples"], f, ensure_ascii=False, indent=2)
        if save_tracker:
            self.tracker.set_config_fingerprint(config_fingerprint)
            self.tracker.set_prompt_version("test")
            self.tracker.save()
        if clear_checkpoint and result["checkpoint"] is not None and not result["failed_chunk_ids"]:
            result["checkpoint"].clear()
        return result


class TestIdentityPrimitives(unittest.TestCase):
    def test_same_basename_in_different_dirs_has_distinct_doc_and_chunk_ids(self):
        root = os.path.abspath("raw-root")
        a = os.path.join(root, "a", "report.md")
        b = os.path.join(root, "b", "report.md")
        self.assertNotEqual(make_doc_id(a, root), make_doc_id(b, root))
        self.assertNotEqual(
            make_chunk_id(make_doc_id(a, root), "chunk", 0),
            make_chunk_id(make_doc_id(b, root), "chunk", 0),
        )

    def test_doc_id_independent_of_cwd_or_absolute_root(self):
        root1 = os.path.abspath("one")
        root2 = os.path.abspath("two")
        self.assertEqual(
            make_doc_id(os.path.join(root1, "sub", "x.md"), root1),
            make_doc_id(os.path.join(root2, "sub", "x.md"), root2),
        )

    def test_triple_id_stable_for_same_semantics_and_unique_for_duplicates(self):
        triple = {"subject": "Alice", "relation": "KNOWS", "object": "Bob", "confidence": 0.8}
        changed_conf = dict(triple, confidence=0.2)
        self.assertEqual(
            make_triple_id("doc1", "chunk1", triple, 0),
            make_triple_id("doc1", "chunk1", changed_conf, 0),
        )
        self.assertNotEqual(
            make_triple_id("doc1", "chunk1", triple, 0),
            make_triple_id("doc1", "chunk1", triple, 1),
        )

    def test_config_fingerprint_tracks_output_affecting_settings_only(self):
        base = extraction_config_fingerprint(
            "1",
            {"chunk_size": 3000, "overlap": 500},
            {"llm": {"provider": "openai", "model": "m1", "api_key": "secret-a",
                     "base_url": "http://a", "timeout": 1}, "extraction": {"confidence_threshold": 0.7}},
            {"entities": [{"type": "A"}]},
        )
        transport_only = extraction_config_fingerprint(
            "1",
            {"chunk_size": 3000, "overlap": 500},
            {"llm": {"provider": "openai", "model": "m1", "api_key": "secret-b",
                     "base_url": "http://b", "timeout": 999}, "extraction": {"confidence_threshold": 0.7}},
            {"entities": [{"type": "A"}]},
        )
        self.assertEqual(base, transport_only)
        changed_model = extraction_config_fingerprint(
            "1",
            {"chunk_size": 3000, "overlap": 500},
            {"llm": {"provider": "openai", "model": "m2"}, "extraction": {"confidence_threshold": 0.7}},
            {"entities": [{"type": "A"}]},
        )
        changed_chunking = extraction_config_fingerprint(
            "1",
            {"chunk_size": 2000, "overlap": 500},
            {"llm": {"provider": "openai", "model": "m1"}, "extraction": {"confidence_threshold": 0.7}},
            {"entities": [{"type": "A"}]},
        )
        changed_schema = extraction_config_fingerprint(
            "1",
            {"chunk_size": 3000, "overlap": 500},
            {"llm": {"provider": "openai", "model": "m1"}, "extraction": {"confidence_threshold": 0.7}},
            {"entities": [{"type": "B"}]},
        )
        self.assertEqual(len({base, changed_model, changed_chunking, changed_schema}), 4)


class TestIncrementalLifecycleE2E(unittest.TestCase):
    def test_same_basename_files_and_three_round_add_modify_delete(self):
        h = Harness(self)
        a = h.write("dir_a/report.md", "alpha unique")
        b = h.write("dir_b/report.md", "beta unique")
        first = h.run(DeterministicExtractor())
        self.assertEqual(len(first["triples"]), 2)
        self.assertEqual(len(h.tracker.state["files"]), 2)
        doc_a, doc_b = h.tracker.doc_id_for(a), h.tracker.doc_id_for(b)
        self.assertNotEqual(doc_a, doc_b)
        self.assertEqual(
            {t["object"] for t in first["triples"]}, {"alpha unique", "beta unique"}
        )

        h.write("dir_a/report.md", "alpha changed")
        second = h.run(DeterministicExtractor())
        self.assertEqual(
            {t["object"] for t in second["triples"]}, {"alpha changed", "beta unique"}
        )
        self.assertEqual(set(h.tracker.state["files"]), {doc_a, doc_b})

        os.remove(b)
        third = h.run(DeterministicExtractor())
        self.assertEqual({t["object"] for t in third["triples"]}, {"alpha changed"})
        self.assertEqual(set(h.tracker.state["files"]), {doc_a})
        self.assertEqual(set(h.tracker.get_triple_ids(doc_a)), {third["triples"][0]["triple_id"]})

    def test_two_rounds_same_batch_edit_and_delete_do_not_shift_ownership(self):
        h = Harness(self)
        h.write("a.md", "A old")
        h.write("b.md", "B old")
        h.write("c.md", "C old")
        h.run(DeterministicExtractor())
        h.write("a.md", "A new")
        h.write("b.md", "B new")
        second = h.run(DeterministicExtractor())
        self.assertEqual({t["object"] for t in second["triples"]}, {"A new", "B new", "C old"})
        os.remove(os.path.join(h.raw, "b.md"))
        third = h.run(DeterministicExtractor())
        self.assertEqual({t["object"] for t in third["triples"]}, {"A new", "C old"})
        doc_ids = set(h.tracker.state["files"])
        self.assertEqual(len(doc_ids), 2)
        for doc_id in doc_ids:
            rec = h.tracker.state["files"][doc_id]
            owned = {tid for tid in rec["triple_ids"]}
            actual = {t["triple_id"] for t in third["triples"] if t.get("doc_id") == doc_id}
            self.assertEqual(owned, actual)


class TestCheckpointConsistencyE2E(unittest.TestCase):
    def test_partial_chunk_failure_keeps_checkpoint_and_retry_is_idempotent(self):
        h = Harness(self)
        h.write("multi.md", "first paragraph " * 5 + "\n\n" + "second paragraph " * 5)
        chunks = h.chunker.chunk_file(os.path.join(h.raw, "multi.md"))
        self.assertGreaterEqual(len(chunks), 2)

        failing = DeterministicExtractor(fail_on_call=2)
        first = h.run(failing)
        self.assertEqual(len(first["failed_chunk_ids"]), 1)
        self.assertEqual(len(first["registered_doc_ids"]), 0)
        checkpoint = CheckpointManager(os.path.join(h.triples, "extraction_checkpoint.json"))
        self.assertTrue(checkpoint.exists())
        self.assertEqual(checkpoint.get_done_count(), 1)

        retry = DeterministicExtractor()
        second = h.run(retry)
        self.assertFalse(second["failed_chunk_ids"])
        self.assertEqual(len(retry.calls), len(chunks) - 1)
        self.assertEqual(len(second["triples"]), len(chunks))
        self.assertEqual(len({t["triple_id"] for t in second["triples"]}), len(chunks))

    def test_content_change_invalidates_existing_checkpoint(self):
        h = Harness(self)
        path = h.write("doc.md", "old content")
        first_extractor = DeterministicExtractor()
        first = h.run(first_extractor, save_tracker=False, clear_checkpoint=False)
        self.assertFalse(os.path.exists(h.state_path))
        self.assertEqual({t["object"] for t in first["triples"]}, {"old content"})
        self.assertTrue(os.path.exists(os.path.join(h.triples, "extraction_checkpoint.json")))
        h.tracker = IncrementalTracker(h.state_path, root=h.raw)

        h.write("doc.md", "new content")
        second_extractor = DeterministicExtractor()
        second = h.run(second_extractor)
        self.assertEqual({t["object"] for t in second["triples"]}, {"new content"})
        self.assertEqual(len(second_extractor.calls), 1)
        self.assertNotEqual(first["triples"][0]["triple_id"], second["triples"][0]["triple_id"])

    def test_config_fingerprint_change_invalidates_existing_checkpoint(self):
        h = Harness(self)
        h.write("doc.md", "same content")
        first_extractor = DeterministicExtractor()
        first = h.run(first_extractor, config_fingerprint="cfg-v1",
                      save_tracker=False, clear_checkpoint=False)
        self.assertEqual(len(first["triples"]), 1)
        h.tracker = IncrementalTracker(h.state_path, root=h.raw)
        second_extractor = DeterministicExtractor()
        second = h.run(second_extractor, config_fingerprint="cfg-v2")
        self.assertEqual(len(second["triples"]), 1)
        self.assertEqual(len(second_extractor.calls), 1)
        self.assertEqual(first_extractor.calls, second_extractor.calls)

    def test_legacy_state_and_triples_migrate_to_stable_ids(self):
        h = Harness(self)
        path = h.write("legacy.md", "legacy content")
        legacy_chunk = "legacy.md_chunk_0"
        legacy_triple = {
            "subject": "Legacy", "relation": "MENTIONS", "object": "legacy content",
            "confidence": 0.9, "source_chunk": legacy_chunk,
        }
        with open(os.path.join(h.triples, "all_triples.json"), "w", encoding="utf-8") as f:
            json.dump([legacy_triple], f, ensure_ascii=False)
        legacy_state = {
            "files": {
                os.path.abspath(path): {
                    "path": path, "hash": file_hash(path),
                    "chunk_ids": [legacy_chunk], "triple_indices": [0],
                }
            },
            "config_fingerprint": "legacy-fp",
        }
        with open(h.state_path, "w", encoding="utf-8") as f:
            json.dump(legacy_state, f)
        h.tracker = IncrementalTracker(h.state_path, root=h.raw)
        self.assertTrue(h.tracker.was_migrated)
        doc_id = h.tracker.doc_id_for(path)
        self.assertIn(doc_id, h.tracker.state["files"])
        migrated = h.run(DeterministicExtractor(), force_full=False)
        self.assertEqual(len(migrated["triples"]), 1)
        self.assertEqual(migrated["triples"][0]["doc_id"], doc_id)
        self.assertTrue(migrated["triples"][0]["triple_id"])
        self.assertNotIn("legacy_triple_indices", h.tracker.state["files"][doc_id])
        self.assertEqual(
            h.tracker.state["files"][doc_id]["triple_ids"],
            [migrated["triples"][0]["triple_id"]],
        )

        h.write("legacy.md", "legacy changed")
        changed = h.run(DeterministicExtractor(), force_full=False)
        self.assertEqual({t["object"] for t in changed["triples"]}, {"legacy changed"})
        self.assertEqual(len(changed["triples"]), 1)
        self.assertTrue(all(t.get("triple_id") and t.get("doc_id") for t in changed["triples"]))
        self.assertNotIn("legacy_triple_indices", h.tracker.state["files"][doc_id])
        self.assertEqual(
            set(h.tracker.state["files"][doc_id]["triple_ids"]),
            {changed["triples"][0]["triple_id"]},
        )


if __name__ == "__main__":
    unittest.main()
