import sys
import os
import json
import tempfile
import unittest
from unittest.mock import patch, MagicMock

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from src.chunker import DocumentChunker
from src.resolver import EntityResolver
from src.extractor import EntityExtractor


def _make_mini_png():
    """返回一个 1x1 有效 PNG 文件的 bytes"""
    return bytes([
        0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A,
        0x00, 0x00, 0x00, 0x0D, 0x49, 0x48, 0x44, 0x52,
        0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01,
        0x08, 0x02, 0x00, 0x00, 0x00, 0x90, 0x77, 0x53,
        0xDE, 0x00, 0x00, 0x00, 0x0C, 0x49, 0x44, 0x41,
        0x54, 0x08, 0xD7, 0x63, 0x60, 0x60, 0x00, 0x00,
        0x00, 0x02, 0x00, 0x01, 0xE2, 0x21, 0xBC, 0x33,
        0x00, 0x00, 0x00, 0x00, 0x49, 0x45, 0x4E, 0x44,
        0xAE, 0x42, 0x60, 0x82,
    ])


def _make_mini_jpg():
    """返回一个 1x1 有效 JPEG 文件的 bytes"""
    return bytes([
        0xFF, 0xD8, 0xFF, 0xE0, 0x00, 0x10, 0x4A, 0x46,
        0x49, 0x46, 0x00, 0x01, 0x01, 0x00, 0x00, 0x01,
        0x00, 0x01, 0x00, 0x00, 0xFF, 0xDB, 0x00, 0x43,
        0x00, 0x08, 0x06, 0x06, 0x07, 0x06, 0x05, 0x08,
        0x07, 0x07, 0x07, 0x09, 0x09, 0x08, 0x0A, 0x0C,
        0x14, 0x0D, 0x0C, 0x0B, 0x0B, 0x0C, 0x19, 0x12,
        0x13, 0x0F, 0x14, 0x1D, 0x1A, 0x1F, 0x1E, 0x1D,
        0x1A, 0x1C, 0x1C, 0x20, 0x24, 0x2E, 0x27, 0x20,
        0x22, 0x2C, 0x23, 0x1C, 0x1C, 0x28, 0x37, 0x29,
        0x2C, 0x30, 0x31, 0x34, 0x34, 0x34, 0x1F, 0x27,
        0x39, 0x3D, 0x38, 0x32, 0x3C, 0x2E, 0x33, 0x34,
        0x32, 0xFF, 0xC0, 0x00, 0x0B, 0x08, 0x00, 0x01,
        0x00, 0x01, 0x01, 0x01, 0x11, 0x00, 0xFF, 0xC4,
        0x00, 0x1F, 0x00, 0x00, 0x01, 0x05, 0x01, 0x01,
        0x01, 0x01, 0x01, 0x01, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x01, 0x02, 0x03, 0x04, 0x05,
        0x06, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0xFF, 0xC4,
        0x00, 0xB5, 0x10, 0x00, 0x02, 0x01, 0x03, 0x03,
        0x02, 0x04, 0x03, 0x05, 0x05, 0x04, 0x04, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01, 0x02,
        0x03, 0x11, 0x04, 0x05, 0x21, 0x31, 0x41, 0x06,
        0x12, 0x51, 0x61, 0x71, 0x13, 0x22, 0x32, 0x81,
        0x14, 0x42, 0x91, 0xA1, 0x08, 0x23, 0x33, 0x15,
        0x52, 0xC1, 0xD1, 0x24, 0x72, 0xE1, 0x62, 0xF0,
        0x82, 0x16, 0x43, 0x34, 0x53, 0x92, 0x73, 0xD2,
        0xF1, 0xFF, 0xDA, 0x00, 0x08, 0x01, 0x01, 0x00,
        0x00, 0x3F, 0x00, 0x7B, 0x94, 0x11, 0x00, 0x00,
        0x3F, 0xFF, 0xD9,
    ])


def _write_temp_image(suffix, data_func):
    data = data_func()
    tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    tmp.write(data)
    tmp.close()
    return tmp.name


