"""Exercise the desktop save command without a native display."""

import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from ofdkit import desktop, desktop_data
from ofdkit.export_output import OutputPathError

from .test_batch import invoice_ofd
from .test_desktop import invoice_sheet_values, make_review_zip


@unittest.skipIf(desktop.tk is None, "Tk is unavailable")
class DesktopExportPathsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.marker = "private-parent-test"
        self.source = self.root / self.marker / "scanned"
        self.source.mkdir(parents=True)
        self.window = desktop._Window.__new__(desktop._Window)
        self.window.root = Mock()
        self.window.status = Mock()
        self.window._start = lambda status, job, receive: receive(job())

    def export(self, batch, rows, suffix):
        target = self.root / ("export" + suffix)
        with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(target)):
            self.window._save_report_as(batch, rows, title="导出", filename="测试")
        if suffix == ".csv":
            self.assertNotIn(self.marker, target.read_text(encoding="utf-8-sig"))
            with target.open(encoding="utf-8-sig", newline="") as stream:
                records = list(csv.DictReader(stream))
            return [r["file"] for r in records], [r["error"] for r in records], None
        with ZipFile(target) as workbook:
            for name in workbook.namelist():
                self.assertNotIn(self.marker.encode(), workbook.read(name), name)
        data = invoice_sheet_values(target)[1:]
        records = [r for r in data if r[14]]
        return [r[14] for r in records], [r[13] for r in records], data[len(records)][12]

    def test_uses_subfolders_and_zip_members_without_changing_local_paths(self):
        for sub, number, total in (("A", "001", "106.00"), ("B", "002", "53.00")):
            folder = self.source / sub
            folder.mkdir()
            (folder / "同名.ofd").write_bytes(invoice_ofd(number, total))
        archive = self.source / "合并.zip"
        with ZipFile(archive, "w") as package:
            package.writestr("内层/同名.ofd", invoice_ofd("003", "21.20"))
        (self.source / "损坏.zip").write_bytes(b"incomplete")
        batch = desktop_data.scan_batch(self.source, True, "", False)
        paths = [(r.result.file, r.source_path) for r in batch.rows]
        self.assertTrue(all(self.marker in path for path, _ in paths))
        self.assertEqual(next(r.source_path for r in batch.rows if r.number == "003"), archive.absolute())
        a, b, z = (str(Path(name)) for name in ("A/同名.ofd", "B/同名.ofd", "合并.zip/内层/同名.ofd"))
        by_number = {r.number: r for r in batch.rows}
        failures = tuple(desktop_data.select_batch_rows(batch.rows, status="读取失败"))
        for suffix in (".xlsx", ".csv"):
            with self.subTest(suffix=suffix):
                names, _, total = self.export(batch, None, suffix)
                self.assertCountEqual(names, [a, b, z, "损坏.zip"])
                if suffix == ".xlsx":
                    self.assertEqual(total, "180.20")
                names, _, total = self.export(batch, (by_number["003"], by_number["002"]), suffix)
                self.assertEqual(names, [z, b])
                if suffix == ".xlsx":
                    self.assertEqual(total, "74.20")
                names, errors, total = self.export(batch, failures, suffix)
                self.assertEqual(names, ["损坏.zip"])
                self.assertTrue(errors[0])
                self.assertIsNone(total)
                direct = desktop_data.scan_batch(archive, False, "", False)
                self.assertEqual(self.export(direct, None, suffix)[0], [z])
                single = desktop_data.review_one_file(self.source / b)
                self.assertEqual(self.export(single, None, suffix)[0], ["同名.ofd"])
        self.assertEqual([(r.result.file, r.source_path) for r in batch.rows], paths)
        program = desktop_data.save_batch(batch, self.root / "program.csv")
        with program.open(encoding="utf-8-sig", newline="") as stream:
            self.assertEqual([r["file"] for r in csv.DictReader(stream)], [p for p, _ in paths])

    def test_same_name_in_one_zip_keeps_its_original_ordinal_when_filtered(self):
        archive = self.source / "重名.zip"
        make_review_zip(archive)
        batch = desktop_data.scan_batch(archive, False, "", True)
        label = str(Path("重名.zip/甲/同名.ofd"))
        rows = tuple(r for r in batch.rows if r.total == "79.50")
        for suffix in (".xlsx", ".csv"):
            with self.subTest(suffix=suffix):
                names, _, _ = self.export(batch, None, suffix)
                self.assertEqual([n for n in names if n.startswith(label)],
                                 [f"{label}（包内第 {n} 项）" for n in (3, 5, 6)])
                names, notes, total = self.export(batch, rows, suffix)
                self.assertEqual(names, [f"{label}（包内第 5 项）"])
                if suffix == ".xlsx":
                    self.assertIn("另有同号记录未导出", notes[0])
                    self.assertEqual(total, "79.50")

    def test_os_error_does_not_reintroduce_a_local_path(self):
        source = self.source / "无权限.ofd"
        source.write_bytes(b"fixture")
        reason = PermissionError(13, "Permission denied", str(source))
        with patch("ofdkit.batch.open_document_source", side_effect=reason):
            batch = desktop_data.scan_batch(self.source, False, "", False)
        self.assertIn(self.marker, batch.results[0].error)
        for suffix in (".xlsx", ".csv"):
            with self.subTest(suffix=suffix):
                names, errors, total = self.export(batch, None, suffix)
                self.assertEqual(names, [source.name])
                self.assertTrue(errors[0])
                self.assertIsNone(total)
        self.assertEqual(batch.results[0].error, str(reason))

        # Also cover the escaped separators in a Windows exception on other platforms.
        windows = PermissionError(13, "Permission denied", f"C:\\{self.marker}\\example.ofd")
        with patch("ofdkit.batch.open_document_source", side_effect=windows):
            batch = desktop_data.scan_batch(self.source, False, "", False)
        self.assertIn(self.marker, batch.results[0].error)
        self.assertIn("read failed", self.export(batch, None, ".csv")[1][0])

    def test_relative_csv_labels_are_still_text_and_sources_remain_protected(self):
        source = self.source / "=测试.ofd"
        source.write_bytes(invoice_ofd("003", "21.20"))
        original = source.read_bytes()
        batch = desktop_data.scan_batch(self.source, False, "", False)
        self.assertEqual(self.export(batch, None, ".csv")[0], ["'=测试.ofd"])
        self.assertEqual(self.export(batch, None, ".xlsx")[0], ["=测试.ofd"])
        with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(source)):
            with self.assertRaises(OutputPathError):
                self.window._save_report_as(batch, None, title="导出", filename="测试")
        self.assertEqual(source.read_bytes(), original)
