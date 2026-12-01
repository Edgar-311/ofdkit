"""Read and export from the desktop workflow without requiring a window on CI."""

import contextlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from ofdkit import desktop
from ofdkit.export_output import OutputPathError

from .ofdbuilder import OFDBuilder, Text, zip_parts


class DesktopTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_preview_preserves_page_boundaries_and_saves_full_utf8_text(self):
        source = self.root / "两页样例.ofd"
        original = OFDBuilder().build([[Text("第一页", 10, 20)], [Text("第二页", 10, 20)]])
        source.write_bytes(original)

        preview = desktop._read_preview(source)
        self.assertEqual(preview.pages, ("第一页", "第二页"))
        target = self.root / "全文.txt"
        self.assertEqual(desktop._save_text(preview, target), target)
        self.assertEqual(target.read_text(encoding="utf-8"), "第一页\n\n第二页")
        with self.assertRaises(OutputPathError):
            desktop._save_text(preview, source)
        self.assertEqual(source.read_bytes(), original)

    def test_batch_review_and_saved_workbook_share_options(self):
        data = {"发票号码": "00000001", "价税合计": "2.00", "合计金额": "2.00", "合计税额": "0.00",
                "购买方名称": "测试购买方"}
        ordinary = OFDBuilder(custom_data=data).build([[Text("测试文本", 10, 20)]])
        source = self.root / "下载.zip"
        original = zip_parts({"一号.ofd": ordinary, "子目录/二号.ofd": ordinary})
        source.write_bytes(original)

        batch = desktop._scan(source, False, "另一家单位", True)
        self.assertIn("价税合计 2.00 元", batch.review)
        self.assertIn("1 条重复记录未计入合计", batch.review)
        self.assertIn("购买方不是 另一家单位", batch.review)
        report = self.root / "汇总.xlsx"
        desktop._save_workbook(batch, report)
        with zipfile.ZipFile(report) as workbook:
            strings = workbook.read("xl/sharedStrings.xml").decode("utf-8")
        self.assertIn("全表合计（排除 1 个重复文件）", strings)
        self.assertIn("一号.ofd", strings)
        self.assertIn("二号.ofd", strings)
        with self.assertRaises(OutputPathError):
            desktop._save_workbook(batch, source)
        self.assertEqual(source.read_bytes(), original)

    def test_folder_scan_explains_how_to_include_subfolders(self):
        child = self.root / "子目录"
        child.mkdir()
        (child / "样例.ofd").write_bytes(OFDBuilder().build([[Text("测试文本", 10, 20)]]))
        with self.assertRaisesRegex(ValueError, "包含子文件夹"):
            desktop._scan(self.root, False, "", False)
        batch = desktop._scan(self.root, True, "", False)
        self.assertEqual(len(batch.results), 1)
        self.assertIn("不是发票", batch.review)

    def test_missing_optional_tk_reports_a_helpful_error(self):
        stderr = io.StringIO()
        with patch.object(desktop, "tk", None), contextlib.redirect_stderr(stderr):
            self.assertEqual(desktop.main(), 2)
        self.assertIn("Tkinter", stderr.getvalue())
