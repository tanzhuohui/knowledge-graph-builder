"""Schema 本地文件与版本化模板的回退行为。"""

import json
import os
import tempfile
import unittest

from src.schema_analyzer import SchemaAnalyzer
from src.schema_paths import resolve_schema_path


class TestSchemaPathResolution(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.local = os.path.join(self.tmpdir, "schema.json")
        self.example = os.path.join(self.tmpdir, "schema.example.json")
        with open(self.example, "w", encoding="utf-8") as f:
            json.dump({"entities": [], "relations": []}, f)

    def tearDown(self):
        for path in (self.local, self.example):
            if os.path.exists(path):
                os.remove(path)
        os.rmdir(self.tmpdir)

    def test_prefers_local_schema_when_present(self):
        with open(self.local, "w", encoding="utf-8") as f:
            json.dump({"entities": [{"type": "LOCAL"}], "relations": []}, f)
        self.assertEqual(resolve_schema_path(self.local), self.local)

    def test_falls_back_to_example_when_local_missing(self):
        self.assertEqual(resolve_schema_path(self.local), self.example)

    def test_returns_missing_path_when_example_also_missing(self):
        os.remove(self.example)
        self.assertEqual(resolve_schema_path(self.local), self.local)

    def test_analyzer_reads_template_without_creating_local_file(self):
        analyzer = SchemaAnalyzer.__new__(SchemaAnalyzer)
        analyzer.schema_path = self.local
        self.assertEqual(analyzer._load_schema(), {"entities": [], "relations": []})
        self.assertFalse(os.path.exists(self.local))


if __name__ == "__main__":
    unittest.main()
