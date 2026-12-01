import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from .ofdbuilder import OFDBuilder, Text, zip_parts
from .test_cli import run


class TextBundleTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.data = OFDBuilder().build([[Text("普通说明", 20, 30)], [Text("第二页", 20, 30)]])
        self.plain = self.folder / "文档.ofd"
        self.plain.write_bytes(self.data)
        self.output = self.folder / "文字汇总.zip"

    def test_archive_exports_numbered_markdown_and_keeps_per_file_errors(self):
        source = self.folder / "文档.zip"
        original = zip_parts({"同名/文档.ofd": self.data, "读取失败.ofd": b"damaged"})
        source.write_bytes(original)
        code, out, err = run("export-text", str(self.plain), str(source), "--markdown", "-o", str(self.output))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("已保存 2 份文档", err)
        with zipfile.ZipFile(self.output) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual((manifest["written"], manifest["errors"]), (2, 1))
            paths = [entry["output"] for entry in manifest["entries"] if entry["output"]]
            self.assertEqual(paths, ["documents/00001.md", "documents/00002.md"])
            self.assertIn("## 第 2 页\n\n第二页", archive.read(paths[1]).decode("utf-8"))
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(self.plain.read_bytes(), self.data)

    def test_strict_failure_keeps_previous_output(self):
        self.output.write_bytes(b"old output")
        no_file = self.folder / "missing.ofd"
        code, _, err = run("export-text", str(self.plain), str(no_file), "--strict", "-o", str(self.output))
        self.assertEqual(code, 2)
        self.assertIn("未保存结果", err)
        self.assertEqual(self.output.read_bytes(), b"old output")
        self.assertEqual(list(self.folder.glob(".ofdkit-*.tmp")), [])

    def test_document_limit_is_reported_and_input_zip_is_protected(self):
        source = self.folder / "文档.zip"
        original = zip_parts({"a.ofd": self.data, "b.ofd": self.data})
        source.write_bytes(original)
        code, _, err = run("export-text", str(source), "--max-documents", "1", "-o", str(self.output))
        self.assertEqual(code, 1)
        self.assertIn("达到文档数量上限", err)
        with zipfile.ZipFile(self.output) as archive:
            self.assertTrue(json.loads(archive.read("manifest.json"))["truncated"])
        self.assertEqual(run("export-text", str(source), "-o", str(source))[0], 2)
        self.assertEqual(source.read_bytes(), original)
