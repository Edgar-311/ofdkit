"""Reading many files: folders, ZIP archives, duplicates and totals."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ofdkit
from ofdkit import batch
from ofdkit.batch import (
    EMPTY_ARCHIVE,
    NO_INVOICE,
    InvoiceFile,
    buyer_mismatch,
    check_buyer,
    find_ofd_files,
    item_names,
    problems,
    summary,
)
from ofdkit.invoice import Invoice, LineItem, Party

from .ofdbuilder import OFDBuilder, Text, zip_parts


def invoice_ofd(number, total, code=None, seller="测试单位乙"):
    data = {"发票号码": number, "价税合计": total, "合计金额": total, "合计税额": "0.00", "销售方名称": seller}
    if code:
        data["发票代码"] = code
    return OFDBuilder(custom_data=data).build([[Text("测试样例", 20, 30)]])


def plain_ofd():
    return OFDBuilder().build([[Text("普通文档", 20, 30)]])


def allocated_document(first="60.00", first_tax="3.60", second="40.00", second_tax="2.40"):
    """Plain document with the same top-level amounts but adjustable line allocations."""
    def line(name, amount, tax):
        return f"<GoodsInfo><Item>{name}</Item><Amount>{amount}</Amount><TaxAmount>{tax}</TaxAmount></GoodsInfo>"

    tag = ("<root><InvoiceNo>00007</InvoiceNo><IssueDate>2026-03-21</IssueDate>"
           "<TaxExclusiveTotalAmount>100.00</TaxExclusiveTotalAmount><TaxTotalAmount>6.00</TaxTotalAmount>"
           "<TaxInclusiveTotalAmount>106.00</TaxInclusiveTotalAmount><GoodsInfos>"
           + line("服务甲", first, first_tax) + line("服务乙", second, second_tax) + "</GoodsInfos></root>")
    return OFDBuilder().build([[Text("普通测试文档", 20, 30)]], custom_tag=tag)


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def archive(self, name, entries, gbk_names=False):
        path = self.root / name
        path.write_bytes(zip_parts(entries, gbk_names=gbk_names))
        return path

    def test_ofd_files_inside_an_archive_are_read(self):
        archive = self.archive(
            "下载.zip",
            {
                "b.ofd": invoice_ofd("00000002", "2.00"),
                "子目录/发票.OFD": invoice_ofd("00000001", "1.00"),
                "说明.txt": b"not an ofd",
                "a.ofd": plain_ofd(),
            },
        )
        results = ofdkit.read_invoices(archive)
        self.assertEqual(
            [result.file for result in results],
            [str(archive / "a.ofd"), str(archive / "b.ofd"), str(archive / "子目录" / "发票.OFD")],
        )
        self.assertEqual(results[0].error, NO_INVOICE)
        self.assertEqual([r.invoice.invoice_number for r in results[1:]], ["00000002", "00000001"])

    def test_gbk_names_in_an_archive(self):
        archive = self.archive("gbk.zip", {"发票一.ofd": invoice_ofd("00000003", "3.00")}, gbk_names=True)
        (result,) = ofdkit.read_invoices(archive)
        self.assertEqual(result.file, str(archive / "发票一.ofd"))

    def test_folders_include_archives_that_hold_ofd_files(self):
        self.archive("invoices.zip", {"1.ofd": invoice_ofd("00000001", "1.00")})
        self.archive("other.zip", {"readme.txt": b"nothing here"})
        (self.root / "2.ofd").write_bytes(invoice_ofd("00000002", "2.00"))
        files, missing = find_ofd_files([self.root])
        self.assertEqual([path.name for path in files], ["2.ofd", "invoices.zip"])
        self.assertEqual(missing, [])
        self.assertEqual(len(ofdkit.read_invoices(self.root)), 2)

    def test_archive_given_directly_without_ofd_files(self):
        archive = self.archive("other.zip", {"readme.txt": b"nothing here"})
        (result,) = ofdkit.read_invoices(archive)
        self.assertEqual((result.file, result.error), (str(archive), EMPTY_ARCHIVE))
        self.assertEqual(problems(result), ["压缩包里没有 OFD 文件"])

    def test_ofd_file_named_zip_is_read_as_ofd(self):
        path = self.root / "invoice.zip"
        path.write_bytes(invoice_ofd("00000009", "9.00"))
        (result,) = ofdkit.read_invoices(path)
        self.assertEqual((result.file, result.invoice.invoice_number), (str(path), "00000009"))

    def test_oversized_entries_are_skipped(self):
        archive = self.archive("big.zip", {"1.ofd": invoice_ofd("00000001", "1.00")})
        with mock.patch.object(batch, "MAX_ARCHIVE_MEMBER_SIZE", 10):
            (result,) = ofdkit.read_invoices(archive)
        self.assertIn("too large", result.error)

    def test_limit_stops_inside_an_archive(self):
        entries = {f"{n}.ofd": invoice_ofd(f"0000000{n}", "1.00") for n in range(5)}
        archive = self.archive("many.zip", entries)
        results = batch.read_invoice_files([archive], limit=3)
        self.assertEqual(len(results), 3)

    def test_missing_path(self):
        with self.assertRaises(FileNotFoundError):
            ofdkit.read_invoices([self.root / "missing"])


class DuplicateTest(unittest.TestCase):
    def read(self, *datas):
        with tempfile.TemporaryDirectory() as directory:
            paths = []
            for index, data in enumerate(datas):
                path = Path(directory) / f"{index}.ofd"
                path.write_bytes(data)
                paths.append(path)
            return batch.read_invoice_files(paths)

    def test_same_number_is_a_duplicate(self):
        results = self.read(invoice_ofd("00000001", "10.00"), invoice_ofd("00000001", "10.00"), invoice_ofd("00000002", "5.00"))
        self.assertEqual([r.duplicate for r in results], [True, True, False])
        totals = summary(results)
        self.assertEqual((totals["duplicates"], totals["total_amount_sum"]), (1, "25.00"))
        self.assertEqual(totals["total_amount_sum_without_duplicates"], "15.00")
        self.assertIn("duplicate invoice number", batch.invoice_row(results[0])["warnings"])
        self.assertEqual(problems(results[0]), ["发票号码重复"])

    def test_older_invoices_need_the_same_code_too(self):
        results = self.read(
            invoice_ofd("00000001", "1.00", code="000000000001"), invoice_ofd("00000001", "1.00", code="000000000002")
        )
        self.assertEqual([r.duplicate for r in results], [False, False])
        self.assertEqual(summary(results)["duplicates"], 0)

    def test_summary_accepts_rows(self):
        results = self.read(invoice_ofd("00000001", "10.00"), plain_ofd())
        rows = [batch.invoice_row(result) for result in results]
        self.assertEqual(summary(rows), summary(results))
        self.assertEqual(summary(rows)["without_invoice_data"], 1)

    def test_opt_in_excludes_matching_amounts_only_from_the_sums(self):
        results = self.read(
            invoice_ofd("00000001", "10.00"),
            invoice_ofd("00000001", "10.0"),
            invoice_ofd("00000002", "5.00"),
        )
        rows = [batch.invoice_row(result) for result in results]
        self.assertEqual(summary(results)["total_amount_sum"], "25.00")
        totals = summary(results, exclude_duplicates=True)
        self.assertEqual((totals["files"], totals["invoices"], totals["duplicates"]), (3, 3, 1))
        self.assertEqual((totals["duplicates_excluded"], totals["duplicate_review_groups"]), (1, 0))
        self.assertEqual(totals["amount_without_tax_sum"], "15.00")
        self.assertEqual(totals["tax_amount_sum"], "0.00")
        self.assertEqual(totals["total_amount_sum"], "15.00")
        self.assertEqual(totals["total_amount_sum_without_duplicates"], "15.00")
        self.assertEqual(totals, summary(rows, exclude_duplicates=True))
        self.assertEqual(rows, [batch.invoice_row(result) for result in results])

    def test_report_line_allocations_agree_with_review_but_keep_flat_summary_compatible(self):
        from ofdkit.review import review_invoices

        a = allocated_document()
        for b, conflict in (
            (allocated_document("70", "4.20", "30", "1.80"), True),
            (allocated_document("60", "3.00", "40", "3.00"), True),
            (allocated_document("60", "3.6", "40.0", "2.4"), False),
        ):
            for results in (self.read(a, b), self.read(b, a)):
                for row in review_invoices(results).rows:
                    self.assertEqual([(f.code, f.field) for f in row.findings],
                                     [("duplicate_conflict", "line_items") if conflict else ("duplicate_match", None)])
                for strict in (False, True):
                    totals = batch.report_totals(results, exclude_duplicates=strict)
                    self.assertEqual(totals["duplicate_review_groups"], int(conflict))
                    self.assertEqual(totals["total_amount_sum"], "106.00" if strict and not conflict else "212.00")
                    flat = [batch.invoice_row(result) for result in results]
                    machine = summary(results, exclude_duplicates=strict)
                    self.assertEqual(machine, summary(flat, exclude_duplicates=strict))
                    self.assertEqual(machine["total_amount_sum"], "106.00" if strict else "212.00")

    def test_report_line_completeness_labels_and_original_order(self):
        def verdict(left, right):
            records = [InvoiceFile(str(n), Invoice(invoice_number="01", amount_without_tax="100",
                                                   tax_amount="0", total_amount="100", items=items))
                       for n, items in enumerate((left, right))]
            return batch.report_totals(records, exclude_duplicates=True)["duplicates_excluded"]

        def line(tax=None, rate=None, amount="100"):
            return LineItem(name="服务", amount=amount, tax_amount=tax, tax_rate=rate)

        self.assertEqual(verdict([], []), 1)
        self.assertEqual(verdict([], [line("0")]), 0)
        self.assertEqual(verdict([line("0")], [line("0.00")]), 1)
        for item in (line(), line("***"), line("无法识别"), line("0", amount=None),
                     line("无法识别", "免税"), line("免税", "不征税")):
            self.assertEqual(verdict([item], [item]), 0)
        for item in (line("免税"), line(None, "免税"), line("***", "不征税")):
            self.assertEqual(verdict([item], [item]), 1)
            self.assertEqual(verdict([item], [line("0")]), 0)
        self.assertEqual(verdict([line("免税")], [line("不征税")]), 0)
        self.assertEqual(verdict([line("免税")], [line(None, "免税")]), 0)
        marked = [line("免税", amount="50"), line("不征税", amount="50")]
        self.assertEqual(verdict(marked, marked[::-1]), 0)
        # Same distinct names, row count, totals and set of lines; review compares in source order.
        lines = [line("0", amount="110"), line("0", amount="-10")]
        self.assertEqual(verdict(lines, lines), 1)
        self.assertEqual(verdict(lines, lines[::-1]), 0)

    def test_opt_in_preserves_entire_groups_needing_review(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            incomplete = OFDBuilder(custom_data={"发票号码": "00000003", "价税合计": "4.00"}).build(
                [[Text("普通文档", 20, 30)]]
            )
            docs = [
                invoice_ofd("00000001", "10.00"),
                invoice_ofd("00000001", "10.00"),
                invoice_ofd("00000001", "11.00"),
                invoice_ofd("00000002", "5.00"),
                invoice_ofd("00000002", "5.00", seller="测试单位丙"),
                incomplete,
                incomplete,
            ]
            paths = []
            for index, data in enumerate(docs):
                path = root / f"{index}.ofd"
                path.write_bytes(data)
                paths.append(path)
            totals = summary(batch.read_invoice_files(paths), exclude_duplicates=True)
        self.assertEqual((totals["duplicates_excluded"], totals["duplicate_review_groups"]), (0, 3))
        self.assertEqual(totals["total_amount_sum"], "49.00")
        self.assertEqual(totals["not_summed"]["amount_without_tax"], {"missing": 2, "invalid": 0})


class TextTest(unittest.TestCase):
    def test_item_names(self):
        invoice = Invoice(items=[LineItem(name="*甲*一"), LineItem(name="*甲*一"), LineItem(name="*乙*二"), LineItem()])
        self.assertEqual(item_names(invoice), "*甲*一；*乙*二")
        self.assertEqual(item_names(invoice, limit=1), "*甲*一等")
        self.assertEqual(item_names(Invoice()), "")

    def test_problems_in_chinese(self):
        invoice = Invoice(
            amount_without_tax="1.00",
            tax_amount="0.10",
            total_amount="1.20",
            warnings=["amount_without_tax + tax_amount != total_amount (1.00 + 0.10 != 1.20)", "其他"],
        )
        self.assertEqual(
            problems(InvoiceFile("a.ofd", invoice=invoice)), ["金额 + 税额 ≠ 价税合计（1.00 + 0.10 ≠ 1.20）", "其他"]
        )
        broken = InvoiceFile("b.ofd", error="not an OFD file (not a ZIP container): bad")
        self.assertTrue(problems(broken)[0].startswith("读不出来：不是 OFD 文件"))
        self.assertEqual(problems(InvoiceFile("c.ofd", error="missing part: x")), ["读不出来：missing part: x"])

    def test_read_invoices_accepts_paths_and_strings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "a.ofd"
            path.write_bytes(invoice_ofd("00000001", "1.00"))
            self.assertEqual(len(ofdkit.read_invoices(str(path))), 1)
            self.assertEqual(len(ofdkit.read_invoices([path, path])), 2)


# Complete amounts, so that the only problems left are the ones a test is about.
AMOUNTS = {"amount_without_tax": "1.00", "tax_amount": "0.10", "total_amount": "1.10"}


class BuyerTest(unittest.TestCase):
    invoice = Invoice(buyer=Party(name="测试单位（甲）", tax_id="91000000TEST00001X"), **AMOUNTS)

    def test_names_and_tax_ids(self):
        self.assertEqual(buyer_mismatch(self.invoice, ["测试单位(甲)", " 91000000test00001x "]), [])
        self.assertEqual(buyer_mismatch(self.invoice, ["测试单位乙"]), ["测试单位乙"])
        self.assertEqual(buyer_mismatch(self.invoice, ["91000000TEST00002X"]), ["91000000TEST00002X"])
        self.assertEqual(buyer_mismatch(Invoice(), ["测试单位甲"]), ["测试单位甲"])
        self.assertEqual(buyer_mismatch(self.invoice, ["", "  "]), [])

    def test_check_buyer_marks_results(self):
        results = [
            InvoiceFile("a.ofd", invoice=self.invoice),
            InvoiceFile("b.ofd", invoice=Invoice(buyer=Party(name="个人"), **AMOUNTS)),
            InvoiceFile("c.ofd", error=NO_INVOICE),
        ]
        check_buyer(results, ["测试单位（甲）"])
        self.assertEqual([r.buyer_mismatch for r in results], [[], ["测试单位（甲）"], []])
        self.assertEqual(problems(results[1]), ["购买方不是 测试单位（甲）（发票上是 个人）"])
        self.assertIn("buyer is not 测试单位（甲）", batch.invoice_row(results[1])["warnings"])
        self.assertEqual(summary(results)["buyer_mismatches"], 1)

    def test_tax_id_problem_text(self):
        result = InvoiceFile("a.ofd", invoice=Invoice(**AMOUNTS), buyer_mismatch=["91000000TEST00002X"])
        self.assertEqual(problems(result), ["购买方税号不是 91000000TEST00002X（发票上是 空的）"])

    def test_read_invoices_with_buyer(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "a.ofd"
            path.write_bytes(invoice_ofd("00000001", "1.00"))
            (result,) = ofdkit.read_invoices(path, buyer=["测试单位甲"])
        self.assertEqual(result.buyer_mismatch, ["测试单位甲"])


if __name__ == "__main__":
    unittest.main()
