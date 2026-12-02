"""Desktop workflows for text matches in a folder and a ZIP."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from ofdkit import desktop
from ofdkit.document_tools import search_documents

from ._native_tk import isolated_on_macos
from .ofdbuilder import OFDBuilder, Text, zip_parts


class SearchSourcesTest(unittest.TestCase):
    def test_physical_source_metadata_is_opt_in_and_separates_zip_member(self):
        ordinary = OFDBuilder().build([[Text("说明 正文", 10, 20)]])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            direct = root / "说明.ofd"
            archive = root / "资料.zip"
            direct.write_bytes(ordinary)
            archive.write_bytes(zip_parts({"目录/说明.ofd": ordinary}))
            plain = search_documents("正文", [direct, archive])["matches"]
            located = search_documents("正文", [direct, archive], include_source=True)["matches"]
            self.assertEqual(len(plain), 2)
            self.assertNotIn("source_path", plain[0])
            self.assertEqual([(row.pop("source_path"), row.pop("archive_member")) for row in located], [
                (str(direct), None), (str(archive), "目录/说明.ofd"),
            ])
            self.assertEqual(located, plain)


class DesktopSearchTest(unittest.TestCase):
    @isolated_on_macos
    def test_folder_search_opens_original_page_and_zip_hit_can_be_copied(self):
        if desktop.tk is None:
            self.skipTest("Tkinter is unavailable")
        try:
            window_root = desktop.tk.Tk()
        except desktop.tk.TclError as error:
            self.skipTest(f"Tk display is unavailable: {error}")
        window_root.withdraw()
        self.addCleanup(window_root.destroy)
        error_box = patch.object(desktop.messagebox, "showerror", side_effect=AssertionError)
        self.addCleanup(error_box.stop)
        error_shown = error_box.start()
        window = desktop._Window(window_root)
        search = window.cross_search
        window.tabs.select(search.tab)

        def wait():
            deadline = time.monotonic() + 6
            while window.busy and time.monotonic() < deadline:
                window_root.update()
                time.sleep(0.01)
            window_root.update()
            self.assertFalse(window.busy, "search worker did not finish")
            error_shown.assert_not_called()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            nested = root / "子目录"
            nested.mkdir()
            path = nested / "说明.ofd"
            original = OFDBuilder().build([[Text("第一页", 10, 20)], [Text("正文 Target 中文", 10, 20)]])
            path.write_bytes(original)
            (root / "损坏.ofd").write_bytes(b"not an OFD")
            with patch.object(desktop.filedialog, "askdirectory", return_value=str(root)):
                search.open_folder.invoke()
            search.recursive.set(True)
            search.query.set("target")
            search.search_button.invoke()
            wait()
            self.assertEqual(search.table.item("0", "values")[:3], (path.name, "2", "1"))
            self.assertIn("读取失败 1 项", search.summary.get())
            self.assertFalse(search.issues.instate(["disabled"]))
            search.table.selection_set("0")
            window_root.update()
            search.jump.invoke()
            wait()
            self.assertEqual(window.tabs.select(), str(window.reader_tab))
            self.assertEqual((window.preview.source, window.page_index), (path, 1))
            self.assertIn("正文 Target 中文", window.preview_text.get("1.0", "end"))

            diagnostic = root / "诊断.json"
            with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(diagnostic)):
                window.diagnostic_button.invoke()
            wait()
            report = diagnostic.read_text(encoding="utf-8")
            self.assertEqual(json.loads(report)["document"]["page_counts"]["with_text"], 2)
            self.assertNotIn(path.name, report)
            self.assertNotIn("正文 Target 中文", report)

            archive = root / "资料.zip"
            archive_bytes = zip_parts({"目录/说明.ofd": original})
            archive.write_bytes(archive_bytes)
            window.tabs.select(search.tab)
            with patch.object(desktop.filedialog, "askopenfilename", return_value=str(archive)):
                search.open_file.invoke()
            self.assertTrue(search.recurse_toggle.instate(["disabled"]))
            search.case_sensitive.set(True)
            search.search_button.invoke()
            wait()
            self.assertFalse(search.table.get_children())

            search.query.set("Target")
            search.search_button.invoke()
            wait()
            self.assertEqual(len(search.table.get_children()), 1)
            search.table.selection_set("0")
            window_root.update()
            self.assertTrue(search.jump.instate(["disabled"]))
            self.assertIn("此文档在 ZIP 中", search.detail.get("1.0", "end"))
            with patch.object(window_root, "clipboard_clear"), patch.object(window_root, "clipboard_append") as append:
                search.copy.invoke()
            copied = append.call_args.args[0]
            self.assertIn("第 2 页，第 1 行", copied)
            self.assertIn("正文 Target 中文", copied)
            self.assertEqual(window.tabs.select(), str(search.tab))
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(archive.read_bytes(), archive_bytes)
