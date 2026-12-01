import json
import unittest
from pathlib import Path
from unittest.mock import patch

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
