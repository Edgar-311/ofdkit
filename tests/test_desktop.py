"""Read and export from the desktop workflow without requiring a window on CI."""

import contextlib
import csv
import io
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest.mock import patch

from ofdkit import desktop, desktop_data
from ofdkit.export_output import OutputPathError

from ._native_tk import isolated_on_macos
from .ofdbuilder import OFDBuilder, Text, zip_parts


def dated_document(number, day, amount="1.00"):
    date_tag = f"<IssueDate>{day}</IssueDate>" if day else ""
    tag = (f"<root><InvoiceNo>{number}</InvoiceNo>{date_tag}"
           f"<TaxExclusiveTotalAmount>{amount}</TaxExclusiveTotalAmount><TaxTotalAmount>0.00</TaxTotalAmount>"
           f"<TaxInclusiveTotalAmount>{amount}</TaxInclusiveTotalAmount><GoodsInfos><GoodsInfo>"
           f"<Item>测试项{number}</Item><Amount>{amount}</Amount><TaxAmount>0.00</TaxAmount>"
           "</GoodsInfo></GoodsInfos></root>")
    return OFDBuilder().build([[Text("普通测试文档", 10, 20)]], custom_tag=tag)


def mixed_archive():
    """250 readable fixtures of mixed types, followed by an unreadable 251st file."""
    ordinary = OFDBuilder().build([[Text("普通练习文档", 10, 20)]])
    fields = {"发票号码": "00000001", "开票日期": "2026-01-02", "合计金额": "1.00", "合计税额": "0.00", "价税合计": "1.00",
              "购买方名称": "虚构买方", "销售方名称": "虚构卖方"}
    invoice = OFDBuilder(custom_data=fields).build([[Text("字段测试", 10, 20)]])
    incomplete = OFDBuilder(custom_data={"发票号码": "00000002"}).build([[Text("缺少字段的测试文档", 10, 20)]])
    docs = {f"{index:03}-普通.ofd": ordinary for index in range(247)}
    docs.update({"247-带字段.ofd": invoice, "248-缺字段.ofd": incomplete, "249-副本.ofd": invoice, "250-空.ofd": b""})
    return zip_parts(docs)


def practice_document(number):
    return OFDBuilder(custom_data={"发票号码": number, "价税合计": "3.00"}).build([[Text("测试文档", 10, 20)]])


def make_review_zip(path, prefix=""):
    import warnings
    name = "甲/同名.ofd"
    def invoice(marker, amount):
        marker = prefix + marker
        return OFDBuilder(custom_data={"发票号码": "0001", "价税合计": amount}).build(
            [[Text(marker, 10, 20)], [Text(marker + "第二页", 10, 20)]])
    with zipfile.ZipFile(path, "w") as archive, warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        archive.writestr("甲/", b"")
        archive.writestr("说明.txt", b"synthetic note")
        archive.writestr(name, invoice("甲", "53.00"))
        archive.writestr("乙/普通.ofd", OFDBuilder().build([[Text("普通材料", 10, 20)]]))
        archive.writestr(name, invoice("乙", "79.50"))
        archive.writestr("./" + name, invoice("丙", "11.00"))
        archive.writestr("坏.ofd", b"synthetic unreadable")


def progress_zip(path):
    ordinary = OFDBuilder().build([[Text("合成普通文档", 10, 20)]])
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("0000.ofd", practice_document("0001"))
        for index in range(1, 999):
            archive.writestr(f"{index:04}.ofd", ordinary)
        archive.writestr("0999.ofd", b"synthetic unreadable")


def allocation_zip(path):
    from .test_batch import allocated_document

    a = allocated_document()
    b = allocated_document("70.00", "4.20", "30.00", "1.80")
    path.write_bytes(zip_parts({"保留甲.ofd": a, "保留乙.ofd": a, "另册.ofd": b}))


def invoice_sheet_values(path):
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(path) as book:
        texts = [t.text for t in ET.fromstring(book.read("xl/sharedStrings.xml")).iter(ns + "t")]
        sheet = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
    return [[texts[int(c.findtext(ns + "v"))] if c.get("t") == "s" else c.findtext(ns + "v") or None
             for c in row] for row in sheet.find(ns + "sheetData")]


