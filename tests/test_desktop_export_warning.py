from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from ofdkit import desktop
from ofdkit.desktop_data import scan_batch, select_batch_rows, ALL_MONTHS, save_batch

class MixedExportWarningTest(unittest.TestCase):
    def setUp(self):
        if desktop.tk is None:
            self.skipTest("Tk is unavailable")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        inputs = self.root / "input"
        inputs.mkdir()
        from .test_batch import invoice_ofd
        (inputs / "A.ofd").write_bytes(invoice_ofd("001", "106.00"))
        (inputs / "B.ofd").write_bytes(invoice_ofd("002", "53.00"))
        (inputs / "bad.ofd").write_bytes(b"not an OFD")
        (inputs / "unfinished.zip").write_bytes(b"not a ZIP")
        self.batch = scan_batch(inputs, False, "", False)
        self.assertEqual(self.batch.read_failures, 2)

    def window(self, batch=None, rows=()):
        return SimpleNamespace(batch=self.batch if batch is None else batch, busy=False,
            _filter_timer=None, filtered_rows=rows, _options_before_sample=None,
            root=object(), status=Mock(), _save_report_as=Mock())

    def test_mixed_scope_warns_and_can_stop_before_choosing_filename(self):
        app = self.window()
        with patch.object(desktop.messagebox, "askyesno", return_value=False) as warn:
            desktop._Window._choose_batch_destination(app)
        warn.assert_called_once()
        self.assertIn("2 条读取失败", warn.call_args.args[1])
        self.assertIn("不计入金额", warn.call_args.args[1])
        self.assertIn("只看读取失败", warn.call_args.args[1])
        app._save_report_as.assert_not_called()
        self.assertIn("未导出", app.status.set.call_args.args[0])

    def test_filtered_export_still_warns_if_failures_hidden_preserves_scope_and_totals(self):
        rows = tuple(x for x in self.batch.rows if x.total == "53.00")
        self.assertEqual(len(rows), 1)
        app = self.window(rows=rows)
        with patch.object(desktop.messagebox, "askyesno", return_value=True) as warn:
            desktop._Window._choose_batch_destination(app, filtered=True)
        warn.assert_called_once()
        self.assertIn("整批有 2 条读取失败", warn.call_args.args[1])
        args = app._save_report_as.call_args
        self.assertIs(args.args[0], self.batch)
        self.assertEqual(args.args[1], rows)
        path = save_batch(self.batch, self.root / "out.xlsx", args.args[1])
        with ZipFile(path) as z:
            sheet = z.read("xl/worksheets/sheet1.xml")
        self.assertIn(b">53.00<", sheet)
        self.assertNotIn(b">106.00<", sheet)

    def test_failure_list_can_be_exported_without_mixed_amount_prompt(self):
        rows = tuple(x for x in self.batch.rows if x.result.invoice is None)
        app = self.window(rows=rows)
        with patch.object(desktop.messagebox, "askyesno") as warn:
            desktop._Window._choose_batch_destination(app, filtered=True)
        warn.assert_not_called()
        self.assertEqual(app._save_report_as.call_args.args[1], rows)

    def test_warning_does_not_change_clean_batches(self):
        from dataclasses import replace
        app = self.window(batch=replace(self.batch, read_failures=0))
        with patch.object(desktop.messagebox, "askyesno") as warn:
            desktop._Window._choose_batch_destination(app)
        warn.assert_not_called()
        app._save_report_as.assert_called_once()