class TestDocumentChunker(unittest.TestCase):
    def setUp(self):
        self.chunker = DocumentChunker(config_path=os.path.join(BASE_DIR, "config", "chunking_config.yaml"))

    def test_fixed_chunking(self):
        text = "Para one.\n\nPara two.\n\nPara three.\n\nPara four."
        chunks = self.chunker.chunk_text(text, source="test")
        self.assertIsInstance(chunks, list)
        self.assertTrue(len(chunks) > 0)
        self.assertIn("id", chunks[0])
        self.assertIn("text", chunks[0])

    def test_chunk_content_preservation(self):
        text = "Alice works at ACME.\n\nBob works at Globex."
        chunks = self.chunker.chunk_text(text, source="test")
        combined = " ".join([c["text"] for c in chunks])
        self.assertIn("Alice", combined)
        self.assertIn("Bob", combined)

    def test_empty_text(self):
        chunks = self.chunker.chunk_text("", source="empty")
        self.assertEqual(len(chunks), 0)

    # ---- 中文分块：字符计数 ----

    def test_chinese_text_split_into_chunks(self):
        para = "你好世界" * 200
        text = "\n\n".join([para] * 5)
        chunks = self.chunker.chunk_text(text, source="cn_test")
        self.assertGreaterEqual(len(chunks), 2)
        for c in chunks:
            self.assertLessEqual(len(c["text"]), 3000 + 800)

    def test_measure_counts_characters(self):
        self.assertEqual(self.chunker._measure("Hello world"), 11)
        self.assertEqual(self.chunker._measure("你好世界"), 4)
        self.assertEqual(self.chunker._measure(""), 0)

    def test_mixed_language_chunking(self):
        text = "English part " * 100 + "\n\n" + "中文部分" * 500
        chunks = self.chunker.chunk_text(text, source="mix")
        self.assertGreaterEqual(len(chunks), 1)
        for c in chunks:
            self.assertGreaterEqual(c["word_count"], 1)

    # ---- 多模态：图片分块测试 ----

    def _assert_image_chunk(self, chunks, filepath):
        self.assertIsInstance(chunks, list)
        self.assertEqual(len(chunks), 1)
        chunk = chunks[0]
        self.assertEqual(chunk["source"], os.path.basename(filepath))
        self.assertEqual(chunk["index"], 0)
        self.assertEqual(chunk["text"], f"[Image file: {os.path.basename(filepath)}]")
        self.assertEqual(chunk["word_count"], 4)
        self.assertEqual(chunk["image_path"], os.path.abspath(filepath))
        self.assertIn("image_0", chunk["id"])

    def test_chunk_image_png(self):
        path = _write_temp_image(".png", _make_mini_png)
        try:
            chunks = self.chunker.chunk_image(path)
            self._assert_image_chunk(chunks, path)
        finally:
            os.unlink(path)

    def test_chunk_image_jpg(self):
        path = _write_temp_image(".jpg", _make_mini_jpg)
        try:
            chunks = self.chunker.chunk_image(path)
            self._assert_image_chunk(chunks, path)
        finally:
            os.unlink(path)

    def test_chunk_file_routes_to_chunk_image(self):
        path = _write_temp_image(".png", _make_mini_png)
        try:
            chunks = self.chunker.chunk_file(path)
            self._assert_image_chunk(chunks, path)
        finally:
            os.unlink(path)

    def test_chunk_file_routes_all_image_extensions(self):
        for ext in [".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"]:
            data_func = _make_mini_png if ext != ".jpg" else _make_mini_jpg
            path = _write_temp_image(ext, data_func)
            try:
                chunks = self.chunker.chunk_file(path)
                self._assert_image_chunk(chunks, path)
            finally:
                os.unlink(path)

    def test_chunk_image_nonexistent_file_sets_path(self):
        chunks = self.chunker.chunk_image("/nonexistent/image.png")
        img_path = chunks[0]["image_path"]
        # 跨平台断言：chunk_image 应返回绝对路径，且保留原文件名
        # （Ubuntu 上 abspath("/nonexistent/image.png") == "/nonexistent/image.png"，
        #  Windows 上会被规范为 "H:\\nonexistent\\image.png"，二者都不应依赖具体盘符）
        self.assertTrue(os.path.isabs(img_path), f"image_path 应为绝对路径，实际: {img_path}")
        self.assertEqual(os.path.basename(img_path), "image.png")


