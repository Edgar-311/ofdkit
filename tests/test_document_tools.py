import json
import tempfile
import unittest
from pathlib import Path

from ofdkit._guard import PathGuard
from ofdkit.document import OFDDocument
from ofdkit.document_tools import PageSelectionError, extract_pages, iter_line_hits, search_documents

from .ofdbuilder import OFDBuilder, Text, zip_parts
from .test_cli import run


class DocumentToolsTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.parts = OFDBuilder().parts([
            [Text("欢迎阅读", 20, 30)],
            [Text("甲 A+B 乙 a+b", 20, 30)],
            [Text("结束", 20, 30)],
        ])
        self.document = self.root / "文档.ofd"
        self.document.write_bytes(zip_parts(self.parts))

    def test_literal_match_preserves_original_character_positions(self):
        text = "上一行\n甲😀 A+B 乙 a+b"
        self.assertEqual(list(iter_line_hits(text, "a+b")), [(2, 3, 6, "甲😀 A+B 乙 a+b"), (2, 9, 12, "甲😀 A+B 乙 a+b")])
        self.assertEqual(list(iter_line_hits(text, "a+b", case_sensitive=True)), [(2, 9, 12, "甲😀 A+B 乙 a+b")])
        self.assertEqual(list(iter_line_hits(text, "")), [])

    def test_find_text_in_both_loose_files_and_zip_members(self):
        child = self.root / "下级"
        child.mkdir()
        archive = child / "文档包.zip"
        archive.write_bytes(zip_parts({"文档/同名.ofd": self.document.read_bytes(), "说明.txt": b"text"}))

        self.assertEqual(len(search_documents("欢迎", self.root)["matches"]), 1)
        report = search_documents("a+b", self.root, recursive=True)
        self.assertEqual((report["documents_checked"], report["pages_checked"]), (2, 6))
        self.assertEqual(report["errors"], [])
        self.assertEqual({row["file"] for row in report["matches"]}, {str(self.document), str(archive / "文档" / "同名.ofd")})
        self.assertEqual({(row["page"], row["line"], row["column"]) for row in report["matches"]}, {(2, 1, 3), (2, 1, 9)})

    def test_limits_prevent_searching_more_documents_and_pages(self):
        copies = self.root / "copies.zip"
        copies.write_bytes(zip_parts({f"{number}.ofd": self.document.read_bytes() for number in range(3)}))
        report = search_documents("a+b", copies, max_documents=1, max_hits=1)
        self.assertEqual(len(report["matches"]), 1)
        self.assertEqual(report["documents_checked"], 1)
        self.assertEqual(report["pages_checked"], 2)
        self.assertCountEqual(report["limits_reached"], ["matches", "documents"])
        report = search_documents("结束", copies, max_pages=1)
        self.assertEqual(report["matches"], [])
        self.assertEqual(report["limits_reached"], ["pages"])

    def test_search_cli_empty_archives_do_not_use_the_document_limit(self):
        empty = self.root / "empty.zip"
        notes = self.root / "notes.zip"
        empty.write_bytes(zip_parts({}))
        notes.write_bytes(zip_parts({"notes.txt": b"ordinary text"}))
        copies = self.root / "copies.zip"
        copies.write_bytes(zip_parts({"b.ofd": self.document.read_bytes(), "a.ofd": self.document.read_bytes()}))
        code, out, err = run("search", "欢迎", str(notes), str(empty), str(copies), str(self.document),
                             "--max-documents", "1", "--format", "json")
        self.assertEqual((code, err), (0, ""))
        report = json.loads(out)
        self.assertEqual((report["documents_checked"], report["pages_checked"]), (1, 3))
        self.assertEqual([hit["file"] for hit in report["matches"]], [str(copies / "a.ofd")])
        self.assertEqual(report["limits_reached"], ["documents"])
        self.assertEqual(report["errors"], [
            {"file": str(path), "page": None, "error": "no .ofd files in this ZIP archive"} for path in (notes, empty)
        ])

    def test_unreadable_document_or_zip_still_consumes_one_search_slot(self):
        for name, payload in (("bad.ofd", b"not a document"), ("bad.zip", b"not a ZIP"),
                              ("bad-member.zip", zip_parts({"bad.ofd": b"not a document"}))):
            with self.subTest(name=name):
                bad = self.root / name
                bad.write_bytes(payload)
                report = search_documents("欢迎", [bad, self.document], max_documents=1)
                self.assertEqual((report["documents_checked"], report["pages_checked"]), (1, 0))
                self.assertEqual(report["matches"], [])
                self.assertEqual(report["limits_reached"], ["documents"])
                self.assertEqual(len(report["errors"]), 1)

    def test_broken_page_and_missing_file_are_reported_without_losing_matches(self):
        self.parts["Doc_0/Pages/Page_0/Content.xml"] = b"<broken"
        self.document.write_bytes(zip_parts(self.parts))
        invalid = self.root / "坏掉了.ofd"
        invalid.write_bytes(b"not a ZIP file")
        report = search_documents("a+b", [self.document, invalid, self.root / "缺失.ofd"])
        self.assertEqual(len(report["matches"]), 2)
        self.assertEqual([(Path(row["file"]).name, row["page"]) for row in report["errors"]], [
            ("缺失.ofd", None), ("文档.ofd", 1), ("坏掉了.ofd", None),
        ])

    def test_search_refuses_documents_outside_guard_root(self):
        allowed = self.root / "allowed"
        allowed.mkdir()
        report = search_documents("欢迎", self.document, guard=PathGuard(allowed))
        self.assertEqual(report["matches"], [])
        self.assertEqual(report["documents_checked"], 0)
        self.assertEqual(report["skipped_outside_root"], 1)

    def test_page_selection_uses_original_numbers_and_includes_coordinates(self):
        with OFDDocument(self.document) as document:
            report = extract_pages(document, selection="3,1,3", include_runs=True)
        self.assertEqual((report["page_count"], report["selected_count"]), (3, 2))
        self.assertEqual([page["page"] for page in report["pages"]], [1, 3])
        page = report["pages"][0]
        self.assertEqual(page["box_mm"], [0, 0, 210, 297])
        self.assertEqual(page["text"], "欢迎阅读")
        self.assertIsNone(page["error"])
        self.assertEqual([(r["text"], r["x_mm"], r["baseline_y_mm"]) for r in page["runs"]], [("欢迎阅读", 20, 30)])

    def test_page_caps_and_missing_content_are_reported(self):
        del self.parts["Doc_0/Pages/Page_1/Content.xml"]
        self.document.write_bytes(zip_parts(self.parts))
        with OFDDocument(self.document) as document:
            with self.assertRaises(PageSelectionError):
                extract_pages(document, selection="2-4")
            with self.assertRaisesRegex(PageSelectionError, "at most 2"):
                extract_pages(document, max_pages=2)
            report = extract_pages(document, selection="2-3", include_runs=True)
        self.assertEqual(report["pages"][0]["error"], "page content is missing")
        self.assertEqual(report["pages"][0]["runs"], [])
        self.assertEqual(report["pages"][1]["text"], "结束")

    def test_search_cli_output_is_machine_readable_even_when_a_file_is_missing(self):
        code, out, err = run("search", "a+b", str(self.document), str(self.root / "缺失.ofd"), "--format", "ndjson")
        self.assertEqual((code, err), (0, ""))
        records = [json.loads(line) for line in out.splitlines()]
        self.assertEqual([row["kind"] for row in records], ["match", "match", "error", "summary"])
        self.assertEqual(records[-1]["pages_checked"], 3)

    def test_pages_cli_keeps_original_file_and_exports_utf8_markdown(self):
        original = self.document.read_bytes()
        code, _, error = run("pages", str(self.document), "-o", str(self.document))
        self.assertEqual(code, 2)
        self.assertIn("相同", error)
        self.assertEqual(self.document.read_bytes(), original)

        output = self.root / "第2页.md"
        code, out, error = run("pages", str(self.document), "--pages", "2", "--format", "markdown", "-o", str(output))
        self.assertEqual((code, out, error), (0, "", ""))
        self.assertEqual(output.read_text(encoding="utf-8"), "## 第 2 页\n\n甲 A+B 乙 a+b\n")