class DesktopTest(unittest.TestCase):

    def test_failure_scope_restoration_uses_current_tcl_filter_values(self):
        tk = desktop.tk
        root = tk.Tcl()
        window = desktop._Window.__new__(desktop._Window)
        window.root = root
        window.busy = False
        window._before_failure_filter = None
        window._filter_timer = None
        window.copy_source = unittest.mock.Mock()
        window._render_batch_page = unittest.mock.Mock()
        window.sort_column, window.sort_reverse = None, False
        original = ("无提醒", "2026-01", "甲")
        window.filter_status, window.filter_month, window.filter_query = (
            tk.StringVar(root, value=value) for value in original
        )
        for var in (window.filter_status, window.filter_month, window.filter_query):
            var.trace_add("write", window._schedule_filter)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "甲.ofd").write_bytes(dated_document("001", "2026-01-02"))
            (folder / "乙.ofd").write_bytes(dated_document("002", "2026-02-02"))
            broken = folder / "坏.ofd"
            broken.write_bytes(b"")
            window.batch = desktop_data.scan_batch(folder, False, "", False)
            window._show_read_failures()
            self.assertEqual([r.label for r in window.filtered_rows], ["读取失败"])
            broken.unlink()
            window.batch = desktop_data.scan_batch(folder, False, "", False)
            self.assertEqual(window.batch.read_failures, 0)
            window._show_read_failures()
            self.assertEqual(window._filter_values(), original)
            self.assertEqual([r.number for r in window.filtered_rows], ["001"])

            broken.write_bytes(b"")
            window.batch = desktop_data.scan_batch(folder, False, "", False)
            window._show_read_failures()
            window.filter_query.set("手动改选")
            window._apply_filter()
            self.assertIsNone(window._before_failure_filter)
            window._show_read_failures()
            self.assertEqual(window._before_failure_filter, ("读取失败", desktop.ALL_MONTHS, "手动改选"))
            window._reset_filters()
            window._apply_filter()
            self.assertIsNone(window._before_failure_filter)
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_preview_preserves_page_boundaries_and_saves_full_utf8_text(self):
        source = self.root / "两页样例.ofd"
        original = OFDBuilder().build([[Text("第一页", 10, 20)], [Text("第二页", 10, 20)]])
        source.write_bytes(original)

        preview = desktop_data.read_preview(source)
        self.assertEqual(preview.pages, ("第一页", "第二页"))
        target = self.root / "全文.txt"
        self.assertEqual(desktop_data.save_text(preview, target), target)
        self.assertEqual(target.read_text(encoding="utf-8"), "第一页\n\n第二页")
        with self.assertRaises(OutputPathError):
            desktop_data.save_text(preview, source)
        self.assertEqual(source.read_bytes(), original)

    def test_batch_review_and_saved_workbook_share_options(self):
        data = {"发票号码": "00000001", "价税合计": "2.00", "合计金额": "2.00", "合计税额": "0.00",
                "购买方名称": "测试购买方"}
        ordinary = OFDBuilder(custom_data=data).build([[Text("测试文本", 10, 20)]])
        source = self.root / "下载.zip"
        original = zip_parts({"一号.ofd": ordinary, "子目录/二号.ofd": ordinary})
        source.write_bytes(original)

        batch = desktop_data.scan_batch(source, False, "另一家单位", True)
        self.assertIn("价税合计 2.00 元", batch.review)
        self.assertIn("1 条重复记录未计入合计", batch.review)
        self.assertIn("购买方不是 另一家单位", "\n".join(batch.rows[0].messages))
        report = self.root / "汇总.xlsx"
        desktop_data.save_batch(batch, report)
        with zipfile.ZipFile(report) as workbook:
            strings = workbook.read("xl/sharedStrings.xml").decode("utf-8")
        self.assertIn("全表合计（排除 1 个重复文件）", strings)
        self.assertIn("一号.ofd", strings)
        self.assertIn("二号.ofd", strings)
        with self.assertRaises(OutputPathError):
            desktop_data.save_batch(batch, source)
        self.assertEqual(source.read_bytes(), original)

    def test_exporting_only_read_failures_does_not_turn_missing_amounts_into_zero(self):
        archive = self.root / "合成.zip"
        make_review_zip(archive)
        batch = desktop_data.scan_batch(archive, False, "", False)
        failed = desktop_data.select_batch_rows(batch.rows, status="读取失败")
        self.assertEqual(len(failed), 1)
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        for label, selected, empty in (("整批", None, False), ("仅读取失败", failed, True)):
            target = desktop_data.save_batch(batch, self.root / (label + ".xlsx"), selected)
            with zipfile.ZipFile(target) as book:
                sheet = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
                row = len(batch.rows if selected is None else selected) + 2
                total = sheet.find(f'.//m:c[@r="M{row}"]', ns)
                self.assertIsNotNone(total.find("m:f", ns))
                if empty:
                    for col in "KLM":
                        cell = sheet.find(f'.//m:c[@r="{col}{row}"]', ns)
                        self.assertEqual(cell.get("t"), "str")
                        self.assertIsNone(cell.find("m:v", ns).text)
                else:
                    self.assertEqual(total.find("m:v", ns).text, "143.50")

    @unittest.skipIf(desktop.tk is None, "Tk is unavailable")
    def test_practice_suggests_a_second_name_for_the_exclusion_comparison(self):
        window = desktop._Window.__new__(desktop._Window)
        window.busy = False
        window.root = object()
        window.status = unittest.mock.Mock()
        window._filter_timer = None
        window._start = lambda status, job, receive: receive(job())

        def suggested(**kw):
            path = self.root / (kw["initialfile"] + kw["defaultextension"])
            return "" if path.exists() else str(path)  # Decline any overwrite.

        first = self.root / "样例发票汇总.xlsx"
        second = self.root / "样例发票汇总-排重对照.xlsx"
        with patch.object(desktop.filedialog, "asksaveasfilename", side_effect=suggested):
            window._options_before_sample = ("", False)
            window.batch = desktop_data.scan_invoice_sample("", False)
            window._choose_batch_destination()
            original = first.read_bytes()
            window.batch = desktop_data.scan_invoice_sample("", True)
            window._choose_batch_destination()
        self.assertTrue(second.exists(), "The two sample exports must not suggest the same path")
        self.assertEqual(first.read_bytes(), original)
        self.assertEqual(invoice_sheet_values(first)[4][12], "265.00")
        rows = invoice_sheet_values(second)
        self.assertEqual([r[12] for r in rows[1:]], ["106.00", "53.00", "106.00", "159.00"])
        self.assertIn("未计入合计", rows[3][13])

        window.filtered_rows = (window.batch.rows[1],)
        with patch.object(desktop.filedialog, "asksaveasfilename", return_value="") as picker:
            window._choose_batch_destination(filtered=True)
        self.assertEqual(picker.call_args.kwargs["initialfile"], "样例筛选结果-排重对照")

        # Only the suggested example name changes; real exports and user overrides stay as before.
        window._options_before_sample = None
        custom = self.root / "自选.xlsx"
        with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(custom)) as picker:
            window._choose_batch_destination()
        self.assertEqual(picker.call_args.kwargs["initialfile"], "发票汇总")
        self.assertEqual(custom.read_bytes(), second.read_bytes())

    def test_excel_marks_only_real_subsets_beside_the_total(self):
        from ofdkit.report import display_width

        for strict in (False, True):
            batch = desktop_data.scan_invoice_sample("", strict)
            target = self.root / "交接.xlsx"
            full = desktop_data.save_batch(batch, target).read_bytes()
            matches = desktop_data.select_batch_rows(batch.rows, query="练习")
            self.assertEqual(desktop_data.save_batch(batch, target, matches).read_bytes(), full)
            self.assertEqual(invoice_sheet_values(target)[4][13], "空白=无可计入数值")
            for filters in ({"status": "无提醒"}, {"query": "练习乙"}):
                with self.subTest(strict=strict, filters=filters):
                    rows = desktop_data.select_batch_rows(batch.rows, **filters)
                    desktop_data.save_batch(batch, target, rows)
                    _, record, total = invoice_sheet_values(target)
                    self.assertEqual(record[14], "02_练习乙.ofd")
                    self.assertEqual(total[10:13], ["50.00", "3.00", "53.00"])
                    self.assertEqual(total[13], "仅含筛选结果，非整批；空白=无可计入数值")
                    with zipfile.ZipFile(target) as book:
                        self.assertNotIn("练习甲", book.read("xl/sharedStrings.xml").decode("utf-8"))
                        data = book.read("xl/worksheets/sheet1.xml")
                        self.assertNotIn(b"106.00", data)
                        sheet = ET.fromstring(data)
                        self.assertEqual(sheet.find("{*}autoFilter").get("ref"), "A1:O2")
                        width = sheet.find('./{*}cols/{*}col[@min="14"]').get("width")
                        self.assertGreaterEqual(float(width), display_width(total[13]))

    def test_filtered_xlsx_only_inherits_review_from_its_own_partial_group(self):
        from .test_amounts import amounts_ofd
        from .test_batch import invoice_ofd

        # Same number, different legacy codes: neither group can taint the other one.
        a = invoice_ofd("0007", "106.00", code="001")
        b = invoice_ofd("0007", "12.00", code="002")
        c = invoice_ofd("0008", "9.00")
        source = self.root / "测试.zip"
        source.write_bytes(zip_parts({
            "留-A1.ofd": a, "留-A2.ofd": a, "隐藏差异.ofd": invoice_ofd("0007", "53.00", code="001"),
            "留-B1.ofd": b, "留-B2.ofd": b, "留-C1.ofd": c, "留-C2.ofd": c,
            "隐藏缺额.ofd": amounts_ofd("0008", None, "0.00", "9.00"), "坏件.ofd": b"",
        }))
        for strict in (False, True):
            batch = desktop_data.scan_batch(source, False, "", strict)
            for query, total, reference, partial in (
                ("留-A1", "106.00", None, 1), ("留-B", "12.00" if strict else "24.00", None if strict else "12.00", 0),
                ("留-C", "18.00", None, 2), ("留-", "242.00" if strict else "254.00", None, 4),
                ("坏件", None, None, 0),
            ):
                with self.subTest(strict=strict, query=query):
                    selected = desktop_data.select_batch_rows(batch.rows, query=query, sort="file", reverse=True)
                    rows = invoice_sheet_values(desktop_data.save_batch(batch, self.root / "核对.xlsx", selected))
                    footer = len(selected) + 1
                    self.assertEqual(rows[footer][12], total)
                    self.assertEqual([r[12] for r in rows[footer + 1:] if r[12]], [reference] if reference else [])
                    self.assertEqual(sum("另有同号记录未导出" in (r[13] or "") for r in rows[1:footer]), partial)
                    self.assertNotIn("隐藏", str(rows))
                    if query == "留-":
                        self.assertIn("2 组同号", str(rows[footer + 1:]))
            with self.assertRaisesRegex(ValueError, "没有可以导出"):
                desktop_data.save_batch(batch, self.root / "空.xlsx", [])
            self.assertFalse((self.root / "空.xlsx").exists())

    def test_line_conflict_workbook_keeps_only_selected_data_and_no_reference(self):
        import hashlib
        try:
            import openpyxl
        except ImportError:
            self.skipTest("openpyxl is not installed")

        source = self.root / "合成.zip"
        allocation_zip(source)
        before = hashlib.sha256(source.read_bytes()).digest()
        for strict in (False, True):
            batch = desktop_data.scan_batch(source, False, "", strict)
            selected = desktop_data.select_batch_rows(batch.rows, query="保留", sort="file", reverse=True)
            for scope, count in ((None, 3), (selected, 2), (selected[:1], 1)):
                with self.subTest(strict=strict, count=count):
                    output = desktop_data.save_batch(batch, self.root / "交接.xlsx", scope)
                    with contextlib.closing(openpyxl.load_workbook(output, read_only=True, data_only=True)) as book:
                        rows, lines = list(book["发票"].values), list(book["明细"].values)[1:]
                    self.assertEqual(rows[-2][10:13], (100 * count, 6 * count, 106 * count))
                    self.assertIsNone(rows[-1][12])
                    self.assertIn("核对", str(rows[-1]))
                    self.assertTrue(all("需核对" in r[13] for r in rows[1:-2]))
                    self.assertEqual("非整批" in rows[-2][13], scope is not None)
                    self.assertNotIn("仅排除一致副本", str(rows))
                    self.assertEqual(len(lines), 2 * count)
                    if scope is not None:
                        self.assertNotIn("另册", str(rows))
                        self.assertTrue(all("另有同号记录未导出" in r[13] for r in rows[1:-2]))
                        self.assertEqual([(r[9], r[11]) for r in lines], [(60, 3.6), (40, 2.4)] * count)
        self.assertEqual(hashlib.sha256(source.read_bytes()).digest(), before)

    def test_scan_progress_counts_completed_rows_across_paths_and_zip_members(self):
        archive = self.root / "批量.zip"
        progress_zip(archive)
        (self.root / "另一个.ofd").write_bytes(b"synthetic unreadable")
        for source, expected, failures in ((archive, 1000, 1), (self.root, 1001, 2)):
            notices = []
            def record(count, summarizing):
                notices.append((count, summarizing))
            batch = desktop_data.scan_batch(source, False, "", False, progress=record)
            self.assertEqual(notices, [(n, False) for n in range(1, expected + 1)] + [(expected, True)])
            self.assertEqual((len(batch.rows), batch.read_failures), (expected, failures))
            self.assertEqual(len(desktop_data.select_batch_rows(batch.rows, status="普通文档")), 998)
        empty = self.root / "空目录"
        empty.mkdir()
        with self.assertRaises(ValueError):
            desktop_data.scan_batch(empty, False, "", False, progress=lambda *_: self.fail("no records"))

    def test_batch_source_path_is_the_scanned_file_not_the_display_or_export_label(self):
        import hashlib

        files = self.root / "递归 批次"
        left, right = files / "甲", files / "乙.zip"
        left.mkdir(parents=True)
        right.mkdir()
        standalone = right / "单份.ofd"
        standalone.write_bytes(practice_document("0001"))
        archives = (left / "本月.zip", right / "本月.zip")
        for archive in archives:
            archive.write_bytes(zip_parts({"子目录/同名.ofd": practice_document("0002"), "子目录/坏件.ofd": b""}))
        partial = left / "未完成.ZIP"
        partial.write_bytes(archives[0].read_bytes()[:16])
        originals = {p: hashlib.sha256(p.read_bytes()).digest() for p in (standalone, *archives, partial)}

        batch = desktop_data.scan_batch(files, True, "", False)
        self.assertEqual(len(batch.rows), 6)
        expected = {standalone: standalone, partial: partial}
        for archive in archives:
            for name in ("同名.ofd", "坏件.ofd"):
                expected[archive / "子目录" / name] = archive
        for row in desktop_data.select_batch_rows(batch.rows, sort="file", reverse=True):
            self.assertEqual(row.source_path, expected[Path(row.result.file)].absolute())
        failures = desktop_data.select_batch_rows(batch.rows, status="读取失败")
        self.assertEqual({r.source_path for r in failures}, {*archives, partial})
        for archive in (*archives, partial):
            explicit = desktop_data.scan_batch(archive, False, "", False)
            self.assertTrue(explicit.rows)
            self.assertTrue(all(r.source_path == archive.absolute() for r in explicit.rows))
        self.assertTrue(all(r.source_path is None for r in desktop_data.scan_invoice_sample("", False).rows))
        # Both exports still carry the member location, not just the enclosing ZIP.
        labels = {str(label) for label in expected}
        xlsx = desktop_data.save_batch(batch, self.root / "复核.xlsx")
        self.assertEqual({r[14] for r in invoice_sheet_values(xlsx)[1:] if r[14]}, labels)
        csv_path = desktop_data.save_batch(batch, self.root / "复核.csv")
        with csv_path.open(encoding="utf-8-sig", newline="") as stream:
            self.assertEqual({r["file"] for r in csv.DictReader(stream)}, labels)
        self.assertEqual(originals, {p: hashlib.sha256(p.read_bytes()).digest() for p in originals})

    def test_incomplete_folder_zip_is_one_failure_not_an_invoice_or_a_zero(self):
        from .test_batch import invoice_ofd
        from ofdkit.batch import find_ofd_files, read_invoices

        damaged = self.root / "另批.ZIP"
        complete = zip_parts({"甲.ofd": invoice_ofd("001", "106.00"), "乙.ofd": invoice_ofd("002", "53.00")})
        partial = complete[:len(complete) // 2]
        damaged.write_bytes(partial)
        (self.root / "说明.zip").write_bytes(zip_parts({"说明.txt": b"notes"}))
        (self.root / "空包.zip").write_bytes(zip_parts({}))
        # CLI and public library discovery keep their existing OFD-only contract.
        self.assertEqual(find_ofd_files([self.root]), ([], []))
        self.assertEqual(read_invoices(self.root), [])
        direct = desktop_data.scan_batch(damaged, False, "", False)
        self.assertEqual((len(direct.rows), direct.read_failures), (1, 1))

        initial = desktop_data.scan_batch(self.root, False, "", False)
        self.assertEqual(initial.sources, [damaged])
        self.assertIn("0 张发票", initial.review)
        self.assertNotIn("价税合计", initial.review)
        self.assertIn("1 个 ZIP 无法确认内容", initial.review)
        self.assertIn("1 个未能检查的 ZIP", initial.count_text)
        (self.root / "正常.zip").write_bytes(zip_parts({"正常.ofd": invoice_ofd("003", "7.00")}))
        for strict in (False, True):
            notices = []
            batch = desktop_data.scan_batch(self.root, False, "", strict,
                                            progress=lambda n, done: notices.append((n, done)))
            self.assertEqual(notices, [(1, False), (2, False), (2, True)])
            self.assertEqual((len(batch.rows), batch.read_failures, batch.unchecked_zips), (2, 1, 1))
            self.assertIn("价税合计 7.00 元", batch.review)
            failed = desktop_data.select_batch_rows(batch.rows, status="读取失败", query="另批")
            row, = failed
            self.assertEqual((row.file, row.total, row.amount), (damaged.name, "", None))
            self.assertIsNone(row.local_source)
            with self.assertRaises(ValueError):
                row.preview()
            for selected, expected in ((None, "7.00"), (failed, None)):
                target = desktop_data.save_batch(batch, self.root / "筛选.xlsx", selected)
                rows = invoice_sheet_values(target)
                record, = [r for r in rows if r[14] == str(damaged)]
                self.assertEqual(record[10:13], [None] * 3)
                self.assertIn("无法确认 ZIP 内容", record[13])
                self.assertEqual(rows[-1][12], expected)
                if selected is not None:
                    self.assertEqual(rows[-1][10:13], [None] * 3)
                    self.assertIn("非整批", rows[-1][13])
                    self.assertNotIn("正常.ofd", str(rows))
            target = desktop_data.save_batch(batch, self.root / "筛选.csv", failed)
            with target.open(encoding="utf-8-sig", newline="") as stream:
                record, = csv.DictReader(stream)
            self.assertEqual(record["file"], str(damaged))
            self.assertIn("cannot inspect ZIP", record["error"])
            for column in ("invoice_number", "amount_without_tax", "tax_amount", "total_amount"):
                self.assertEqual(record[column], "")
        self.assertEqual(damaged.read_bytes(), partial)
        damaged.write_bytes(complete)
        recovered = desktop_data.scan_batch(self.root, False, "", False)
        self.assertEqual((len(recovered.rows), recovered.read_failures, recovered.unchecked_zips), (3, 0, 0))
        self.assertIn("价税合计 166.00 元", recovered.review)
        self.assertNotIn("无法确认", recovered.review)

    def test_filtered_totals_keep_warning_when_read_failures_are_excluded(self):
        source = self.root / "本月归档.zip"
        malformed = self.root / "未传完.zip"
        original = zip_parts({
            "日期有效.ofd": dated_document("001", "2026-01-12", "106.00"),
            "站点不可读.ofd": b"",
            "附件组.zip": zip_parts({"说明.txt": b"not read"}),
        })
        source.write_bytes(original)
        malformed.write_bytes(b"")
        for origin, failure_count in ((self.root, 2), (source, 1)):
            for strict in (True, False):
                with self.subTest(origin=origin, strict=strict):
                    batch = desktop_data.scan_batch(origin, False, "", strict)
                    self.assertEqual(batch.read_failures, failure_count)
                    selected = desktop_data.select_batch_rows(batch.rows, month="2026-01")
                    summary = desktop_data.filtered_summary(batch, selected)
                    self.assertIn("无法确认这些文件的开票月份", summary)
                    self.assertIn("价税合计 106.00 元", summary)
                    report = desktop_data.save_batch(batch, self.root / "交接.xlsx", selected)
                    rows = invoice_sheet_values(report)
                    self.assertEqual((len(rows), rows[-1][12]), (3, "106.00"))
                    self.assertEqual(rows[-1][13], "内层 ZIP 未展开；仅含筛选结果，非整批；空白=无可计入数值"
                                                  "\n另有读取失败，未计入")
                    for hidden in ("站点不可读.ofd", "未传完.zip", "附件组.zip"):
                        self.assertNotIn(hidden, str(rows))
                        self.assertNotIn(hidden, summary)
                    with zipfile.ZipFile(report) as z:
                        sheet = z.read("xl/worksheets/sheet1.xml").decode()
                        self.assertIn('r="3" ht="30" customHeight="1"', sheet)
                        self.assertIn('<autoFilter ref="A1:O2"/>', sheet)
                        self.assertIn('<alignment wrapText="1"/>', z.read("xl/styles.xml").decode())
                    failures = desktop_data.select_batch_rows(batch.rows, status="读取失败")
                    failures_only = desktop_data.filtered_summary(batch, failures)
                    self.assertNotIn("筛选范围外另有读取失败", failures_only)
                    self.assertNotIn("另有读取失败", str(invoice_sheet_values(
                        desktop_data.save_batch(batch, self.root / "全部.xlsx"))))
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(malformed.read_bytes(), b"")

    def test_nested_zip_notice_does_not_read_count_or_export_the_inner_archive(self):
        from ofdkit.batch import find_ofd_files, read_invoices

        inner = zip_parts({"乙.ofd": dated_document("002", "2026-01-01", "53.00")})
        only = self.root / "未展开.zip"
        only.write_bytes(zip_parts({"组二/乙.ZIP": inner}))
        self.assertEqual(find_ofd_files([self.root]), ([], []))
        self.assertEqual(read_invoices(self.root), [])
        self.assertEqual(len(read_invoices(only)), 1)  # Existing library empty-archive result.
        for source in (self.root, only):
            batch = desktop_data.scan_batch(source, False, "", False)
            self.assertEqual((batch.rows, batch.read_failures, batch.unchecked_zips), ((), 0, 0))
            self.assertIn("内层 ZIP 未展开", batch.count_text)
            self.assertIn("最外层 ZIP 解压到单独的文件夹", batch.review)
            self.assertIn("包含子文件夹", batch.review)
            for text in (batch.review, desktop_data.filtered_summary(batch, [])):
                self.assertNotIn("没有 OFD", text)
                self.assertNotIn("0.00", text)
            with self.assertRaisesRegex(ValueError, "没有可以导出"):
                desktop_data.save_batch(batch, self.root / "不应保存.xlsx")

        mixed = self.root / "交接.zip"
        a = dated_document("001", "2026-01-31", "106.00")
        mixed.write_bytes(zip_parts({"甲.ofd": a, "乙.ZIP": inner, "附件.zip": zip_parts({"说明.txt": b"note"})}))
        (self.root / "材料.zip").write_bytes(zip_parts({"摘要.txt": b"note", "附件.zip/": b""}))
        original_open = zipfile.ZipFile.open

        def checked_open(z, name, *args, **kwargs):
            label = name.filename if isinstance(name, zipfile.ZipInfo) else name
            self.assertFalse(label.lower().endswith(".zip"), label)
            return original_open(z, name, *args, **kwargs)

        for source in (self.root, mixed):
            progress = []
            with patch.object(zipfile.ZipFile, "open", checked_open):
                batch = desktop_data.scan_batch(source, True, "", False,
                                                progress=lambda n, done: progress.append((n, done)))
            self.assertEqual(progress, [(1, False), (1, True)])
            self.assertEqual((len(batch.rows), batch.read_failures), (1, 0))
            self.assertIn("交接.zip", batch.review)
            self.assertNotIn("材料.zip", batch.review)
            selected = desktop_data.select_batch_rows(batch.rows, month="2026-01")
            text = desktop_data.filtered_summary(batch, selected)
            self.assertIn("内层 ZIP 未展开", text)
            self.assertIn("匹配所有已查记录", text)
            self.assertIn("价税合计 106.00 元", text)
            for hidden in ("匹配整批", "交接.zip", "未展开.zip", "乙.ZIP", "53.00"):
                self.assertNotIn(hidden, text)
            rows = invoice_sheet_values(desktop_data.save_batch(batch, self.root / "交接.xlsx", selected))
            self.assertEqual((len(rows), rows[2][12]), (3, "106.00"))
            self.assertEqual(rows[2][13], "内层 ZIP 未展开；空白=无可计入数值")
            self.assertNotIn("乙.ZIP", str(rows))

        (self.root / "上月.ofd").write_bytes(dated_document("003", "2025-12-31", "79.50"))
        batch = desktop_data.scan_batch(self.root, True, "", True)
        current = desktop_data.select_batch_rows(batch.rows, month="2026-01")
        text = desktop_data.filtered_summary(batch, current)
        self.assertIn("内层 ZIP 未展开", text)
        self.assertIn("仅含筛选结果", text)
        self.assertIn("价税合计 106.00 元", text)
        self.assertNotIn("79.50", text)
        self.assertIn("内层 ZIP 未展开", desktop_data.filtered_summary(batch, []))
        report = self.root / "交接.xlsx"
        all_rows = invoice_sheet_values(desktop_data.save_batch(batch, report))
        self.assertEqual(all_rows[-1][12:14], ["185.50", "内层 ZIP 未展开；空白=无可计入数值"])
        selected_rows = invoice_sheet_values(desktop_data.save_batch(batch, report, current))
        self.assertEqual(selected_rows[-1][12:14],
                         ["106.00", "内层 ZIP 未展开；仅含筛选结果，非整批；空白=无可计入数值"])
        for hidden in ("上月.ofd", "79.50", "未展开.zip", "乙.ZIP", "53.00"):
            self.assertNotIn(hidden, str(selected_rows))

    def test_document_attachments_and_non_zip_files_do_not_warn_about_nested_archives(self):
        parts = OFDBuilder().parts([[Text("普通文档", 10, 20)]])
        parts["附件/材料.ZIP"] = zip_parts({"说明.txt": b"note"})
        document = zip_parts(parts)
        (self.root / "普通.ofd").write_bytes(document)
        (self.root / "下载.zip").write_bytes(document)
        (self.root / "汇总.zip").write_bytes(zip_parts({"普通.ofd": document, "附件.txt": b"note"}))
        batch = desktop_data.scan_batch(self.root, True, "", False)
        self.assertFalse(batch.has_nested_zips)
        self.assertEqual((len(batch.rows), batch.read_failures), (3, 0))
        self.assertTrue(all(r.statuses == ("普通文档",) for r in batch.rows))

    def test_folder_finds_a_single_ofd_with_zip_suffix_and_counts_copies_normally(self):
        from ofdkit.batch import find_ofd_files
        from .test_batch import invoice_ofd

        root = self.root / "收件"
        root.mkdir()
        package = root / "下载.ZIP"
        data = invoice_ofd("002", "53.00")
        package.write_bytes(data)
        (root / "附件.zip").write_bytes(zip_parts({"说明.txt": b"notes", "资料/OFD.xml": b"<note/>"}))
        self.assertEqual(find_ofd_files([root]), ([], []), "non-desktop discovery is unchanged")
        direct = desktop_data.scan_batch(package, False, "", False)
        folder = desktop_data.scan_batch(root, False, "", False)
        self.assertEqual(folder.results, direct.results)
        row, = folder.rows
        self.assertEqual((row.source_path, row.total), (package.absolute(), "53.00"))
        self.assertIsNone(row.archive_ordinal)
        self.assertIsNone(row.local_source)
        self.assertIsNone(direct.rows[0].local_source)
        with self.assertRaises(OutputPathError):
            desktop_data.save_batch(folder, package)

        other = invoice_ofd("001", "106.00")
        (root / "独立.ofd").write_bytes(other)
        (root / "打包.zip").write_bytes(zip_parts({"资料/副本.ofd": other}))
        for strict, expected in ((False, "265.00"), (True, "159.00")):
            batch = desktop_data.scan_batch(root, False, "", strict)
            self.assertEqual((len(batch.rows), batch.read_failures), (3, 0))
            self.assertIn(f"价税合计 {expected} 元", batch.review)
            rows = invoice_sheet_values(desktop_data.save_batch(batch, self.root / "交接.xlsx"))
            self.assertEqual(rows[4][12], expected)
            self.assertEqual([r[12] for r in rows if r[14] == str(package)], ["53.00"])
            output = desktop_data.save_batch(batch, self.root / "交接.csv")
            with output.open(encoding="utf-8-sig", newline="") as stream:
                entries = list(csv.DictReader(stream))
            self.assertEqual([r["total_amount"] for r in entries if r["file"] == str(package)], ["53.00"])
        self.assertEqual(package.read_bytes(), data)

    def test_root_marker_keeps_direct_zip_precedence_validation_and_limits(self):
        from ofdkit import _sources, package
        from .test_batch import invoice_ofd

        nested = self.root / "子目录"
        nested.mkdir()
        path = nested / "收到.zip"
        fields = {"发票号码": "001", "价税合计": "53.00"}
        parts = OFDBuilder(custom_data=fields).parts([[Text("合成文档", 10, 20)]])
        parts["附件/其他.ofd"] = invoice_ofd("002", "106.00")
        parts["附件/资料.zip"] = zip_parts({"说明.txt": b"note"})
        parts["ofd.XML"] = parts.pop("OFD.xml")
        path.write_bytes(zip_parts(parts))
        with self.assertRaisesRegex(ValueError, "包含子文件夹"):
            desktop_data.scan_batch(self.root, False, "", False)

        def check_same():
            explicit = desktop_data.scan_batch(path, False, "", False)
            folder = desktop_data.scan_batch(self.root, True, "", False)
            self.assertEqual(folder.results, explicit.results)
            self.assertFalse(folder.has_nested_zips or explicit.has_nested_zips)
            row, = folder.rows
            return row

        self.assertEqual(check_same().total, "53.00", "root document takes precedence over its attachment")
        with patch.object(_sources, "MAX_ENTRIES", len(parts) - 1):
            limited = desktop_data.scan_batch(self.root, True, "", False)
            self.assertEqual((limited.unchecked_zips, limited.read_failures), (1, 1))
            self.assertEqual(limited.rows[0].total, "")
        with patch.object(package, "MAX_PART_SIZE", 1):
            self.assertIn("读取失败", check_same().statuses)
        parts["ofd.XML"] = b"<note/>"
        path.write_bytes(zip_parts(parts))
        rejected = check_same()
        self.assertEqual((rejected.total, rejected.statuses), ("", ("读取失败",)))
        failed = desktop_data.scan_batch(self.root, True, "", False)
        self.assertEqual(desktop_data.select_batch_rows(failed.rows, status="读取失败"), [rejected])
        _, record, total = invoice_sheet_values(desktop_data.save_batch(failed, self.root / "问题.xlsx"))
        self.assertEqual(record[10:13], [None] * 3)
        self.assertEqual(total[10:13], [None] * 3)
        self.assertIn("读不出来", record[13])
        path.write_bytes(OFDBuilder().build([[Text("普通文档", 10, 20)]]))
        self.assertEqual(check_same().statuses, ("普通文档",))

    def test_folder_zip_discovery_respects_recursion_and_directory_limit(self):
        from ofdkit import _sources

        nested = self.root / "子目录"
        nested.mkdir()
        archive = nested / "一次下载.zip"
        archive.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "包含子文件夹"):
            desktop_data.scan_batch(self.root, False, "", False)
        row, = desktop_data.scan_batch(self.root, True, "", False).rows
        self.assertEqual(row.file, str(archive.relative_to(self.root)))
        self.assertIn("重新下载", row.messages[0])
        archive.write_bytes(zip_parts({"a.ofd": practice_document("001"), "说明.txt": b"notes"}))
        with patch.object(_sources, "MAX_ENTRIES", 1), patch.object(_sources, "_read_member") as read:
            limited = desktop_data.scan_batch(self.root, True, "", False)
            read.assert_not_called()
        self.assertEqual((limited.unchecked_zips, limited.read_failures), (1, 1))
        self.assertIn("条目数超过读取上限", limited.rows[0].messages[0])
        with patch.object(_sources, "MAX_ENTRIES", 2):
            valid = desktop_data.scan_batch(self.root, True, "", False)
        self.assertEqual((len(valid.rows), valid.read_failures, valid.rows[0].number), (1, 0, "001"))

    def test_folder_scan_explains_how_to_include_subfolders(self):
        child = self.root / "子目录"
        child.mkdir()
        (child / "样例.ofd").write_bytes(OFDBuilder().build([[Text("测试文本", 10, 20)]]))
        with self.assertRaisesRegex(ValueError, "包含子文件夹"):
            desktop_data.scan_batch(self.root, False, "", False)
        batch = desktop_data.scan_batch(self.root, True, "", False)
        self.assertEqual(len(batch.results), 1)
        self.assertIn("不是发票", batch.review)

    def test_missing_optional_tk_reports_a_helpful_error(self):
        stderr = io.StringIO()
        with patch.object(desktop, "tk", None), contextlib.redirect_stderr(stderr):
            self.assertEqual(desktop.main(), 2)
        self.assertIn("Tkinter", stderr.getvalue())

    def test_search_offsets_and_selected_markdown_use_original_pages(self):
        preview = desktop_data.Preview(None, ("第一行\n例 😀Ab AB", "第二页 *小节*", "第三页"), 0)
        hits, truncated = desktop_data.find_preview(preview, "ab", limit=1)
        self.assertEqual([(hit.page, hit.line, hit.start, hit.end) for hit in hits], [(1, 2, 3, 5)])
        self.assertTrue(truncated)
        exact, _ = desktop_data.find_preview(preview, "ab", case_sensitive=True)
        self.assertFalse(exact)

        target = self.root / "选中.md"
        desktop_data.save_text(preview, target, "3,2")
        self.assertEqual(target.read_text(encoding="utf-8"), "## 第 2 页\n\n第二页 \\*小节\\*\n\n## 第 3 页\n\n第三页")
        with self.assertRaises(ValueError):
            desktop_data.save_text(preview, target, "9")
        self.assertIn("第二页", target.read_text(encoding="utf-8"))

    def test_filter_summary_matches_excel_amounts_without_turning_missing_or_tiny_values_into_zero(self):
        from .test_amounts import amounts_ofd

        cases = (
            ("缺值", None, "无可计入数值", None),
            ("无效", "无法识别", "无可计入数值", None),
            ("为零", "0", "0.00 元", "0"),
            ("一位", "3.1", "3.10 元", "3.1"),
            ("半分", "1.005", "1.005 元", "1.005"),
            ("负数", "-0.004", "-0.004 元", "-0.004"),
            ("文本", "0.0000001", "1E-7（Excel 按文本保存）", "1E-7"),
        )
        path = self.root / "测试.ofd"
        for name, amount, display, cache in cases:
            with self.subTest(case=name):
                path.write_bytes(amounts_ofd("001", amount, "12.00", None))
                batch = desktop_data.scan_batch(self.root, False, "", False)
                before = desktop_data.filtered_summary(batch, batch.rows)
                for text in (before, batch.review):
                    self.assertIn("价税合计 " + display, text)
                    self.assertIn("金额 12.00 元", text)
                    self.assertIn("税额 无可计入数值", text)
                    self.assertEqual("两位小数" in text, name in ("半分", "负数"))
                saved = desktop_data.save_batch(batch, self.root / "输出.xlsx", batch.rows)
                self.assertEqual(invoice_sheet_values(saved)[2][10:13], ["12.00", None, cache])

    def test_filter_summary_uses_full_group_decisions_but_no_hidden_details(self):
        path = self.root / "2026-01-内部测试.zip"
        a = dated_document("001", "2026-01-31", "53.00")
        clean = dated_document("002", "2026-01-01", "11.00")
        path.write_bytes(zip_parts({
            "选取甲.ofd": a, "选取乙.ofd": a, "隐藏.ofd": dated_document("001", "2025-12-31", "79.50"),
            "普通甲.ofd": clean, "普通乙.ofd": clean, "普通丙.ofd": clean,
            "冲销甲.ofd": dated_document("003", "2024-01-01", "17.00"),
            "冲销乙.ofd": dated_document("004", "2024-01-02", "-17.00"),
            "损坏.ofd": b"", "说明.ofd": OFDBuilder().build([[Text("普通文档", 10, 20)]]),
        }))
        for strict in (False, True):
            batch = desktop_data.scan_batch(path, False, "", strict)
            self.assertIn("共 10 条记录", batch.review)
            self.assertNotIn("个文件", batch.review)
            self.assertIn("匹配整批记录", desktop_data.filtered_summary(batch, batch.rows))
            for query, amount in (("选取甲", "53.00"), ("选取", "106.00"), ("", "117.00" if strict else "139.00")):
                rows = desktop_data.select_batch_rows(batch.rows, month="2026-01", query=query)
                text = desktop_data.filtered_summary(batch, rows)
                self.assertIn("所有匹配页", text)
                self.assertIn(f"共 {len(rows)} 条记录", text)
                self.assertNotIn("个文件", text)
                self.assertIn(f"价税合计 {amount} 元", text)
                self.assertIn("另有同号记录在筛选范围外", text)
                self.assertIn("人工核对", text)
                for hidden in ("内部测试", "选取", "2026-01", "2025-12-31", "79.50", "隐藏", "仅供参考"):
                    self.assertNotIn(hidden, text)
                if strict and not query:
                    self.assertIn("1 组一致副本各计一次", text)
                    self.assertIn("2 条重复记录未计入合计", text)
                target = desktop_data.save_batch(batch, self.root / "交接.xlsx", rows)
                self.assertEqual(invoice_sheet_values(target)[len(rows) + 1][12], amount)
            offset = desktop_data.select_batch_rows(batch.rows, query="冲销")
            self.assertIn("价税合计 0.00 元", desktop_data.filtered_summary(batch, offset))
            for status in ("读取失败", "普通文档"):
                selected = desktop_data.select_batch_rows(batch.rows, status=status)
                text = desktop_data.filtered_summary(batch, selected)
                self.assertIn("没有可计入的发票数据", text)
                self.assertNotIn("0.00", text)
            self.assertEqual(desktop_data.filtered_summary(batch, []), "没有匹配的记录。请修改或清除筛选条件。")

    def test_issue_month_uses_valid_dates_not_the_archive_name_or_other_filters(self):
        source = self.root / "2026-01-汇总.zip"
        days = ("2025-12-31", "2026年1月1日", "20260131", "2026/2/1", "2026-01-32", None,
                "2024-02-29", "2025-02-29", "2025-12-01", "2025-01-02")
        docs = {f"样例{i}.ofd": dated_document(f"{i:02}", day) for i, day in enumerate(days)}
        docs.update({"说明.ofd": OFDBuilder().build([[Text("普通材料", 10, 20)]]), "未完成.ofd": b""})
        source.write_bytes(zip_parts(docs))
        batch = desktop_data.scan_batch(source, False, "", False)
        self.assertEqual(desktop_data.month_choices(batch.rows),
                         ("全部月份", "2026-02", "2026-01", "2025-12", "2025-01", "2024-02", "缺失或无效"))

        def numbers(month, **filters):
            return [r.number for r in desktop_data.select_batch_rows(batch.rows, month=month, **filters)]

        self.assertEqual(len(numbers("全部月份", query="2026-01")), 12)
        self.assertEqual(numbers("2026-01", query="2026-01", sort="date", reverse=True), ["02", "01"])
        self.assertEqual(numbers("2026-01", query="样例1", status="无提醒"), ["01"])
        self.assertEqual(numbers("2026-01", query="样例1", status="有提醒"), [])
        self.assertEqual(numbers("2024-02"), ["06"])
        self.assertEqual(numbers("2025-02"), [])
        self.assertEqual(numbers("缺失或无效"), ["04", "05", "07"])
        self.assertEqual(numbers("缺失或无效", status="读取失败"), [])
        self.assertEqual(numbers("缺失或无效", status="普通文档"), [])
        self.assertEqual(desktop_data.month_choices(desktop_data.select_batch_rows(batch.rows, month="2026-01")),
                         ("全部月份", "2026-01"))

    def test_month_exports_keep_cross_month_conflict_but_never_the_other_months_contents(self):
        source = self.root / "混合月份.zip"
        jan = dated_document("0001", "2026-01-01", "53.00")
        data = zip_parts({"甲.ofd": jan, "乙.ofd": jan, "上月.ofd": dated_document("0001", "2025-12-31", "53.00"),
                          "下月.ofd": dated_document("0002", "2026-02-01", "79.50")})
        source.write_bytes(data)
        for strict in (False, True):
            batch = desktop_data.scan_batch(source, False, "", strict)
            selected = desktop_data.select_batch_rows(batch.rows, month="2026-01", status="重复号码")
            self.assertEqual(len(selected), 2)
            target = desktop_data.save_batch(batch, self.root / "核对.xlsx", selected)
            rows = invoice_sheet_values(target)
            self.assertEqual(rows[3][12], "106.00")
            self.assertIn("仅含筛选结果，非整批", rows[3][13])
            self.assertTrue(all("另有同号记录未导出" in r[13] for r in rows[1:3]))
            self.assertFalse(any(r[12] for r in rows[4:]))
            with zipfile.ZipFile(target) as book:
                text = book.read("xl/sharedStrings.xml").decode()
                for hidden in ("上月", "下月", "测试项0002"):
                    self.assertNotIn(hidden, text)
                details = ET.fromstring(book.read("xl/worksheets/sheet2.xml"))
                self.assertEqual(len(details.find("{*}sheetData")), 3)
                self.assertNotIn(b"79.50", book.read("xl/worksheets/sheet2.xml"))
                sheet = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
                formula = sheet.findtext('.//{*}c[@r="M4"]/{*}f')
                self.assertEqual(formula, None if strict else 'IF(SUBTOTAL(102,M2:M3)>0,SUBTOTAL(109,M2:M3),"")')
            target = desktop_data.save_batch(batch, self.root / "核对.csv", selected)
            with target.open(encoding="utf-8-sig", newline="") as f:
                self.assertEqual([r["issue_date"] for r in csv.DictReader(f)], ["2026-01-01"] * 2)
        self.assertEqual(source.read_bytes(), data)

    def test_sorted_filtered_export_keeps_full_scan_and_protects_spreadsheet_cells(self):
        amounts = ("2.00", "15.50", "无法识别")
        for index, amount in enumerate(amounts):
            fields = {"发票号码": f"{index+1:08d}", "价税合计": amount, "合计金额": amount, "合计税额": "0.00",
                      "开票日期": "2026-01-02", "销售方名称": "=2+2" if index == 0 else "另一家"}
            (self.root / f"{index}.ofd").write_bytes(OFDBuilder(custom_data=fields).build([[Text("普通测试文档", 10, 20)]]))
        batch = desktop_data.scan_batch(self.root, False, "", False)
        matching = desktop_data.select_batch_rows(batch.rows, sort="amount", reverse=True)
        self.assertEqual([row.total for row in matching], ["15.50", "2.00", "无法识别"])
        self.assertEqual([row.total for row in desktop_data.select_batch_rows(batch.rows, status="数据提醒")], ["无法识别"])
        selected = desktop_data.select_batch_rows(batch.rows, query="=2+2")
        output = self.root / "筛选结果.csv"
        desktop_data.save_batch(batch, output, selected)
        with output.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual([(row["invoice_number"], row["seller_name"]) for row in rows], [("00000001", "'=2+2")])
        self.assertEqual(len(batch.rows), 3)

    def test_invoice_practice_exports_text_numbers_and_consistent_duplicate(self):
        ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        for exclude, expected in ((False, "265.00"), (True, "159.00")):
            with self.subTest(exclude=exclude):
                batch = desktop_data.scan_invoice_sample("", exclude)
                self.assertEqual([row.number for row in batch.rows], [
                    "00000000000000000001", "00000000000000000002", "00000000000000000001",
                ])
                self.assertEqual([row.total for row in batch.rows], ["106.00", "53.00", "106.00"])
                self.assertEqual([row.label for row in batch.rows], ["重复号码", "无提醒", "重复号码"])
                self.assertIn(f"价税合计 {expected} 元", batch.review)
                self.assertTrue(all(Path(row.file).name == row.file == row.result.file for row in batch.rows))
                destination = self.root / "样例发票汇总.xlsx"
                desktop_data.save_batch(batch, destination)
                with zipfile.ZipFile(destination) as workbook:
                    self.assertIsNone(workbook.testzip())
                    sheets = ET.fromstring(workbook.read("xl/workbook.xml")).findall(".//s:sheet", ns)
                    self.assertEqual([sheet.get("name") for sheet in sheets], ["发票", "明细"])
                    strings = [item.text for item in ET.fromstring(workbook.read("xl/sharedStrings.xml")).findall("s:si/s:t", ns)]
                    rows = ET.fromstring(workbook.read("xl/worksheets/sheet1.xml")).findall(".//s:row", ns)
                values = [[strings[int(cell.findtext("s:v", namespaces=ns))] if cell.get("t") == "s"
                           else cell.findtext("s:v", namespaces=ns) for cell in row] for row in rows]
                header = values[0]
                self.assertEqual([r[header.index("发票号码")] for r in values[1:4]], [row.number for row in batch.rows])
                self.assertEqual([r[header.index("文件")] for r in values[1:4]], [row.file for row in batch.rows])
                self.assertIn(float(expected), [float(row[header.index("价税合计")]) for row in values[4:]
                                              if row[header.index("价税合计")]])
                with self.assertRaises(OutputPathError):
                    desktop_data.save_batch(batch, batch.sources[0])

    def test_read_failure_count_matches_the_whole_batch_filter(self):
        archive = self.root / "练习.zip"
        archive.write_bytes(mixed_archive())
        batch = desktop_data.scan_batch(archive, False, "", True)
        self.assertEqual(batch.count_text, "整批 251 条，读取失败 1 条")
        failed = desktop_data.select_batch_rows(batch.rows, status="读取失败")
        self.assertEqual(batch.read_failures, len(failed))
        self.assertEqual(failed, [batch.rows[250]])
        for status, expected in (("普通文档", 247), ("重复号码", 2), ("数据提醒", 1)):
            self.assertEqual(len(desktop_data.select_batch_rows(batch.rows, status=status)), expected)
        sample = desktop_data.scan_invoice_sample("", False)
        self.assertEqual(sample.read_failures, 0)
        self.assertEqual(desktop_data.select_batch_rows(sample.rows, status="读取失败"), [])

    def test_one_file_review_never_discovers_neighbors_or_overwrites_source(self):
        source = self.root / "本次.ofd"
        original = practice_document("00000001")
        source.write_bytes(original)
        (self.root / "旁边.ofd").write_bytes(practice_document("00000002"))
        with patch.object(desktop_data, "find_ofd_files", side_effect=AssertionError("no discovery")):
            result = desktop_data.review_one_file(source)
            self.assertEqual(result.sources, [source])
            self.assertEqual([row.number for row in result.rows], ["00000001"])
            target = desktop_data.save_batch(result, self.root / "本次.xlsx")
            with zipfile.ZipFile(target) as workbook:
                text = workbook.read("xl/sharedStrings.xml").decode()
                self.assertIn("00000001", text)
                self.assertNotIn("00000002", text)
                self.assertNotIn("旁边.ofd", text)
            with self.assertRaises(OutputPathError):
                desktop_data.save_batch(result, source)
            self.assertEqual(source.read_bytes(), original)
            # Even if a once-opened file becomes a directory, don't inspect children.
            folder = self.root / "目录.ofd"
            folder.mkdir()
            (folder / "不得读取.ofd").write_bytes(original)
            failed = desktop_data.review_one_file(folder)
            self.assertEqual(failed.read_failures, 1)
            self.assertEqual([r.file for r in failed.rows], ["目录.ofd"])

    def test_batch_preview_refuses_changed_missing_or_nonregular_sources(self):
        source = self.root / "本地.ofd"
        source.write_bytes(practice_document("0001"))
        row, = desktop_data.scan_batch(self.root, False, "", False).rows
        self.assertEqual(row.preview().pages, ("测试文档",))
        source.rename(self.root / "存档")
        with patch.object(desktop_data, "read_preview", side_effect=AssertionError("no stale read")):
            with self.assertRaises(OSError):
                row.preview()
            source.write_bytes(practice_document("0002"))
            with self.assertRaises(ValueError):
                row.preview()
            source.unlink()
            source.mkdir()
            with self.assertRaises(ValueError):
                row.preview()

    def test_source_must_stay_the_same_across_the_batch_read(self):
        import os
        path = self.root / "核对.ofd"
        read = desktop_data.read_invoice_files
        for mode in ("replaced", "resized", "retimed", "removed"):
            with self.subTest(mode=mode):
                path.write_bytes(practice_document("0001"))

                def changed(*args, **kwargs):
                    rows = read(*args, **kwargs)
                    if mode == "replaced":
                        path.rename(self.root / "旧件")
                        path.write_bytes(practice_document("0002"))
                    elif mode == "resized":
                        with path.open("ab") as f:
                            f.write(b"synthetic change")
                    elif mode == "retimed":
                        t = path.stat().st_mtime_ns + 2_000_000_000
                        os.utime(path, ns=(t, t))
                    else:
                        path.unlink()
                    return rows

                with patch.object(desktop_data, "read_invoice_files", side_effect=changed):
                    row, = desktop_data.scan_batch(self.root, False, "", False).rows
                self.assertEqual(row.number, "0001", "the original scan output is preserved")
                self.assertTrue(row.local_unavailable)
                self.assertIsNone(row.local_source)
                with self.assertRaises(ValueError):
                    row.preview()

    def test_blank_page_can_open_but_all_unreadable_pages_cannot(self):
        source = self.root / "普通.ofd"
        parts = OFDBuilder().parts([[]])
        source.write_bytes(zip_parts(parts))
        row, = desktop_data.scan_batch(self.root, False, "", False).rows
        self.assertEqual(row.preview().pages, ("",))
        del parts["Doc_0/Pages/Page_0/Content.xml"]
        source.write_bytes(zip_parts(parts))
        row, = desktop_data.scan_batch(self.root, False, "", False).rows
        with self.assertRaisesRegex(desktop_data.OFDError, "没有可读取的页面"):
            row.preview()

    def test_batch_preview_keeps_the_scanned_folder_boundary(self):
        import sys
        from .test_guard import link_folder

        allowed, outside = self.root / "本批", self.root / "其他"
        sub = allowed / "子目录"
        sub.mkdir(parents=True)
        outside.mkdir()
        (sub / "同名.ofd").write_bytes(practice_document("0001"))
        (outside / "同名.ofd").write_bytes(practice_document("0002"))
        make_review_zip(sub / "本月.zip")
        make_review_zip(outside / "本月.zip", "其他")
        alias = self.root / "本批入口"
        link_folder(allowed, alias, junction=sys.platform == "win32", test=self)
        rows = desktop_data.scan_batch(alias, True, "", False).rows
        selected = [r for r in rows if r.total in ("3.00", "79.50")]
        self.assertEqual({r.total: r.preview().pages[0] for r in selected}, {"3.00": "测试文档", "79.50": "乙"})
        sub.rename(allowed / "旧目录")
        link_folder(outside, sub, junction=sys.platform == "win32", test=self)
        with patch.object(desktop_data, "read_preview", side_effect=AssertionError("no outside read")):
            for row in selected:
                with self.assertRaises(PermissionError):
                    row.preview()

    def test_explicit_zip_uses_the_scanned_entry_not_its_name_or_row_order(self):
        from ofdkit import _sources
        archive = self.root / "归档.zip"
        make_review_zip(archive)
        original = archive.read_bytes()
        batch = desktop_data.scan_batch(archive, False, "", False)
        rows = {r.total: r for r in batch.rows if r.number}
        self.assertEqual({r.file for r in rows.values()}, {str(Path("归档.zip/甲/同名.ofd"))})
        for amount, ordinal, marker in (("53.00", 3, "甲"), ("79.50", 5, "乙"), ("11.00", 6, "丙")):
            row = rows[amount]
            self.assertEqual(row.archive_ordinal, ordinal)
            with patch.object(_sources, "_read_member", wraps=_sources._read_member) as bounded:
                preview = row.preview()
            self.assertEqual(preview.pages, (marker, marker + "第二页"))
            self.assertIsNone(preview.source)
            self.assertIn(f"包内第 {ordinal} 项", preview.batch_label)
            self.assertEqual(bounded.call_count, 1, "do not read other member payloads")
            self.assertIs(bounded.call_args.args[1], bounded.call_args.args[0].infolist()[ordinal - 1])
        with patch.object(_sources, "MAX_ARCHIVE_MEMBER_SIZE", 10):
            with self.assertRaises(ValueError):
                rows["53.00"].preview()
        with patch.object(_sources, "MAX_ENTRIES", 2):
            with self.assertRaises(ValueError):
                rows["53.00"].preview()
        self.assertEqual(next(r for r in batch.rows if "普通文档" in r.statuses).preview().pages, ("普通材料",))
        broken, = [r for r in batch.rows if "读取失败" in r.statuses]
        self.assertEqual(broken.archive_ordinal, 7)
        self.assertIsNone(broken.local_source)
        self.assertEqual(archive.read_bytes(), original)
        self.assertEqual(list(self.root.iterdir()), [archive])

        sample = desktop_data.scan_invoice_sample("", False)
        self.assertTrue(all(r.local_source is None and r.archive_ordinal is None for r in sample.rows))

    def test_folder_zip_previews_bind_to_the_outer_path_and_the_scanned_entry(self):
        from ofdkit import _sources, batch
        nested = self.root / "另批"
        nested.mkdir()
        first, second = self.root / "本月.ZIP", nested / "本月.ZIP"
        make_review_zip(first)
        make_review_zip(second, "另批")
        (self.root / "单独.ofd").write_bytes(practice_document("002"))
        (self.root / "未完成.zip").write_bytes(first.read_bytes()[:16])
        contents = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        top = desktop_data.scan_batch(self.root, False, "", False)
        self.assertEqual(len(top.rows), 7)
        self.assertNotIn(second, top.sources)
        self.assertEqual(next(r for r in top.rows if r.total == "79.50").preview().pages, ("乙", "乙第二页"))
        with patch.object(_sources, "_read_member", wraps=_sources._read_member) as read:
            scanned = desktop_data.scan_batch(self.root, True, "", False)
            self.assertEqual(read.call_count, 10)  # One payload read per entry, not a second pass for hashes.
        self.assertEqual((len(scanned.rows), scanned.read_failures, scanned.unchecked_zips), (12, 3, 1))
        for archive, prefix in ((first, ""), (second, "另批")):
            rows = [r for r in scanned.rows if r.source_path == archive]
            for amount, ordinal, marker in (("53.00", 3, "甲"), ("79.50", 5, "乙"), ("11.00", 6, "丙")):
                row, = [r for r in rows if r.total == amount]
                self.assertEqual(row.archive_ordinal, ordinal)
                with patch.object(_sources, "_read_member", wraps=_sources._read_member) as read:
                    preview = row.preview()
                    self.assertEqual(read.call_count, 1)
                self.assertEqual(preview.pages, (prefix + marker, prefix + marker + "第二页"))
                self.assertIn(f"包内第 {ordinal} 项", preview.batch_label)
                self.assertIsNone(preview.source)
            self.assertEqual(next(r for r in rows if "普通文档" in r.statuses).preview().pages, ("普通材料",))
        for row in desktop_data.select_batch_rows(scanned.rows, status="读取失败"):
            self.assertIsNone(row.local_source)
            with self.assertRaises(ValueError):
                row.preview()
        entry = next(r for r in scanned.rows if r.total == "79.50")
        for limit in ("MAX_ARCHIVE_MEMBER_SIZE", "MAX_ENTRIES"):
            with patch.object(_sources, limit, 2), self.assertRaises(ValueError):
                entry.preview()
        with patch.object(batch, "MAX_ARCHIVE_MEMBER_SIZE", 2):
            limited = desktop_data.scan_batch(self.root, True, "", False)
            self.assertEqual(limited.read_failures, 11)
            self.assertTrue(all(r.local_source is None for r in limited.rows if "读取失败" in r.statuses))
        self.assertEqual(contents, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_folder_zip_changes_invalidate_only_the_changed_archive(self):
        import os
        from ofdkit import _sources
        first, second = self.root / "本月.zip", self.root / "另批.zip"
        make_review_zip(first)
        make_review_zip(second, "另批")
        real_read = desktop_data.read_invoice_files

        def retime_after_read(*args, **kwargs):
            rows = real_read(*args, **kwargs)
            stamp = first.stat().st_mtime_ns + 2_000_000_000
            os.utime(first, ns=(stamp, stamp))
            return rows

        with patch.object(desktop_data, "read_invoice_files", side_effect=retime_after_read):
            scanned = desktop_data.scan_batch(self.root, False, "", False)
        rows = {r.source_path: r for r in scanned.rows if r.total == "79.50"}
        self.assertIsNone(rows[first].local_source)
        self.assertTrue(rows[first].local_unavailable)
        self.assertEqual(rows[second].preview().pages[0], "另批乙")
        second.rename(self.root / "旧.zip")
        with patch.object(_sources, "_read_member", side_effect=AssertionError("no stale read")):
            with self.assertRaises(OSError):
                rows[second].preview()
            make_review_zip(second, "新批")
            with self.assertRaises(ValueError):
                rows[second].preview()
        refreshed = desktop_data.scan_batch(self.root, False, "", False)
        new = next(r for r in refreshed.rows if r.source_path == second and r.total == "79.50")
        self.assertEqual(new.preview().pages[0], "新批乙")

    def test_zip_must_match_the_scan_handle_and_the_scanned_content(self):
        import os
        from dataclasses import replace
        from ofdkit import _sources
        archive = self.root / "归档.zip"
        make_review_zip(archive)
        real_read = desktop_data.read_invoice_files

        def retime_after_read(*args, **kwargs):
            results = real_read(*args, **kwargs)
            stamp = archive.stat().st_mtime_ns + 2_000_000_000
            os.utime(archive, ns=(stamp, stamp))
            return results

        with patch.object(desktop_data, "read_invoice_files", side_effect=retime_after_read):
            batch = desktop_data.scan_batch(archive, False, "", False)
        self.assertEqual(len(batch.rows), 5)
        self.assertTrue(all(r.local_source is None and r.local_unavailable for r in batch.rows))
        batch = desktop_data.scan_batch(archive, False, "", False)
        row = next(r for r in batch.rows if r.total == "53.00")
        ref = row.local_source
        for change in ({"ordinal": 5}, {"digest": bytes(32)}):
            with self.subTest(change=tuple(change)), self.assertRaises(ValueError):
                replace(ref, member=replace(ref.member, **change)).read()
        replacement = self.root / "新.zip"
        replacement.write_bytes(archive.read_bytes())
        stamp = archive.stat().st_mtime_ns
        os.utime(replacement, ns=(stamp, stamp))
        replacement.replace(archive)
        with patch.object(_sources, "_read_member", side_effect=AssertionError("do not read a replaced zip")):
            with self.assertRaises(ValueError):
                row.preview()
            archive.unlink()
            with self.assertRaises(OSError):
                row.preview()
            archive.mkdir()
            with self.assertRaises(ValueError):
                row.preview()

    def test_explicit_zip_never_uses_a_new_target_outside_the_original_folder(self):
        import sys
        from .test_guard import link_folder
        allowed, other = self.root / "本批", self.root / "其他"
        allowed.mkdir()
        other.mkdir()
        archive = allowed / "选中.zip"
        make_review_zip(archive)
        row = next(r for r in desktop_data.scan_batch(archive, False, "", False).rows if r.total == "53.00")
        allowed.rename(self.root / "原文件夹")
        (other / "选中.zip").write_bytes((self.root / "原文件夹/选中.zip").read_bytes())
        link_folder(other, allowed, junction=sys.platform == "win32", test=self)
        with patch.object(desktop_data, "read_preview", side_effect=AssertionError("no outside read")):
            with self.assertRaises(PermissionError):
                row.preview()

    def test_cancelled_batch_export_replaces_previous_success_without_starting_a_write(self):
        window = desktop._Window.__new__(desktop._Window)
        window.root = desktop.tk.Tcl()
        window.status = desktop.tk.StringVar(window.root)
        window.busy = False
        window._filter_timer = None
        window._options_before_sample = ("", False)
        window.batch = desktop_data.scan_invoice_sample("", False)
        window.filtered_rows = desktop_data.select_batch_rows(window.batch.rows, status="无提醒")
        window._start = unittest.mock.Mock()
        for filtered, title in ((False, "导出全部记录"), (True, "导出筛选结果")):
            with self.subTest(filtered=filtered):
                window._saved(self.root / "旧整批.xlsx")
                with patch.object(desktop.filedialog, "asksaveasfilename", return_value="") as save:
                    window._choose_batch_destination(filtered=filtered)
                self.assertEqual(save.call_args.kwargs["title"], title)
                self.assertEqual(window.status.get(), "已取消保存，未导出。")
                window._start.assert_not_called()

    def test_reader_starts_practice_only_before_a_source_has_been_chosen(self):
        window = desktop._Window.__new__(desktop._Window)
        window.tabs = unittest.mock.Mock()
        window.batch_tab = object()
        window._choose_invoice_sample = unittest.mock.Mock()
        window.busy = True
        window.source = window._options_before_sample = None
        window._open_reader_batch()
        window.tabs.select.assert_not_called()
        window._choose_invoice_sample.assert_not_called()
        window.busy = False
        for source, options in ((self.root, None), (None, ("", False)), (None, None)):
            with self.subTest(source=source, options=options):
                window.source, window._options_before_sample = source, options
                window._open_reader_batch()
                window.tabs.select.assert_called_once_with(window.batch_tab)
                window.tabs.select.reset_mock()
                if source is None and options is None:
                    window._choose_invoice_sample.assert_called_once_with()
                else:
                    window._choose_invoice_sample.assert_not_called()
                window._choose_invoice_sample.reset_mock()

    @unittest.skipIf(desktop.tk is None, "Tk is unavailable")
    def test_leaving_practice_notifies_only_for_changed_options_without_exposing_names(self):
        window = desktop._Window.__new__(desktop._Window)
        root = desktop.tk.Tcl()
        window.status = desktop.tk.StringVar(root)
        window.buyer = desktop.tk.StringVar(root)
        window.exclude_duplicates = desktop.tk.BooleanVar(root)
        window.batch_source = desktop.tk.StringVar(root)
        window._clear_batch = unittest.mock.Mock()
        window._reset_source_filters = unittest.mock.Mock()
        source = self.root / "合成材料.zip"
        with patch.object(desktop, "messagebox") as dialogs:
            for prior, expected in ((None, False), (("", True), False), (("", False), True), (("合成购买方", True), True)):
                with self.subTest(prior=prior):
                    window._scope_notice = ""
                    window.source = None
                    window._options_before_sample = prior
                    window.buyer.set("")
                    window.exclude_duplicates.set(True)
                    window._set_batch_source(source)
                    restored = prior if prior is not None else ("", True)
                    self.assertEqual((window.buyer.get(), window.exclude_duplicates.get()), restored)
                    status = window.status.get()
                    self.assertEqual("恢复练习前" in status, expected)
                    self.assertNotIn(source.name, status)
                    self.assertNotIn("合成购买方", status)
            self.assertEqual(dialogs.mock_calls, [])

    def test_bundled_sample_opens_without_selecting_user_files(self):
        demo = desktop_data.sample_preview()
        self.assertIsNone(demo.source)
        self.assertEqual(len(demo.pages), 3)
        self.assertIn("第一页", demo.pages[0])


class WindowTest(unittest.TestCase):
    def _open_window(self):
        if desktop.tk is None:
            self.skipTest("Tkinter is unavailable")
        try:
            root = desktop.tk.Tk()
        except desktop.tk.TclError as error:
            self.skipTest(f"Tk display is unavailable: {error}")
        root.withdraw()
        self.addCleanup(root.destroy)
        error_box = patch.object(desktop.messagebox, "showerror", side_effect=AssertionError)
        self.addCleanup(error_box.stop)
        error_shown = error_box.start()

        def wait(window):
            deadline = time.monotonic() + 6
            while window.busy and time.monotonic() < deadline:
                root.update()
                time.sleep(0.01)
            root.update()
            self.assertFalse(window.busy, "desktop worker did not finish")
            error_shown.assert_not_called()

        return root, desktop._Window(root), wait

    @isolated_on_macos
    def test_long_scan_displays_throttled_real_counts_without_stale_or_short_scan_updates(self):
        import threading

        root, window, wait = self._open_window()
        statuses = []
        window.status.trace_add("write", lambda *_: statuses.append(window.status.get()))
        original = desktop.scan_batch
        # Deterministic clock and gates; the worker still reads the complete mixed synthetic ZIP.
        now = [100.0]
        marks = {(250, False): 100.8, (500, False): 101.1, (750, False): 101.4, (1000, True): 101.5}
        reached = {k: threading.Event() for k in marks}
        resume = {k: threading.Event() for k in marks}
        queued = []

        def scan(*args, progress, **kwargs):
            def observe(count, summarizing):
                key = count, summarizing
                if key in marks:
                    now[0] = marks[key]
                progress(count, summarizing)
                if key in marks:
                    reached[key].set()
                    if not resume[key].wait(8):
                        raise AssertionError("test did not resume the scan")
            return original(*args, progress=observe, **kwargs)

        def until(condition):
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline and not condition():
                root.update()
                time.sleep(0.005)
            self.assertTrue(condition())

        real_put = window.result_queue.put
        def capture(message):
            if isinstance(message, desktop._ScanNotice):
                queued.append(message)
            real_put(message)

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            archive = folder / "长批.zip"
            progress_zip(archive)
            window.open_path(archive)
            with (patch.object(desktop, "monotonic", side_effect=lambda: now[0]),
                  patch.object(desktop, "scan_batch", side_effect=scan),
                  patch.object(window.result_queue, "put", side_effect=capture)):
                try:
                    window.check_batch.invoke()
                    for key, label in (((250, False), None), ((500, False), "已检查 500 条…"),
                                       ((750, False), "已检查 750 条…"), ((1000, True), "已检查 1000 条，正在汇总…")):
                        until(reached[key].is_set)
                        if label:
                            until(lambda: window.status.get() == label)
                        else:
                            # Allow an actual Tk polling cycle before the one-second threshold.
                            tick = threading.Event()
                            root.after(110, tick.set)
                            until(tick.is_set)
                            self.assertEqual(window.status.get(), "正在检查文件…")
                        resume[key].set()
                    wait(window)
                finally:
                    for event in resume.values():
                        event.set()
            self.assertEqual([n.count for n in queued], [1, 250, 500, 750, 1000])
            expected = ["已检查 500 条…", "已检查 750 条…", "已检查 1000 条，正在汇总…"]
            self.assertEqual([s for s in statuses if s.startswith("已检查")], expected)
            self.assertIn("整批 1000 条，读取失败 1 条", window.status.get())

            short = folder / "短批.zip"
            short.write_bytes(zip_parts({"单条.ofd": practice_document("0002")}))
            empty = folder / "空目录"
            empty.mkdir()
            for source in (short, None, empty):
                statuses.clear()
                window.result_queue.put(queued[-1])  # A delayed notice from the earlier job.
                with patch.object(desktop.messagebox, "showerror") as error:
                    if source is None:
                        window.try_invoice_sample.invoke()
                    else:
                        window.open_path(source)
                        window.check_batch.invoke()
                    wait(window)
                    self.assertEqual(error.called, source == empty)
                self.assertFalse(any(s.startswith("已检查") for s in statuses))
                self.assertIsNone(window._scan_notice)
                if source is None:
                    self.assertIn("样例检查完成", window.status.get())
                elif source == empty:
                    self.assertEqual(window.status.get(), "操作未完成。")
                    self.assertIsNone(window.batch)
                else:
                    self.assertIn("整批 1 条，读取失败 0 条", window.status.get())

    @isolated_on_macos
    def test_reusable_window_search_then_filter_and_export(self):
        root, window, wait = self._open_window()
        with tempfile.TemporaryDirectory() as directory:
            files = Path(directory)
            source = files / "样例.ofd"
            source.write_bytes(OFDBuilder().build([[Text("首页", 10, 20)], [Text("😀 复核测试", 10, 20)]]))
            invoice = OFDBuilder(custom_data={"发票号码": "00000001", "价税合计": "3.00"}).build([[Text("测试文档", 10, 20)]])
            archive = files / "批量.zip"
            archive.write_bytes(zip_parts({"带字段.ofd": invoice, "普通.ofd": source.read_bytes()}))
            window.open_path(source)
            wait(window)
            window.search_query.set("复核测试")
            window.search_button.invoke()
            wait(window)
            window.hit_table.selection_set("0")
            root.update()
            self.assertEqual(window.page_index, 1)
            start, end = window.preview_text.tag_ranges("match")
            self.assertEqual(window.preview_text.get(start, end), "复核测试")
            self.assertEqual(window.recent_files, [source])

            target = files / "某页.md"
            window.export_pages.set("2")
            with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(target)):
                window.save_text.invoke()
            wait(window)
            self.assertIn("## 第 2 页", target.read_text(encoding="utf-8"))

            window.open_path(archive)
            window.check_batch.invoke()
            wait(window)
            self.assertEqual(len(window.batch_table.get_children()), 2)
            window.filter_status.set("普通文档")
            window._apply_filter()
            self.assertEqual(len(window.batch_table.get_children()), 1)
            target = files / "筛选结果.xlsx"
            with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(target)):
                window.export_filtered.invoke()
            wait(window)
            with zipfile.ZipFile(target) as workbook:
                strings = workbook.read("xl/sharedStrings.xml").decode("utf-8")
                self.assertIn("普通.ofd", strings)
                self.assertNotIn("带字段.ofd", strings)

            # The demo starts clean even after a real scan with options and a filter.
            window.buyer.set("原核对条件")
            window.exclude_duplicates.set(True)
            window.try_invoice_sample.invoke()
            wait(window)
            self.assertEqual(len(window.batch_table.get_children()), 3)
            self.assertEqual(window.buyer.get(), "")
            self.assertFalse(window.exclude_duplicates.get())
            self.assertIn("导出全部", window.status.get())
            destination = files / "试用导出.xlsx"
            with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(destination)) as save:
                window.export_all.invoke()
            wait(window)
            self.assertEqual(save.call_args.kwargs["initialfile"], "样例发票汇总")
            self.assertTrue(destination.is_file())
            window.duplicate_toggle.invoke()
            self.assertIsNone(window.batch)
            window.check_batch.invoke()
            wait(window)
            self.assertIn("价税合计 159.00 元", window.batch.review)
            window.open_path(archive)
            self.assertIsNone(window.batch)
            self.assertEqual(window.buyer.get(), "原核对条件")
            self.assertTrue(window.exclude_duplicates.get())
            self.assertEqual(window.source, archive)

    @isolated_on_macos
    def test_selected_batch_original_uses_only_the_selected_file_and_keeps_review_state(self):
        root, window, wait = self._open_window()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            local = {}
            for name, value in (("甲", "53.00"), ("乙", "79.50")):
                sub = folder / name
                sub.mkdir()
                path = sub / "同名.ofd"
                fields = {"发票号码": "0001", "价税合计": value}
                path.write_bytes(OFDBuilder(custom_data=fields).build([[Text(name, 10, 20)], [Text("第2页 " + name, 10, 20)]]))
                local[name] = path
            (folder / "普通.ofd").write_bytes(OFDBuilder().build([[Text("无发票练习", 10, 20)]]))
            (folder / "坏.ofd").write_bytes(b"synthetic invalid document")
            archive = folder / "材料.zip"
            archive.write_bytes(zip_parts({"同名.ofd": practice_document("0099")}))

            window.open_path(local["甲"])
            wait(window)
            self.assertEqual(window._invoice_source, local["甲"])
            window.open_path(folder)
            window.recursive.set(True)
            window.check_batch.invoke()
            wait(window)
            batch = window.batch
            window.filter_status.set("重复号码")
            window._apply_filter()
            window._sort_batch("amount")
            window._sort_batch("amount")
            window.batch_table.selection_set("0")
            root.update()
            self.assertEqual(Path(window.filtered_rows[0].file).parts, ("乙", "同名.ofd"))
            window.open_selected.invoke()
            wait(window)
            self.assertEqual(window.tabs.select(), str(window.reader_tab))
            self.assertEqual(window.preview.pages, ("乙", "第2页 乙"))
            self.assertIn("批次原文（只读）", window.document_name.get())
            window.next_page.invoke()
            self.assertIn("第2页 乙", window.preview_text.get("1.0", "end"))
            self.assertTrue(window.export_current.instate(["disabled"]))
            self.assertTrue(window.save_text.instate(["disabled"]))
            self.assertTrue(window.diagnostic_button.instate(["disabled"]))
            self.assertEqual(window.recent_files, [local["甲"]])
            with patch.object(desktop.filedialog, "asksaveasfilename", side_effect=AssertionError):
                window._shortcut_save(None)
            window.tabs.select(window.batch_tab)
            self.assertIs(window.batch, batch)
            self.assertEqual(window.filter_status.get(), "重复号码")
            self.assertEqual(window.batch_table.selection(), ("0",))

            for mode in ("普通文档", "读取失败"):
                window.filter_status.set(mode)
                window._apply_filter()
                window.batch_table.selection_set("0")
                root.update()
                window.open_selected.invoke()
                wait(window)
                if mode == "普通文档":
                    self.assertEqual(window.preview.pages, ("无发票练习",))
                    window.tabs.select(window.batch_tab)
                else:
                    self.assertEqual(window.tabs.select(), str(window.batch_tab))
                    self.assertIn("未打开所选原文", window.status.get())
                    self.assertIsNone(window.preview)
                    self.assertIsNone(window._invoice_source)
            window.open_path(archive)
            self.assertTrue(window.open_selected.instate(["disabled"]))
            window.try_invoice_sample.invoke()
            wait(window)
            window.batch_table.selection_set("0")
            root.update()
            self.assertTrue(window.open_selected.instate(["disabled"]))
            self.assertIn("仅显示位置", window.row_detail.get("1.0", "end"))

    @isolated_on_macos
    def test_selected_zip_button_opens_only_that_entry_and_returns_to_selection(self):
        root, window, wait = self._open_window()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            archive = folder / "本批.zip"
            make_review_zip(archive)
            with patch.object(desktop.filedialog, "askopenfilename", return_value=str(archive)):
                window.select_zip.invoke()
            window.check_batch.invoke()
            wait(window)
            window.filter_status.set("重复号码")
            window._apply_filter()
            window._sort_batch("amount")
            window._sort_batch("amount")
            window.batch_table.selection_set("0")
            root.update()
            row = window._selected_batch_row()
            self.assertEqual(row.total, "79.50")
            self.assertIn("包内第 5 项", window.row_detail.get("1.0", "end"))
            window.open_selected.invoke()
            wait(window)
            self.assertEqual(window.tabs.select(), str(window.reader_tab))
            self.assertEqual(window.preview.pages, ("乙", "乙第二页"))
            self.assertIn("包内第 5 项", window.document_name.get())
            self.assertTrue(window.export_current.instate(["disabled"]))
            self.assertTrue(window.save_text.instate(["disabled"]))
            self.assertEqual(window.recent_files, [])
            window.tabs.select(window.batch_tab)
            self.assertEqual(window.filter_status.get(), "重复号码")
            self.assertIs(row, window._selected_batch_row())
            archive.rename(folder / "已移动.zip")
            window.open_selected.invoke()
            wait(window)
            self.assertIn("重新检查", window.status.get())
            self.assertEqual(window.tabs.select(), str(window.batch_tab))
            self.assertIsNone(window.preview)
            self.assertIsNone(window._invoice_source)
            window.try_invoice_sample.invoke()
            wait(window)
            window.batch_table.selection_set("0")
            root.update()
            self.assertTrue(window.open_selected.instate(["disabled"]))

    @isolated_on_macos
    def test_folder_zip_button_keeps_filtered_page_and_opens_only_its_entry(self):
        root, window, wait = self._open_window()
        with tempfile.TemporaryDirectory() as directory, patch.object(desktop, "_BATCH_PAGE_SIZE", 1):
            folder = Path(directory)
            nested = folder / "另批"
            nested.mkdir()
            archive = nested / "本月.zip"
            make_review_zip(folder / "本月.zip")
            make_review_zip(archive, "另批")
            with patch.object(desktop.filedialog, "askdirectory", return_value=str(folder)):
                window.select_folder.invoke()
            window.recursive.set(True)
            window.check_batch.invoke()
            wait(window)
            batch = window.batch
            self.assertEqual(len(batch.rows), 10)
            window.filter_query.set("另批")
            window.filter_status.set("重复号码")
            window._sort_batch("amount")
            window.next_batch.invoke()
            window.next_batch.invoke()
            item, = window.batch_table.get_children()
            window.batch_table.selection_set(item)
            root.update()
            row = window._selected_batch_row()
            self.assertEqual((row.source_path, row.total, row.archive_ordinal), (archive, "79.50", 5))
            self.assertIn("包内第 5 项", window.row_detail.get("1.0", "end"))
            window.open_selected.invoke()
            wait(window)
            self.assertEqual(window.tabs.select(), str(window.reader_tab))
            self.assertEqual(window.preview.pages, ("另批乙", "另批乙第二页"))
            self.assertIn("包内第 5 项", window.document_name.get())
            self.assertTrue(window.export_current.instate(["disabled"]))
            self.assertTrue(window.save_text.instate(["disabled"]))
            self.assertEqual(window.recent_files, [])
            window.tabs.select(window.batch_tab)
            self.assertIs(window.batch, batch)
            self.assertEqual((window.filter_query.get(), window.filter_status.get()), ("另批", "重复号码"))
            self.assertEqual((window.sort_column, window.batch_page), ("amount", 2))
            self.assertIs(window._selected_batch_row(), row)
            archive.rename(nested / "已移动.zip")
            window.open_selected.invoke()
            wait(window)
            self.assertIsNone(window.preview)
            self.assertIn("重新检查", window.status.get())
            self.assertIs(window._selected_batch_row(), row)
            self.assertEqual(window.tabs.select(), str(window.batch_tab))

    @isolated_on_macos
    def test_mixed_batch_does_not_show_a_first_file_reference_in_either_order(self):
        from .test_amounts import amounts_ofd
        from .test_batch import invoice_ofd, plain_ofd

        _, window, wait = self._open_window()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for left, right in (("53.00", "79.50"), ("79.50", "53.00")):
                archive = folder / "合成.zip"
                archive.write_bytes(zip_parts({
                    "1.ofd": invoice_ofd("0001", "106.00"), "2.ofd": invoice_ofd("0001", "106.00"),
                    "3.ofd": invoice_ofd("0002", left), "4.ofd": invoice_ofd("0002", right),
                    "5.ofd": invoice_ofd("0003", "0.00"), "6.ofd": amounts_ofd("0003", None, "0.00", "0.00"),
                    "7.ofd": plain_ofd(), "8.ofd": b"unreadable synthetic document",
                }))
                window.open_path(archive)
                window.check_batch.invoke()
                wait(window)
                self.assertEqual(window.batch.count_text, "整批 8 条，读取失败 1 条")
                self.assertIn("价税合计 344.50 元", window.batch.review)
                self.assertIn("2 组同号记录", window.batch.review)
                self.assertIn("1 张缺少", window.batch.review)
                # Export All must use all eight rows even with only the consistent pair visible.
                window.filter_query.set("0001")
                window._apply_filter()
                self.assertEqual(len(window.filtered_rows), 2)
                for button, count, total, reference in ((window.export_all, 8, "344.50", None),
                                                       (window.export_filtered, 2, "212.00", "106.00")):
                    output = folder / f"结果{count}.xlsx"
                    with (
                        patch.object(desktop.messagebox, "askyesno", return_value=True) as notice,
                        patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(output)),
                    ):
                        button.invoke()
                        notice.assert_called_once()
                    wait(window)
                    with zipfile.ZipFile(output) as workbook:
                        ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
                        sheet = ET.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
                        for row, expected in ((count + 2, total), (count + 3, reference)):
                            self.assertEqual(sheet.findtext(f".//s:c[@r='M{row}']/s:v", namespaces=ns), expected)
                        self.assertEqual(sheet.find("s:autoFilter", ns).get("ref"), f"A1:O{count + 1}")
                        strings = workbook.read("xl/sharedStrings.xml").decode()
                        self.assertEqual("2 组同号记录" in strings, count == 8)
                        self.assertEqual("仅排除一致副本" in strings, count == 2)

    @isolated_on_macos
    def test_save_key_uses_batch_filter_scope_not_hidden_rows_or_just_one_page(self):
        from .test_batch import invoice_ofd

        root, window, wait = self._open_window()
        root.deiconify()
        root.update()
        root.focus_force()
        root.update()
        modifier = "Command" if root.tk.call("tk", "windowingsystem") == "aqua" else "Control"
        key = f"<{modifier}-s>"
        self.assertIn("_shortcut_save", root.bind(key))

        with tempfile.TemporaryDirectory() as directory, patch.object(desktop, "_BATCH_PAGE_SIZE", 1):
            folder = Path(directory)
            archive = folder / "合成.zip"
            archive.write_bytes(zip_parts({
                "核对甲.ofd": invoice_ofd("001", "106.00"), "核对乙.ofd": invoice_ofd("002", "53.00"), "坏件.ofd": b"",
            }))
            window.open_path(archive)
            window.check_batch.invoke()
            wait(window)

            def export(name, expected_title, *, all_button=False):
                output = folder / (name + ".xlsx")
                with (
                    patch.object(desktop.messagebox, "askyesno", return_value=True) as incomplete,
                    patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(output)) as dialog,
                ):
                    if all_button:
                        window.export_all.invoke()
                    else:
                        root.event_generate(key)
                    dialog.assert_called_once()
                    if name == "按状态":
                        incomplete.assert_not_called()
                    else:
                        incomplete.assert_called_once()
                    self.assertEqual(dialog.call_args.kwargs["title"], expected_title)
                wait(window)
                values = invoice_sheet_values(output)
                names = [Path(r[14]).name for r in values[1:] if r[14]]
                self.assertEqual("非整批" in values[len(names) + 1][13], len(names) < len(window.batch.rows))
                return names

            all_names = {"核对甲.ofd", "核对乙.ofd", "坏件.ofd"}
            window.only_read_failures.invoke()
            self.assertEqual(export("按状态", "导出筛选结果"), ["坏件.ofd"])
            self.assertEqual(set(export("显式全部", "导出全部记录", all_button=True)), all_names)
            window.clear_filters.invoke()
            window.filter_query.set("  核对  ")
            # Save immediately: flush the pending search, and include page two.
            self.assertEqual(set(export("按关键词", "导出筛选结果")), all_names - {"坏件.ofd"})
            self.assertEqual(len(window.batch_table.get_children()), 1)
            window.filter_query.set("无此记录")
            with patch.object(desktop.filedialog, "asksaveasfilename") as dialog:
                root.event_generate(key)
                dialog.assert_not_called()
            self.assertEqual(window.status.get(), "当前没有可以导出的记录。")
            window.filter_query.set(".ofd")
            self.assertEqual(set(export("全部匹配", "导出筛选结果")), all_names)
            window.filter_query.set("   ")
            self.assertEqual(set(export("无筛选", "导出全部记录")), all_names)

            # Cross-file search has no save action; an independently opened OFD still saves its text.
            window.tabs.select(window.cross_search.tab)
            with patch.object(desktop.filedialog, "asksaveasfilename") as dialog:
                root.event_generate(key)
                dialog.assert_not_called()
            source = folder / "单份.ofd"
            source.write_bytes(OFDBuilder().build([[Text("当前文件文字", 10, 20)]]))
            window.open_path(source)
            wait(window)
            output = folder / "单份.txt"
            with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(output)) as dialog:
                root.event_generate(key)
                self.assertEqual(dialog.call_args.kwargs["title"], "保存 OFD 文字")
            wait(window)
            self.assertEqual(output.read_text(encoding="utf-8"), "当前文件文字")

    @isolated_on_macos
    def test_nested_zip_scope_survives_month_and_export_but_not_a_clean_rescan(self):
        root, window, wait = self._open_window()
        root.geometry("760x570")
        root.deiconify()
        root.update()
        modifier = "Command" if root.tk.call("tk", "windowingsystem") == "aqua" else "Control"

        def shortcut():
            root.focus_force()
            root.update()
            root.event_generate(f"<{modifier}-s>")

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "外层.zip"
            a = dated_document("001", "2026-01-31", "106.00")
            b = dated_document("002", "2026-01-01", "53.00")
            nested = zip_parts({"乙.ofd": b})
            source.write_bytes(zip_parts({"转交.zip": zip_parts({"乙组.zip": nested})}))
            window.open_path(source)
            window.check_batch.invoke()
            wait(window)
            self.assertIn("内层 ZIP 未展开", window.status.get())
            self.assertTrue(window.export_all.instate(["disabled"]))
            self.assertTrue(window.export_filtered.instate(["disabled"]))
            with patch.object(desktop.filedialog, "asksaveasfilename", return_value="") as save:
                shortcut()
                save.assert_not_called()
            self.assertIn("暂无可导出记录", window.status.get())
            # A second layer remains after taking off the first wrapper.
            source.write_bytes(zip_parts({"乙组.zip": nested}))
            window.check_batch.invoke()
            wait(window)
            self.assertIn("内层 ZIP 未展开", window.status.get())
            self.assertFalse(window.batch.rows)
            prior = dated_document("003", "2025-12-31", "79.50")
            source.write_bytes(zip_parts({"甲.ofd": a, "上月.ofd": prior, "乙组.zip": nested}))
            for origin, action, expected in ((source, shortcut, "106.00"), (folder, window.export_all.invoke, "185.50")):
                window.open_path(origin)
                window.check_batch.invoke()
                wait(window)
                self.assertIn("内层 ZIP 未展开", window.status.get())
                window.filter_month.set("2026-01")
                out = folder / "交接.xlsx"
                with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(out)) as save:
                    action()
                    wait(window)
                self.assertIn("不含内层 ZIP", save.call_args.kwargs["title"])
                self.assertIn("不含内层 ZIP", window.status.get())
                self.assertIn("内层 ZIP 未展开", window.batch_count.get())
                total = invoice_sheet_values(out)[-1]
                self.assertEqual(total[12], expected)
                self.assertIn("内层 ZIP 未展开", total[13])
                self.assertEqual("非整批" in total[13], origin == source)
                self.assertEqual(len(window.filtered_rows), 1)
                root.update()
                label = window.count_label
                self.assertTrue(label.winfo_ismapped())
                self.assertGreaterEqual(label.winfo_width(), label.winfo_reqwidth())
                self.assertGreaterEqual(label.winfo_height(), label.winfo_reqheight())
                self.assertLessEqual(label.winfo_rootx() + label.winfo_width(), root.winfo_rootx() + root.winfo_width())
            source.write_bytes(zip_parts({"甲.ofd": a, "查不到月份.ofd": b"", "乙组.zip": nested}))
            window.check_batch.invoke()
            wait(window)
            window.filter_month.set("2026-01")
            with patch.object(window, "_display", wraps=window._display) as shown:
                window.show_filtered_summary.invoke()
                root.update()
            summary = root.grab_current()
            self.assertIsNotNone(summary)
            self.assertEqual(summary.title(), "筛选结果合计")
            text = next(call.args[1] for call in shown.call_args_list if call.args[0] is not window.row_detail)
            self.assertIn("筛选范围外另有读取失败", text)
            summary.destroy()
            root.update()
            out = folder / "部分交接.xlsx"
            with (
                patch.object(desktop.messagebox, "askyesno", return_value=True) as notice,
                patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(out)),
            ):
                shortcut()
                wait(window)
                self.assertIn("内层 ZIP 未展开", notice.call_args.args[1])
            cells = invoice_sheet_values(out)
            self.assertEqual(cells[-1][12], "106.00")
            self.assertIn("另有读取失败", cells[-1][13])
            self.assertNotIn("查不到月份.ofd", str(cells))
            source.write_bytes(zip_parts({"甲.ofd": a, "乙.ofd": b}))
            window.check_batch.invoke()
            wait(window)
            self.assertNotIn("未展开", window.batch_count.get())
            self.assertIn("价税合计 159.00 元", window.batch.review)
            clean = folder / "重新检查.xlsx"
            with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(clean)):
                window.export_all.invoke()
                wait(window)
            self.assertEqual(invoice_sheet_values(clean)[-1][12:14], ["159.00", "空白=无可计入数值"])

    @isolated_on_macos
    def test_filtered_totals_button_uses_current_scope_on_all_pages_without_saving(self):
        root, window, wait = self._open_window()
        root.geometry("760x570")
        root.deiconify()
        window.tabs.select(window.batch_tab)
        window.try_invoice_sample.invoke()
        wait(window)
        button = window.show_filtered_summary
        self.assertIs(window.export_filtered.tk_focusNext(), button)
        self.assertEqual(window.show_summary.cget("text"), "查看整批合计")

        def preview(keyboard=False):
            with patch.object(window, "_display", wraps=window._display) as shown:
                if keyboard:
                    button.focus_force()
                    root.update()
                    button.event_generate("<KeyPress-space>")
                    button.event_generate("<KeyRelease-space>")
                else:
                    button.invoke()
                root.update()
            dialog = root.grab_current()
            self.assertEqual(dialog.title(), "筛选结果合计")
            text = next(call.args[1] for call in shown.call_args_list if call.args[0] is not window.row_detail)
            dialog.focus_force()
            root.update()
            dialog.event_generate("<Escape>")
            root.update()
            self.assertIsNone(root.grab_current())
            return text

        with (patch.object(desktop, "_BATCH_PAGE_SIZE", 1),
              patch.object(desktop.filedialog, "asksaveasfilename", side_effect=AssertionError),
              patch.object(desktop_data, "atomic_output", side_effect=AssertionError),
              patch.object(desktop_data, "read_invoice_files", side_effect=AssertionError)):
            window.filter_status.set("重复号码")
            window._apply_filter()
            window.next_batch.invoke()
            window.batch_table.selection_set("1")
            root.update()
            selected = window._selected_batch_row()
            text = preview(keyboard=True)
            self.assertIn("共 2 条记录", text)
            self.assertIn("价税合计 212.00 元", text)
            self.assertIn("仅供参考：一致副本只算一次，价税合计 106.00 元", text)
            self.assertNotIn("265.00", text)
            self.assertEqual(window.batch_page, 1)
            self.assertIs(window._selected_batch_row(), selected)
            window.filter_status.set("无提醒")
            self.assertIn("价税合计 53.00 元", preview())  # Before the debounce timer.
            window.filter_query.set("空范围")
            self.assertIn("没有匹配的记录", preview())
            self.assertIn("价税合计 265.00 元", window.batch.review)

    @isolated_on_macos
    def test_month_controls_fit_minimum_width_with_native_and_larger_text(self):
        root, window, wait = self._open_window()
        root.deiconify()
        window.tabs.select(window.batch_tab)
        window.try_invoice_sample.invoke()
        wait(window)
        window.month_combo.current(1)
        month = window.month_combo
        self.assertEqual(month.get(), "2026-01")
        font = desktop.font.Font(root=root, font=month.cget("font"))
        actions = (window.check_batch, window.export_all, window.export_filtered,
                   window.show_filtered_summary, window.show_summary, window.copy_source)
        for scale in (1, 1.5):
            with self.subTest(text_scale=scale):
                root.geometry("995x730")
                root.update()
                if scale != 1:
                    # Larger text on actual Tk widgets, not a change to system display scaling.
                    font.configure(size=round(font.actual("size") * scale))
                    for control in (window.filter_combo, month, window.filter_entry):
                        control.configure(font=font)
                    desktop.ttk.Style(root).configure("Larger.TButton", font=font)
                    for control in actions:
                        control.configure(style="Larger.TButton")
                root.geometry("760x570")
                root.update()
                for control in (*actions, window.filter_combo, month, window.only_read_failures,
                                window.filter_entry, window.clear_filters):
                    self.assertTrue(control.winfo_ismapped())
                    self.assertGreaterEqual(control.winfo_width(), control.winfo_reqwidth())
                    self.assertLessEqual(control.winfo_rootx() + control.winfo_width(), root.winfo_rootx() + root.winfo_width())
                for label in ("全部月份", month.get(), "缺失或无效"):
                    self.assertGreater(month.winfo_width(), font.measure(label))

    @isolated_on_macos
    def test_issue_month_shortcut_and_recheck_never_expand_to_other_months(self):
        root, window, wait = self._open_window()
        root.deiconify()
        root.update()
        modifier = "Command" if root.tk.call("tk", "windowingsystem") == "aqua" else "Control"
        key = f"<{modifier}-s>"
        with tempfile.TemporaryDirectory() as directory, patch.object(desktop, "_BATCH_PAGE_SIZE", 1):
            folder = Path(directory)
            archive = folder / "2026-01-汇总.zip"
            archive.write_bytes(zip_parts({
                "甲.ofd": dated_document("001", "2026-01-01", "53.00"),
                "乙.ofd": dated_document("002", "2026-01-31", "159.00"),
                "上月.ofd": dated_document("003", "2025-12-31", "106.00"),
                "下月.ofd": dated_document("004", "2026-02-01", "18.00"),
                "无效.ofd": dated_document("005", "2026-01-32", "8.00"),
                "无日期.ofd": dated_document("006", None, "6.00"),
                "未完成.ofd": b"",
            }))
            window.open_path(archive)
            window.check_batch.invoke()
            wait(window)
            root.focus_force()
            root.update()
            self.assertIn("readonly", window.month_combo.state())

            def save(button=None):
                target = folder / "交接.xlsx"
                with (
                    patch.object(desktop.messagebox, "askyesno", return_value=True),
                    patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(target)) as dialog,
                ):
                    if button is None:
                        root.event_generate(key)
                    else:
                        button.invoke()
                    dialog.assert_called_once()
                wait(window)
                values = invoice_sheet_values(target)
                return [r[12] for r in values[1:] if r[14]], values[-1][12]

            window.month_combo.current(2)
            self.assertEqual(window.filter_month.get(), "2026-01")
            amounts, total = save()
            self.assertCountEqual(amounts, ["159.00", "53.00"])  # Both pages.
            self.assertEqual(total, "212.00")
            self.assertEqual(len(window.batch_table.get_children()), 1)
            self.assertEqual(save(window.export_all)[1], "350.00")
            window.filter_query.set("2026-01")
            window.filter_status.set("无提醒")
            self.assertEqual(save(window.export_filtered)[1], "212.00")
            window.only_read_failures.invoke()
            self.assertEqual(window.filter_month.get(), "全部月份")
            self.assertEqual([r.label for r in window.filtered_rows], ["读取失败"])
            self.assertEqual(window.only_read_failures.cget("text"), "返回原筛选")
            window.only_read_failures.invoke()
            self.assertEqual(window._filter_values(), ("无提醒", "2026-01", "2026-01"))
            self.assertEqual(save()[1], "212.00")
            window.only_read_failures.invoke()
            window.filter_query.set("自定义")
            window._apply_filter()
            self.assertEqual(window.only_read_failures.cget("text"), "只看读取失败")
            window.clear_filters.invoke()
            window.filter_month.set("缺失或无效")
            self.assertEqual(save()[1], "14.00")
            window.clear_filters.invoke()
            self.assertEqual(save()[1], "350.00")
            window.filter_month.set("2026-01")
            window._apply_filter()
            window.batch_table.selection_set("0")
            root.update()
            selected = window._selected_batch_row()
            with patch.object(desktop.filedialog, "askopenfilename", return_value=""):
                window.select_zip.invoke()
            window.open_selected.invoke()
            wait(window)
            window.tabs.select(window.batch_tab)
            self.assertIs(window._selected_batch_row(), selected)
            self.assertEqual(window.filter_month.get(), "2026-01")

            archive.write_bytes(zip_parts({"更新.ofd": dated_document("007", "2026-02-01", "11.00")}))
            window.check_batch.invoke()
            wait(window)
            self.assertEqual(window.month_combo.get(), "2026-01")
            self.assertIn("2026-01", window.batch_count.get())
            self.assertIn("匹配 0 条", window.batch_count.get())
            self.assertEqual(window.filtered_rows, [])
            self.assertIn("disabled", window.export_filtered.state())
            with patch.object(desktop.filedialog, "asksaveasfilename") as dialog:
                root.event_generate(key)
                dialog.assert_not_called()
            self.assertEqual(window.status.get(), "当前没有可以导出的记录。")
            self.assertEqual(save(window.export_all)[1], "11.00")
            window.open_path(folder)
            window.check_batch.invoke()
            wait(window)
            self.assertEqual(window.filter_month.get(), "全部月份")
            self.assertEqual(save()[1], "11.00")
            window.filter_month.set("2026-02")
            window.try_invoice_sample.invoke()
            wait(window)
            self.assertEqual(window.filter_month.get(), "全部月份")
            self.assertEqual(len(window.filtered_rows), 3)

    @isolated_on_macos
    def test_batch_source_switch_drops_only_previous_scope_before_export(self):
        root, window, wait = self._open_window()
        root.deiconify()
        root.update()
        modifier = "Command" if root.tk.call("tk", "windowingsystem") == "aqua" else "Control"

        def doc(number, total):
            fields = {"发票号码": number, "合计金额": total, "合计税额": "0.00", "价税合计": total,
                      "开票日期": "2026-01-02", "购买方名称": "合成购买方"}
            return OFDBuilder(custom_data=fields).build([[Text("普通测试文档", 10, 20)]])

        def choose(folder, name):
            dialog = "askdirectory" if folder else "askopenfilename"
            with patch.object(desktop.filedialog, dialog, return_value=str(name)):
                (window.select_folder if folder else window.select_zip).invoke()

        def scan():
            window.check_batch.invoke()
            wait(window)

        def scope():
            return window.filter_status.get(), window.filter_query.get()

        def options():
            return window.buyer.get(), window.recursive.get(), window.exclude_duplicates.get()

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            folder, archive = base / "第一批", base / "第二批.zip"
            folder.mkdir()
            one = folder / "甲组.ofd"
            one.write_bytes(doc("001", "11.00"))
            (folder / "乙组.ofd").write_bytes(doc("002", "22.00"))
            archive.write_bytes(zip_parts({"甲组.ofd": doc("003", "106.00"), "乙组.ofd": doc("004", "53.00"),
                                           "丙组.ofd": doc("005", "41.00")}))
            window.tabs.select(window.batch_tab)
            window.buyer.set("合成购买方")
            window.recursive.set(True)
            window.exclude_duplicates.set(True)
            checks = options()
            choose(True, folder)
            scan()
            window.filter_status.set("无提醒")
            window.filter_query.set("甲组")
            window._apply_filter()
            window.batch_table.selection_set("0")
            root.update()
            selected = window._selected_batch_row()
            self.assertEqual(selected.number, "001")
            for is_folder in (True, False):
                choose(is_folder, "")
                self.assertIs(window._selected_batch_row(), selected)
            window.open_selected.invoke()
            wait(window)
            window.tabs.select(window.batch_tab)
            self.assertIs(window._selected_batch_row(), selected)
            window.open_path(one)
            wait(window)
            window.recent_menu.invoke(0)
            wait(window)
            window.tabs.select(window.batch_tab)
            self.assertIs(window._selected_batch_row(), selected)
            scan()
            self.assertEqual(scope(), ("无提醒", "甲组"))
            choose(True, folder / ".." / folder.name)
            scan()
            self.assertEqual([row.number for row in window.filtered_rows], ["001"])
            self.assertEqual(scope(), ("无提醒", "甲组"))
            self.assertNotIn("已清除上批筛选", window.status.get())

            # The pending keyword must not reapply after the new source loads.
            window.filter_query.set("甲组")
            choose(False, archive)
            self.assertEqual(scope(), ("全部记录", ""))
            self.assertIsNone(window._filter_timer)
            self.assertIn("已清除上批筛选", window.status.get())
            self.assertIn("disabled", window.export_all.state())
            scan()
            self.assertIn("已清除上批筛选", window.status.get())
            self.assertEqual(options(), checks)
            self.assertEqual(len(window.filtered_rows), 3)
            self.assertIsNone(window._selected_batch_row())
            self.assertIn("价税合计 200.00 元", window.batch.review)
            root.focus_force()
            root.update()
            for action, expected, count, total in (
                (None, "导出全部记录", 3, "200.00"),
                (window.export_filtered, "导出筛选结果", 1, "106.00"),
                (window.export_all, "导出全部记录", 3, "200.00"),
            ):
                output = base / "交接.xlsx"
                with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(output)) as save:
                    if action is None:
                        root.event_generate(f"<{modifier}-s>")
                    else:
                        window.filter_query.set("甲组")
                        window._apply_filter()
                        action.invoke()
                    self.assertEqual(save.call_args.kwargs["title"], expected)
                wait(window)
                rows = invoice_sheet_values(output)
                self.assertEqual((len(rows) - 2, rows[-1][12]), (count, total))
                self.assertEqual("非整批" in rows[-1][13], count == 1)

            choose(True, folder)
            scan()
            self.assertEqual((scope(), len(window.filtered_rows)), (("全部记录", ""), 2))
            window.filter_status.set("有提醒")
            window.try_invoice_sample.invoke()
            wait(window)
            self.assertEqual((scope(), len(window.filtered_rows)), (("全部记录", ""), 3))
            window.filter_status.set("重复号码")
            window.open_path(archive)
            scan()
            self.assertEqual((scope(), len(window.filtered_rows)), (("全部记录", ""), 3))
            self.assertEqual(options(), checks)

    @isolated_on_macos
    def test_line_conflict_survives_native_filter_and_both_export_modes(self):
        _, window, wait = self._open_window()
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "合成.zip"
            allocation_zip(archive)
            window.open_path(archive)
            for strict in (False, True):
                window.exclude_duplicates.set(strict)
                window.check_batch.invoke()
                wait(window)
                self.assertIn("价税合计 318.00 元", window.batch.review)
                self.assertIn("人工核对", window.batch.review)
                window.filter_query.set("保留")
                window._apply_filter()
                self.assertEqual(len(window.filtered_rows), 2)
                for button, total in ((window.export_filtered, "212.00"), (window.export_all, "318.00")):
                    output = Path(directory) / "交接.xlsx"
                    with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(output)):
                        button.invoke()
                    wait(window)
                    rows = invoice_sheet_values(output)
                    self.assertEqual(rows[-2][12], total)
                    self.assertIn("核对", str(rows[-1]))
                    self.assertIsNone(rows[-1][12])
                    self.assertEqual("另册" in str(rows), button == window.export_all)

    @isolated_on_macos
    def test_filtered_export_cannot_reclassify_a_partial_conflicting_group(self):
        from .test_batch import invoice_ofd
        from .test_invoice import DIGITAL_INVOICE_TAG, _values_page

        _, window, wait = self._open_window()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            a = OFDBuilder().build([_values_page()], custom_tag=DIGITAL_INVOICE_TAG)
            b = invoice_ofd("00000000000000000001", "53.00", seller="仅在未选记录出现的测试单位")
            archive = folder / "合成.zip"
            archive.write_bytes(zip_parts({"待核甲.ofd": a, "待核乙.ofd": a, "另册.ofd": b}))
            window.open_path(archive)
            for strict in (False, True):
                window.exclude_duplicates.set(strict)
                window.check_batch.invoke()
                wait(window)
                self.assertIn("价税合计 265.00 元", window.batch.review)
                window.filter_status.set("重复号码")
                window.filter_query.set("待核")
                window._apply_filter()
                self.assertEqual(len(window.filtered_rows), 2)
                output = folder / "核对.xlsx"
                with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(output)):
                    window.export_filtered.invoke()
                wait(window)
                rows = invoice_sheet_values(output)
                self.assertEqual([r[12] for r in rows[1:]], ["106.00", "106.00", "212.00", None])
                self.assertTrue(all("另有同号记录未导出" in r[13] for r in rows[1:3]))
                self.assertIn("核对", str(rows[4]))
                self.assertNotIn("仅排除一致副本", str(rows))
                self.assertEqual(rows[3][0], "全表合计（排除 0 个重复文件）" if strict else "合计")
                with zipfile.ZipFile(output) as book:
                    strings = book.read("xl/sharedStrings.xml").decode()
                    for hidden in ("另册.ofd", "仅在未选记录出现的测试单位"):
                        self.assertNotIn(hidden, strings)
                    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
                    items = ET.fromstring(book.read("xl/worksheets/sheet2.xml")).find(ns + "sheetData")
                    self.assertEqual(len(items), 3, "two selected line items plus the header")

    @isolated_on_macos
    def test_copy_source_button_tracks_the_selected_row_without_opening_it(self):
        root, window, wait = self._open_window()
        with (tempfile.TemporaryDirectory() as directory, patch.object(desktop, "_BATCH_PAGE_SIZE", 1),
              patch.object(root, "clipboard_clear") as clear, patch.object(root, "clipboard_append") as append):
            folder = Path(directory)
            for sub in ("甲", "乙"):
                (folder / sub).mkdir()
                (folder / sub / "本月.zip").write_bytes(zip_parts({
                    "内部/同名.ofd": practice_document("0001"), "内部/坏件.ofd": b"",
                }))
            single = folder / "独立 文件.ofd"
            single.write_bytes(practice_document("0002"))
            window.open_path(folder)
            window.recursive.set(True)
            window.check_batch.invoke()
            self.assertTrue(window.copy_source.instate(["disabled"]))
            wait(window)
            window.only_read_failures.invoke()
            window._sort_batch("file")
            window._sort_batch("file")
            self.assertTrue(window.copy_source.instate(["disabled"]))
            self.assertEqual(len(window.filtered_rows), 2)

            def select_visible():
                item, = window.batch_table.get_children()
                window.batch_table.selection_set(item)
                root.update()

            def copy(path):
                clear.assert_not_called()
                append.assert_not_called()
                self.assertTrue(window.copy_source.instate(["!disabled"]))
                selected = window.batch_table.selection()
                window.copy_source.invoke()
                clear.assert_called_once_with()
                append.assert_called_once_with(str(path.absolute()))
                self.assertEqual(window.batch_table.selection(), selected)
                self.assertEqual(window.tabs.select(), str(window.batch_tab))
                self.assertIn("已复制扫描时", window.status.get())
                self.assertIn("外层 ZIP" if path.suffix == ".zip" else "OFD 文件", window.status.get())
                clear.reset_mock()
                append.reset_mock()

            for index, sub in enumerate(sorted(("甲", "乙"), reverse=True)):
                if index:
                    window.next_batch.invoke()
                    self.assertTrue(window.copy_source.instate(["disabled"]))
                select_visible()
                self.assertTrue(window.open_selected.instate(["disabled"]))
                self.assertIn("坏件.ofd", window.row_detail.get("1.0", "end"))
                copy(folder / sub / "本月.zip")

            window.clear_filters.invoke()
            window.filter_query.set("独立 文件")
            self.assertTrue(window.copy_source.instate(["disabled"]))
            window.copy_source.invoke()  # Do not copy the previous page while the filter is pending.
            window._apply_filter()
            select_visible()
            copy(single)
            selected = window.batch_table.selection()
            for operation in (clear, append):
                operation.side_effect = desktop.tk.TclError("clipboard busy")
                window.copy_source.invoke()
                self.assertIn("未能复制", window.status.get())
                self.assertEqual(window.batch_table.selection(), selected)
                operation.side_effect = None
                clear.reset_mock()
                append.reset_mock()
            copy(single)
            window.filter_query.set("")
            archive = folder / "甲" / "本月.zip"
            window.open_path(archive)
            self.assertTrue(window.copy_source.instate(["disabled"]))
            window.check_batch.invoke()
            wait(window)
            window.filter_query.set("同名")
            window._apply_filter()
            select_visible()
            archive.write_bytes(zip_parts({"其他.ofd": practice_document("0003")}))
            copy(archive)
            self.assertIn("可能已移动或更换", window.status.get())
            window.open_selected.invoke()
            wait(window)
            self.assertIn("未打开", window.status.get())
            self.assertIsNone(window.preview)
            with tempfile.TemporaryDirectory() as transient:
                expired = Path(transient) / "临时.zip"
                expired.write_bytes(b"")
                window.filter_query.set("")
                window.open_path(expired)
                window.check_batch.invoke()
                wait(window)
                select_visible()
            self.assertFalse(expired.exists())
            copy(expired)
            self.assertIn("可能已移动或更换", window.status.get())
            window.try_invoice_sample.invoke()
            wait(window)
            select_visible()
            self.assertTrue(window.copy_source.instate(["disabled"]))
            window.copy_source.invoke()
            clear.assert_not_called()
            append.assert_not_called()

    @isolated_on_macos
    def test_reader_offers_invoice_practice_without_replacing_a_batch(self):
        _, window, wait = self._open_window()
        self.assertEqual(window.tabs.select(), str(window.reader_tab))
        self.assertEqual(window.open_sample.cget("text"), "文字样例")
        self.assertEqual(window.reader_batch.cget("text"), "试用发票样例")
        self.assertTrue(window.reader_batch.winfo_manager())
        self.assertFalse(window.export_current.winfo_manager())
        window.buyer.set("虚构单位")
        window.exclude_duplicates.set(True)
        window.reader_batch.invoke()
        self.assertTrue(window.reader_batch.instate(["disabled"]))
        wait(window)
        self.assertEqual(window.tabs.select(), str(window.batch_tab))
        self.assertEqual(len(window.filtered_rows), 3)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            output = folder / "练习.xlsx"
            with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(output)) as save:
                window.export_all.invoke()
                wait(window)
            self.assertEqual(save.call_args.kwargs["initialfile"], "样例发票汇总")
            values = invoice_sheet_values(output)
            self.assertEqual([values[i][12] for i in (4, 5)], ["265.00", "159.00"])
            window.filter_status.set("无提醒")
            window._apply_filter()
            practice = window.batch
            window.tabs.select(window.reader_tab)
            window.open_sample.invoke()
            wait(window)
            self.assertEqual(len(window.preview.pages), 3)
            self.assertEqual(window.reader_batch.cget("text"), "返回批量复核")
            window.reader_batch.invoke()
            self.assertEqual(window.tabs.select(), str(window.batch_tab))
            self.assertIs(window.batch, practice)
            self.assertEqual(len(window.filtered_rows), 1)

            document = folder / "自选.ofd"
            document.write_bytes(practice_document("000222"))
            window.open_path(folder)
            self.assertEqual(window.buyer.get(), "虚构单位")
            self.assertTrue(window.exclude_duplicates.get())
            window.check_batch.invoke()
            wait(window)
            window.filter_query.set("自选")
            window._apply_filter()
            window.batch_table.selection_set("0")
            selected = window._selected_batch_row()
            self.assertIsNotNone(selected)
            window.tabs.select(window.reader_tab)
            window.reader_batch.invoke()
            self.assertEqual(window.tabs.select(), str(window.batch_tab))
            self.assertEqual(window.source, folder)
            self.assertEqual(window.filter_query.get(), "自选")
            self.assertIs(window._selected_batch_row(), selected)
            window.open_path(document)
            wait(window)
            self.assertTrue(window.export_current.winfo_manager())
            self.assertTrue(window.export_current.instate(["!disabled"]))
            self.assertFalse(window.reader_batch.winfo_manager())

    @isolated_on_macos
    def test_cancelling_export_keeps_the_prior_file_and_filter_then_allows_retry(self):
        _, window, wait = self._open_window()
        window.reader_batch.invoke()
        wait(window)
        batch = window.batch
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            full = folder / "整批.xlsx"
            for status, action, title in (
                ("全部记录", lambda: window._shortcut_save(None), "导出全部记录"),
                ("无提醒", window.export_all.invoke, "导出全部记录"),
                ("无提醒", window.export_filtered.invoke, "导出筛选结果"),
                ("无提醒", lambda: window._shortcut_save(None), "导出筛选结果"),
            ):
                with self.subTest(status=status, title=title):
                    with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(full)):
                        window.export_all.invoke()
                        wait(window)
                    self.assertIn(str(full), window.status.get())
                    original = full.read_bytes()
                    window.filter_status.set(status)
                    with patch.object(desktop.filedialog, "asksaveasfilename", return_value="") as cancel:
                        action()  # Before the filter debounce fires.
                        wait(window)
                    self.assertEqual(cancel.call_args.kwargs["title"], title)
                    self.assertEqual(window.status.get(), "已取消保存，未导出。")
                    self.assertIs(window.batch, batch)
                    self.assertEqual(window.filter_status.get(), status)
                    self.assertEqual(list(folder.iterdir()), [full])
                    self.assertEqual(full.read_bytes(), original)
            self.assertEqual([row.total for row in window.filtered_rows], ["53.00"])
            filtered = folder / "筛选.xlsx"
            with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(filtered)):
                window._shortcut_save(None)
                wait(window)
            self.assertIn(str(filtered), window.status.get())
            self.assertEqual(invoice_sheet_values(filtered)[2][12], "53.00")
            self.assertEqual(invoice_sheet_values(full)[4][12], "265.00")

    @isolated_on_macos
    def test_after_practice_folder_export_keeps_the_same_zip_as_direct_selection(self):
        from .test_batch import invoice_ofd

        _, window, wait = self._open_window()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            package = folder / "下载.zip"
            package.write_bytes(invoice_ofd("002", "53.00"))
            (folder / "另一份.ofd").write_bytes(invoice_ofd("001", "106.00"))
            window.try_invoice_sample.invoke()
            wait(window)
            for source, expected in ((package, "53.00"), (folder, "159.00")):
                pick = "askdirectory" if source == folder else "askopenfilename"
                with patch.object(desktop.filedialog, pick, return_value=str(source)):
                    (window.select_folder if source == folder else window.select_zip).invoke()
                window.check_batch.invoke()
                wait(window)
                report = folder / "汇总.xlsx"
                with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(report)):
                    window.export_all.invoke()
                wait(window)
                rows = invoice_sheet_values(report)
                self.assertEqual(rows[-1][12], expected)
                self.assertEqual([r[12] for r in rows if r[14] == package.name], ["53.00"])

    @isolated_on_macos
    def test_folder_zip_failure_can_be_found_exported_and_rechecked(self):
        root, window, wait = self._open_window()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "其余.ofd").write_bytes(practice_document("001"))
            archive = folder / "未完成.zip"
            complete = zip_parts({"示例.ofd": practice_document("002")})
            archive.write_bytes(complete[:len(complete) // 2])
            window.open_path(folder)
            window.check_batch.invoke()
            wait(window)
            self.assertIn("整批 2 条，读取失败 1 条", window.status.get())
            window.filter_query.set("其余")
            window._apply_filter()
            window.only_read_failures.invoke()
            self.assertEqual(window.only_read_failures.cget("text"), "返回原筛选")
            self.assertEqual(len(window.filtered_rows), 1)
            window.batch_table.selection_set("0")
            root.update()
            detail = window.row_detail.get("1.0", "end")
            self.assertIn(archive.name, detail)
            self.assertIn("无法确认 ZIP 内容", detail)
            self.assertTrue(window.open_selected.instate(["disabled"]))
            report = folder / "问题.xlsx"
            with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(report)):
                window.export_filtered.invoke()
            wait(window)
            header, row, footer = invoice_sheet_values(report)
            self.assertEqual(row[header.index("文件")], archive.name)
            self.assertIsNone(footer[header.index("价税合计")])
            archive.write_bytes(complete)
            window.check_batch.invoke()
            wait(window)
            self.assertIn("整批 2 条，读取失败 0 条", window.status.get())
            self.assertEqual(window.only_read_failures.cget("text"), "返回原筛选")
            self.assertFalse(window.only_read_failures.instate(["disabled"]))
            window.only_read_failures.invoke()
            self.assertEqual(window.filter_query.get(), "其余")
            self.assertEqual([row.number for row in window.filtered_rows], ["001"])
            self.assertTrue(window.only_read_failures.instate(["disabled"]))
            window.clear_filters.invoke()
            window._apply_filter()
            self.assertEqual({r.number for r in window.filtered_rows}, {"001", "002"})

    @isolated_on_macos
    def test_failure_shortcut_uses_all_pages_and_does_not_leak_across_sources(self):
        _, window, wait = self._open_window()
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            mixed = directory / "混合练习.zip"
            mixed.write_bytes(mixed_archive())
            clean = directory / "普通文档.zip"
            doc = OFDBuilder().build([[Text("不是票据", 10, 20)]])
            clean.write_bytes(zip_parts({"普通.ofd": doc}))

            def check(path):
                window.open_path(path)
                self.assertIn("disabled", window.only_read_failures.state())
                self.assertNotIn("整批", window.batch_count.get())
                window.check_batch.invoke()
                wait(window)

            check(mixed)
            original = "整批 251 条，读取失败 1 条"
            self.assertIn(original, window.status.get())
            self.assertIn(original, window.batch_count.get())
            self.assertEqual(len(window.batch_table.get_children()), 250)
            window.next_batch.invoke()
            self.assertIn("251–251", window.batch_count.get())
            self.assertIn(original, window.batch_count.get())
            window.filter_query.set("带字段")
            window._apply_filter()
            self.assertEqual(len(window.filtered_rows), 1)
            self.assertIn(original, window.batch_count.get())
            window.only_read_failures.invoke()
            self.assertEqual(window.filter_query.get(), "")
            self.assertEqual(window.filter_status.get(), "读取失败")
            self.assertEqual(window.batch_page, 0)
            self.assertEqual(len(window.filtered_rows), 1)
            self.assertEqual(Path(window.filtered_rows[0].file).name, "250-空.ofd")

            for button, count in ((window.export_filtered, 1), (window.export_all, 251)):
                target = directory / f"{count}.csv"
                with (
                    patch.object(desktop.messagebox, "askyesno", return_value=True) as notice,
                    patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(target)),
                ):
                    button.invoke()
                    self.assertEqual(notice.call_count, int(count == 251))
                wait(window)
                with target.open(encoding="utf-8-sig", newline="") as stream:
                    rows = list(csv.DictReader(stream))
                self.assertEqual(len(rows), count)
                self.assertTrue(rows[-1]["file"].endswith("250-空.ofd"))
            window.clear_filters.invoke()
            window._apply_filter()
            self.assertEqual(len(window.filtered_rows), 251)
            self.assertEqual(len(window.batch_table.get_children()), 250)

            window.only_read_failures.invoke()
            check(clean)
            self.assertEqual(window.filter_status.get(), "全部记录")
            self.assertEqual(len(window.filtered_rows), 1)
            self.assertIn("整批 1 条，读取失败 0 条", window.batch_count.get())
            self.assertIn("disabled", window.only_read_failures.state())
            check(mixed)
            window.only_read_failures.invoke()
            window.try_invoice_sample.invoke()
            wait(window)
            self.assertEqual(window.batch.count_text, "整批 3 条，读取失败 0 条")
            self.assertIn(window.batch.count_text, window.status.get())
            self.assertIn("disabled", window.only_read_failures.state())
            self.assertEqual(len(window.filtered_rows), 3)
            check(mixed)
            self.assertEqual(len(window.filtered_rows), 251)
            self.assertIn(original, window.batch_count.get())

    @isolated_on_macos
    def test_reader_exports_current_file_only_and_rejects_noninvoices_and_failures(self):
        _, window, wait = self._open_window()
        self.assertIn("disabled", window.export_current.state())
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            files = [directory / "甲.ofd", directory / "乙.ofd"]
            numbers = ["00000001", "00000002"]
            originals = [practice_document(number) for number in numbers]
            for path, content in zip(files, originals):
                path.write_bytes(content)
            window.try_invoice_sample.invoke()
            wait(window)
            prior = window.batch
            window.filter_status.set("读取失败")
            window.filter_query.set("旧筛选")
            window._apply_filter()
            self.assertEqual(window.filtered_rows, [])

            for index, path in enumerate(files):
                window.open_path(path)
                wait(window)
                target = directory / (path.stem + ".xlsx")
                with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(target)) as save:
                    window.export_current.invoke()
                    wait(window)
                self.assertEqual(save.call_args.kwargs["defaultextension"], ".xlsx")
                self.assertEqual(save.call_args.kwargs["initialfile"], path.stem + "-发票数据")
                with zipfile.ZipFile(target) as book:
                    strings = book.read("xl/sharedStrings.xml").decode()
                    self.assertIn(numbers[index], strings)
                    self.assertNotIn(numbers[1 - index], strings)
                    self.assertIn(path.name, strings)
                    self.assertNotIn(files[1 - index].name, strings)
                    self.assertNotIn("练习甲副本", strings)
                previous = target.read_bytes()
                with patch.object(desktop.filedialog, "asksaveasfilename", return_value=""):
                    window.export_current.invoke()
                    wait(window)
                self.assertEqual(window.status.get(), "已取消保存，未导出。")
                self.assertEqual(target.read_bytes(), previous)
                self.assertEqual(path.read_bytes(), originals[index])
                self.assertIs(window.batch, prior)
                self.assertEqual((window.filter_status.get(), window.filter_query.get()), ("读取失败", "旧筛选"))

            ordinary = directory / "说明.ofd"
            ordinary.write_bytes(OFDBuilder().build([[Text("普通文件", 10, 20)]]))
            window.open_path(ordinary)
            wait(window)
            with patch.object(desktop.filedialog, "asksaveasfilename") as save:
                with patch.object(desktop.messagebox, "showinfo") as info:
                    window.export_current.invoke()
                    wait(window)
                    info.assert_called_once()
                    self.assertIn("未提取到发票数据", window.status.get())
                # A file that changed after a successful preview cannot export stale data.
                ordinary.write_bytes(b"")
                with patch.object(desktop.messagebox, "showerror") as error:
                    window.export_current.invoke()
                    wait(window)
                    self.assertIn("读取失败", window.status.get())
                    window.open_path(ordinary)
                    wait(window)
                    self.assertEqual(error.call_count, 2)
                    self.assertIn("disabled", window.export_current.state())
                window.open_sample.invoke()
                wait(window)
                self.assertIn("disabled", window.export_current.state())
                self.assertEqual(len(window.preview.pages), 3)
                save.assert_not_called()