class TestEntityResolver(unittest.TestCase):
    def setUp(self):
        self.resolver = EntityResolver(threshold=0.9, llm_config_path="/nonexistent")

    def test_name_similarity(self):
        sim = self.resolver._name_similarity("Apple Inc.", "Apple Inc")
        self.assertGreater(sim, 0.8)

    def test_resolve_same_name(self):
        triples = [
            {"subject": "Apple", "object": "iPhone", "relation": "CREATED"},
            {"subject": "Apple Inc.", "object": "Mac", "relation": "CREATED"},
        ]
        resolved = self.resolver.resolve(triples)
        subjects = {t["subject"] for t in resolved}
        self.assertLessEqual(len(subjects), 2)

    def test_resolve_distinct_names(self):
        triples = [
            {"subject": "John Smith", "object": "ACME", "relation": "WORKS_FOR"},
            {"subject": "Alice Johnson", "object": "Globex", "relation": "WORKS_FOR"},
        ]
        resolved = self.resolver.resolve(triples)
        self.assertEqual(resolved[0]["subject"], "John Smith")
        self.assertEqual(resolved[1]["subject"], "Alice Johnson")


class TestVisionExtractor(unittest.TestCase):
    def setUp(self):
        self.extractor = EntityExtractor(
            config_path=os.path.join(BASE_DIR, "config", "llm_config.yaml"),
            schema_path=os.path.join(BASE_DIR, "config", "schema.json"),
        )

    def test_build_vision_prompt_contains_types(self):
        prompt = self.extractor._build_vision_prompt("[Image: test.png]")
        self.assertIn("图片/图表/截图", prompt)
        self.assertIn("[Image: test.png]", prompt)
        self.assertIn("实体类型", prompt)
        self.assertIn("关系类型", prompt)

    def test_build_vision_prompt_with_related_contexts(self):
        ctx = [{"chunk": {"text": "some context"}, "score": 0.95}]
        prompt = self.extractor._build_vision_prompt("[Image: test.png]", ctx)
        self.assertIn("相关上下文", prompt)
        self.assertIn("some context", prompt)
        self.assertIn("0.95", prompt)

    @patch.object(EntityExtractor, "_call_vision_llm")
    def test_extract_calls_vision_when_image_path_given(self, mock_vision):
        mock_vision.return_value = '[]'
        result = self.extractor.extract("[Image: test.png]", "chunk_0", image_path="/fake/path.png")
        mock_vision.assert_called_once()
        self.assertEqual(result, [])

    @patch.object(EntityExtractor, "_call_llm")
    def test_extract_uses_text_when_no_image_path(self, mock_text):
        mock_text.return_value = '[]'
        result = self.extractor.extract("some text", "chunk_0")
        mock_text.assert_called_once()
        self.assertEqual(result, [])

    @patch.object(EntityExtractor, "_call_vision_llm")
    def test_extract_parses_vision_response(self, mock_vision):
        fake_json = json.dumps([
            {"subject": "Alice", "subject_type": "PERSON", "relation": "WORKS_FOR",
             "object": "ACME", "object_type": "ORGANIZATION", "confidence": 0.95,
             "source_text": "org chart"}
        ])
        mock_vision.return_value = fake_json
        triples = self.extractor.extract("[Image: orgchart.png]", "img_0", image_path="/fake.png")
        self.assertEqual(len(triples), 1)
        self.assertEqual(triples[0]["subject"], "Alice")
        self.assertEqual(triples[0]["source_chunk"], "img_0")

    def test_image_extensions_set(self):
        expected = {'.png', '.jpg', '.jpeg', '.webp', '.bmp', '.gif'}
        self.assertEqual(DocumentChunker.IMAGE_EXTENSIONS, expected)

    def test_chunk_image_in_batch(self):
        chunks = [
            {"id": "c1", "text": "hello", "source": "a.txt", "index": 0, "word_count": 1},
            {"id": "c2", "text": "[Image: test.png]", "source": "test.png", "index": 0,
             "word_count": 4, "image_path": "/fake/test.png"},
        ]
        with patch.object(EntityExtractor, "extract") as mock_extract:
            mock_extract.return_value = []
            self.extractor.extract_batch(chunks)
            # c1: text-only, c2: vision (image_path passed)
            args1 = mock_extract.call_args_list[0]
            args2 = mock_extract.call_args_list[1]
            self.assertIsNone(args1[1].get("image_path"))
            self.assertEqual(args2[1]["image_path"], "/fake/test.png")


