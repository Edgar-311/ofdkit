import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from .ofdbuilder import OFDBuilder, Text, zip_parts
from .test_cli import run


class OnboardingTest(unittest.TestCase):
    def test_offline_demo_reads_installed_sample(self):
        code, out, err = run("demo", "--json")
        self.assertEqual((code, err), (0, ""))
        pages = json.loads(out)["pages"]
        self.assertEqual([page["page"] for page in pages], [1, 2, 3])
        self.assertEqual(pages[1]["text"], "第二页：A4 横向")
        self.assertGreater(pages[1]["width_mm"], pages[1]["height_mm"])

    def test_demo_launches_desktop_with_local_sample(self):
        with patch("ofdkit.desktop.main", return_value=0) as open_desktop:
            self.assertEqual(run("demo", "--gui")[0], 0)
        self.assertEqual(Path(open_desktop.call_args.args[0]).name, "multi-page-sizes.ofd")

    def test_doctor_default_keeps_headless_command_usable(self):
        code, out, err = run("doctor", "--json")
        self.assertEqual((code, err), (0, ""))
        report = json.loads(out)
        self.assertTrue(report["sample_ok"])
        self.assertIsNone(report["tk_window"])
        self.assertEqual(set(report["optional"]), {"mcp", "markitdown"})

    def test_gui_accepts_starting_path(self):
        with patch("ofdkit.desktop.main", return_value=0) as open_desktop:
            self.assertEqual(run("gui", "文件夹 有空格")[0], 0)
        open_desktop.assert_called_once_with("文件夹 有空格")

    def test_doctor_exports_only_the_structure_of_reading_results(self):
        parts = OFDBuilder(title="样例标题 PRIVATE-TITLE").parts([[Text("PRIVATE-TEXT", 20, 30)], [], []])
        parts["Doc_0/Pages/Page_2/Content.xml"] = b"not XML PRIVATE-ERROR"
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "PRIVATE-PATH.ofd"
            source.write_bytes(zip_parts(parts))
            report = Path(folder) / "report.json"
            code, out, err = run("doctor", "--file", str(source), "-o", str(report))
            self.assertEqual((code, out), (1, ""))
            self.assertIn("已保存诊断结果", err)
            raw = report.read_text(encoding="utf-8")
            self.assertNotIn("PRIVATE-", raw)
            self.assertNotIn(Path(folder).name, raw)
            data = json.loads(raw)["document"]
            self.assertEqual(data["page_counts"], {"with_text": 1, "without_text": 1, "unreadable": 1})
            self.assertEqual(data["unreadable_pages"], [3])

    def test_doctor_reports_unchecked_pages_and_protects_original_file(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "two.ofd"
            data = OFDBuilder().build([[Text("第一页", 20, 30)], [Text("第二页", 20, 30)]])
            source.write_bytes(data)
            with patch("ofdkit.onboarding.DOCUMENT_CHECK_LIMIT", 1):
                code, out, _ = run("doctor", "--file", str(source), "--json")
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["document"]["remaining_pages"], 1)
            code, _, _ = run("doctor", "--file", str(source), "-o", str(source))
            self.assertEqual(code, 2)
            self.assertEqual(source.read_bytes(), data)

    def test_doctor_saves_a_useful_report_for_an_unreadable_input(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "broken.ofd"
            source.write_bytes(b"broken PRIVATE-ERROR")
            code, out, _ = run("doctor", "--file", str(source), "--json")
            self.assertEqual(code, 2)
            self.assertEqual(json.loads(out)["document"], {"status": "unreadable", "reason": "invalid_ofd"})