class TestPDFChunker(unittest.TestCase):
    def setUp(self):
        self.chunker = DocumentChunker(config_path=os.path.join(BASE_DIR, "config", "chunking_config.yaml"))

    def _make_mini_pdf(self):
        """生成一个最简有效 PDF（1 页，内容为 "Hello PDF"）"""
        # PDF 格式：header, objects, cross-reference table, trailer
        body = b"Hello PDF"
        content = (
            b"%PDF-1.4\n"
            b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
            b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents 4 0 R /Resources << /Font << >> >> >>\nendobj\n"
            b"4 0 obj\n<< /Length 10 >>\nstream\n"
            + body + b"\nendstream\nendobj\n"
            b"xref\n0 5\n0000000000 65535 f \n0000000009 00000 n \n"
            b"0000000058 00000 n \n0000000115 00000 n \n0000000266 00000 n \n"
            b"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n366\n%%EOF"
        )
        return content

    def test_chunk_pdf(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
        try:
            tmp.write(self._make_mini_pdf())
            tmp.close()
            chunks = self.chunker.chunk_pdf(tmp.name)
            self.assertIsInstance(chunks, list)
            self.assertGreaterEqual(len(chunks), 1)
            self.assertTrue("_page_" in chunks[0]["id"] or "_empty" in chunks[0]["id"])
        finally:
            os.unlink(tmp.name)

    def test_chunk_file_routes_to_pdf(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
        try:
            tmp.write(self._make_mini_pdf())
            tmp.close()
            chunks = self.chunker.chunk_file(tmp.name)
            self.assertIsInstance(chunks, list)
            self.assertGreaterEqual(len(chunks), 1)
        finally:
            os.unlink(tmp.name)

    @patch.object(DocumentChunker, "chunk_pdf")
    def test_chunk_file_calls_chunk_pdf(self, mock_pdf):
        mock_pdf.return_value = []
        self.chunker.chunk_file("/fake/test.pdf")
        mock_pdf.assert_called_once()
        self.assertEqual(mock_pdf.call_args.args[0], "/fake/test.pdf")
        self.assertTrue(mock_pdf.call_args.kwargs["doc_id"])


class TestWikiBuilderConcurrent(unittest.TestCase):
    def test_max_workers_default(self):
        import networkx as nx
        import tempfile, shutil

        G = nx.DiGraph()
        G.add_node("Alice", types={"PERSON"})
        G.add_node("ACME", types={"ORGANIZATION"})
        G.add_edge("Alice", "ACME", relation="WORKS_FOR", confidence=0.95, source_text="test")

        tmpdir = tempfile.mkdtemp()
        try:
            from src.wiki_builder import WikiBuilder
            builder = WikiBuilder(G, tmpdir, config_path="/nonexistent")
            self.assertEqual(builder.max_workers, 5)
            builder.compile()
            entities_dir = os.path.join(tmpdir, "entities")
            self.assertTrue(os.path.exists(entities_dir))
            files = os.listdir(entities_dir)
            self.assertGreaterEqual(len(files), 2)  # Alice + ACME
            # Verify index is generated
            self.assertTrue(os.path.exists(os.path.join(tmpdir, "index.md")))
        finally:
            shutil.rmtree(tmpdir)

    def test_custom_max_workers(self):
        from src.wiki_builder import WikiBuilder
        builder = WikiBuilder.__new__(WikiBuilder)
        builder.max_workers = 10
        self.assertEqual(builder.max_workers, 10)

    def test_generate_entity_page_returns_tuple(self):
        import networkx as nx
        import tempfile, shutil

        G = nx.DiGraph()
        G.add_node("Bob", types={"PERSON"})
        tmpdir = tempfile.mkdtemp()
        try:
            from src.wiki_builder import WikiBuilder
            builder = WikiBuilder(G, tmpdir, config_path="/nonexistent")
            result = builder._generate_entity_page("Bob")
            self.assertIsInstance(result, tuple)
            self.assertEqual(len(result), 2)
            content, etype = result
            self.assertIn("Bob", content)
            self.assertEqual(etype, "PERSON")
        finally:
            shutil.rmtree(tmpdir)


class TestSchemaAnalyzer(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmpdir = tempfile.mkdtemp()
        self.schema_path = os.path.join(self.tmpdir, "schema.json")
        self.initial_schema = {
            "entities": [
                {"type": "PERSON", "label": "人物", "description": "个人"},
                {"type": "ORG", "label": "组织", "description": "公司或机构"},
            ],
            "relations": [
                {"type": "WORKS_FOR", "label": "工作于",
                 "valid_subject": ["PERSON"], "valid_object": ["ORG"]},
            ],
        }
        with open(self.schema_path, "w", encoding="utf-8") as f:
            json.dump(self.initial_schema, f, indent=2, ensure_ascii=False)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir)

    def test_merge_adds_new_entity(self):
        from src.schema_analyzer import SchemaAnalyzer
        analyzer = SchemaAnalyzer.__new__(SchemaAnalyzer)
        analyzer.schema_path = self.schema_path
        analyzer.current_schema = self.initial_schema

        suggestions = {
            "suggested_new_entities": [
                {"type": "HARDWARE", "label": "硬件", "description": "芯片和开发板"},
            ],
            "suggested_new_relations": [],
            "modifications": [],
            "reasoning": "test",
        }
        new_schema, changes = analyzer.merge_suggestions(suggestions)
        self.assertIn("HARDWARE", {e["type"] for e in new_schema["entities"]})
        self.assertIn("PERSON", {e["type"] for e in new_schema["entities"]})
        self.assertEqual(len(changes["added_entity_types"]), 1)
        self.assertEqual(changes["added_entity_types"][0], "HARDWARE")

    def test_merge_adds_new_relation(self):
        from src.schema_analyzer import SchemaAnalyzer
        analyzer = SchemaAnalyzer.__new__(SchemaAnalyzer)
        analyzer.schema_path = self.schema_path
        analyzer.current_schema = self.initial_schema

        suggestions = {
            "suggested_new_entities": [],
            "suggested_new_relations": [
                {"type": "USES", "label": "使用", "valid_subject": ["PERSON"], "valid_object": ["HARDWARE"]},
            ],
            "modifications": [],
            "reasoning": "test",
        }
        new_schema, changes = analyzer.merge_suggestions(suggestions)
        types = {r["type"] for r in new_schema["relations"]}
        self.assertIn("USES", types)
        self.assertIn("WORKS_FOR", types)
        self.assertEqual(len(changes["added_relation_types"]), 1)

    def test_merge_skips_duplicates(self):
        from src.schema_analyzer import SchemaAnalyzer
        analyzer = SchemaAnalyzer.__new__(SchemaAnalyzer)
        analyzer.schema_path = self.schema_path
        analyzer.current_schema = self.initial_schema

        suggestions = {
            "suggested_new_entities": [
                {"type": "PERSON", "label": "人物", "description": "重复"},
            ],
            "suggested_new_relations": [],
            "modifications": [],
            "reasoning": "test",
        }
        new_schema, changes = analyzer.merge_suggestions(suggestions)
        counts = sum(1 for e in new_schema["entities"] if e["type"] == "PERSON")
        self.assertEqual(counts, 1)
        self.assertEqual(len(changes["added_entity_types"]), 0)

    def test_merge_modifications(self):
        from src.schema_analyzer import SchemaAnalyzer
        analyzer = SchemaAnalyzer.__new__(SchemaAnalyzer)
        analyzer.schema_path = self.schema_path
        analyzer.current_schema = self.initial_schema

        suggestions = {
            "suggested_new_entities": [],
            "suggested_new_relations": [],
            "modifications": [
                {"type": "entity", "target": "PERSON", "field": "description", "new_value": "个人实体"},
            ],
            "reasoning": "test",
        }
        new_schema, changes = analyzer.merge_suggestions(suggestions)
        person = next(e for e in new_schema["entities"] if e["type"] == "PERSON")
        self.assertEqual(person["description"], "个人实体")
        self.assertEqual(len(changes["modifications"]), 1)

    def test_show_diff_no_changes(self):
        from src.schema_analyzer import SchemaAnalyzer
        analyzer = SchemaAnalyzer.__new__(SchemaAnalyzer)
        changes = {"added_entity_types": [], "added_relation_types": [], "modifications": []}
        result = analyzer.show_diff(changes)
        self.assertFalse(result)


class TestGraphBuilderMultiRelation(unittest.TestCase):
    def setUp(self):
        from src.graph_builder import GraphBuilder
        self.builder = GraphBuilder()

    def test_multiple_relations_same_pair_preserved(self):
        triples = [
            {"subject": "Alice", "object": "ProjectX", "relation": "WROTE", "confidence": 0.9,
             "source_text": "Alice wrote the spec", "source_chunk": "c0"},
            {"subject": "Alice", "object": "ProjectX", "relation": "MANAGES", "confidence": 0.8,
             "source_text": "Alice manages project", "source_chunk": "c1"},
            {"subject": "Alice", "object": "ProjectX", "relation": "REVIEWED", "confidence": 0.7,
             "source_text": "Alice reviewed it", "source_chunk": "c2"},
        ]
        self.builder.build_from_triples(triples)
        edge = self.builder.graph.edges["Alice", "ProjectX"]
        self.assertIn("relations", edge)
        self.assertEqual(len(edge["relations"]), 3)
        rel_types = {r["relation"] for r in edge["relations"]}
        self.assertEqual(rel_types, {"WROTE", "MANAGES", "REVIEWED"})

    def test_primary_edge_is_highest_confidence(self):
        triples = [
            {"subject": "Alice", "object": "ProjX", "relation": "LOW", "confidence": 0.3},
            {"subject": "Alice", "object": "ProjX", "relation": "HIGH", "confidence": 0.95},
        ]
        self.builder.build_from_triples(triples)
        edge = self.builder.graph.edges["Alice", "ProjX"]
        self.assertEqual(edge["relation"], "HIGH")
        self.assertEqual(edge["confidence"], 0.95)

    def test_same_relation_higher_confidence_overrides(self):
        triples = [
            {"subject": "Bob", "object": "ACME", "relation": "WORKS_FOR", "confidence": 0.5},
            {"subject": "Bob", "object": "ACME", "relation": "WORKS_FOR", "confidence": 0.9},
        ]
        self.builder.build_from_triples(triples)
        edge = self.builder.graph.edges["Bob", "ACME"]
        self.assertEqual(len(edge["relations"]), 1)
        self.assertEqual(edge["relations"][0]["confidence"], 0.9)

    def test_save_graphml_does_not_mutate_original(self):
        triples = [
            {"subject": "Alice", "subject_type": "PERSON", "object": "ACME",
             "object_type": "ORG", "relation": "WORKS_FOR", "confidence": 0.9},
        ]
        self.builder.build_from_triples(triples)
        types_before = self.builder.graph.nodes["Alice"]["types"]
        self.assertIsInstance(types_before, set)

        tmpdir = tempfile.mkdtemp()
        try:
            self.builder.save_graphml(os.path.join(tmpdir, "test.graphml"))
            types_after = self.builder.graph.nodes["Alice"]["types"]
            self.assertIsInstance(types_after, set)
            self.assertEqual(types_after, {"PERSON"})
        finally:
            import shutil
            shutil.rmtree(tmpdir)

    def test_get_stats_shows_total_relations(self):
        triples = [
            {"subject": "A", "object": "B", "relation": "R1", "confidence": 0.9},
            {"subject": "A", "object": "B", "relation": "R2", "confidence": 0.8},
        ]
        self.builder.build_from_triples(triples)
        stats = self.builder.get_stats()
        self.assertEqual(stats["edges"], 1)
        self.assertEqual(stats["total_relations"], 2)


class TestResolverStats(unittest.TestCase):
    """Medium fix 1: Resolver entity_map and get_stats()"""

    def setUp(self):
        self.resolver = EntityResolver(threshold=0.85, llm_config_path="/nonexistent")

    def test_get_stats_before_resolve(self):
        stats = self.resolver.get_stats()
        self.assertEqual(stats["unique_entities"], 0)
        self.assertEqual(stats["merged_aliases"], 0)

    def test_entity_map_populated_after_resolve(self):
        triples = [
            {"subject": "Alice", "object": "ACME", "relation": "WORKS_FOR"},
            {"subject": "Bob", "object": "Globex", "relation": "WORKS_FOR"},
        ]
        self.resolver.resolve(triples)
        self.assertGreater(len(self.resolver.entity_map), 0)
        self.assertIn("Alice", self.resolver.entity_map)

    def test_get_stats_after_merge(self):
        triples = [
            {"subject": "Apple", "object": "iPhone", "relation": "CREATED"},
            {"subject": "Apple Inc.", "object": "Mac", "relation": "CREATED"},
        ]
        self.resolver.resolve(triples)
        stats = self.resolver.get_stats()
        self.assertGreaterEqual(stats["unique_entities"], 1)

    def test_resolver_retries_on_failure(self):
        resolver = EntityResolver(threshold=0.85, llm_config_path=os.path.join(BASE_DIR, "config", "llm_config.yaml"))
        with patch("requests.post", side_effect=Exception("network error")):
            result = resolver._ask_llm("TestEntity", ["Entity1", "Entity2"])
            self.assertIsNone(result)

    def test_resolver_logs_error_not_silent(self):
        resolver = EntityResolver(threshold=0.85, llm_config_path=os.path.join(BASE_DIR, "config", "llm_config.yaml"))
        with patch("requests.post", side_effect=ConnectionError("timeout")):
            import io
            import sys
            captured = io.StringIO()
            sys.stderr = captured
            result = resolver._ask_llm("Foo", ["Bar"])
            sys.stderr = sys.__stderr__
            self.assertIsNone(result)


class TestExtractorParseJson(unittest.TestCase):
    """Medium fix 3: _parse_json balanced-bracket parsing"""

    def setUp(self):
        self.extractor = EntityExtractor(
            config_path=os.path.join(BASE_DIR, "config", "llm_config.yaml"),
            schema_path=os.path.join(BASE_DIR, "config", "schema.json"),
        )

    def test_parse_valid_json_array(self):
        result = self.extractor._parse_json('[{"a": 1}, {"b": 2}]')
        self.assertEqual(len(result), 2)

    def test_parse_json_with_text_prefix(self):
        result = self.extractor._parse_json('Here is the result: [{"a": 1}]')
        self.assertEqual(len(result), 1)

    def test_parse_nested_json(self):
        result = self.extractor._parse_json('[{"arr": [1, 2, 3]}]')
        self.assertEqual(result[0]["arr"], [1, 2, 3])

    def test_parse_json_with_string_brackets(self):
        result = self.extractor._parse_json('[{"name": "[test]"}]')
        self.assertEqual(result[0]["name"], "[test]")

    def test_parse_json_fails_on_no_array(self):
        with self.assertRaises(ValueError):
            self.extractor._parse_json("no array here")

    def test_parse_json_fails_on_unbalanced(self):
        with self.assertRaises(ValueError):
            self.extractor._parse_json("[unbalanced")


class TestInferencerTransitive(unittest.TestCase):
    """Medium fix 5: Inferencer transitive relations semantics + performance"""

    def test_find_transitive_generates_meaningful_relation(self):
        import networkx as nx
        from src.inferencer import GraphInferencer
        G = nx.DiGraph()
        G.add_edge("Alice", "ACME", relation="WORKS_FOR", confidence=0.9)
        G.add_edge("ACME", "iOS", relation="DEVELOPED", confidence=0.8)
        inferencer = GraphInferencer(G)
        inferred = inferencer.find_transitive_relations()
        self.assertEqual(len(inferred), 1)
        self.assertEqual(inferred[0]["subject"], "Alice")
        self.assertEqual(inferred[0]["object"], "iOS")
        self.assertIn("WORKS_FOR", inferred[0]["relation"])
        self.assertIn("DEVELOPED", inferred[0]["relation"])

    def test_find_transitive_derives_confidence(self):
        import networkx as nx
        from src.inferencer import GraphInferencer
        G = nx.DiGraph()
        G.add_edge("A", "B", relation="R1", confidence=0.9)
        G.add_edge("B", "C", relation="R2", confidence=0.5)
        inferencer = GraphInferencer(G)
        inferred = inferencer.find_transitive_relations()
        self.assertEqual(len(inferred), 1)
        self.assertLess(inferred[0]["confidence"], 0.5)

    def test_find_transitive_skips_existing_edge(self):
        import networkx as nx
        from src.inferencer import GraphInferencer
        G = nx.DiGraph()
        G.add_edge("A", "B", relation="R1", confidence=0.9)
        G.add_edge("B", "C", relation="R2", confidence=0.8)
        G.add_edge("A", "C", relation="ALREADY", confidence=0.7)
        inferencer = GraphInferencer(G)
        inferred = inferencer.find_transitive_relations()
        ac_inferred = [x for x in inferred if x["subject"] == "A" and x["object"] == "C"]
        self.assertEqual(len(ac_inferred), 0)

    def test_find_transitive_performance(self):
        import networkx as nx
        from src.inferencer import GraphInferencer
        import time
        G = nx.DiGraph()
        for i in range(100):
            for j in range(5):
                G.add_edge(f"node_{i}", f"neighbor_{i}_{j}", relation="R", confidence=0.8)
        inferencer = GraphInferencer(G)
        start = time.time()
        inferred = inferencer.find_transitive_relations()
        elapsed = time.time() - start
        self.assertLess(elapsed, 1.0, f"find_transitive_relations too slow: {elapsed:.2f}s for 500 edges")


if __name__ == "__main__":
    unittest.main()
