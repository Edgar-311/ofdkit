"""Review reports compare extracted data without modifying the source documents."""

import argparse
import csv
import datetime as dt
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from ofdkit._guard import PathGuard
from ofdkit.batch import NO_INVOICE, InvoiceFile
from ofdkit.export_output import OutputPathError
from ofdkit.invoice import Invoice, LineItem, Party
from ofdkit.review import ReviewFilters, read_review, register_commands, review_invoices, write_review_csv, write_review_xlsx

from .ofdbuilder import OFDBuilder, Text, zip_parts


def invoice_file(number="00000000000000000101", **fields):
    values = {
        "invoice_number": number,
        "issue_date": "2026-04-05",
        "buyer": Party("合成购买方（测试）", "TEST000000000001"),
        "seller": Party("合成销售方"),
        "amount_without_tax": "100.00",
        "tax_amount": "6.00",
        "total_amount": "106.00",
    }
    return InvoiceFile("原始资料.ofd", Invoice(**(values | fields)))


def document_bytes():
    return OFDBuilder(custom_data={"发票号码": "00000000000000000101", "合计金额": "10.00", "合计税额": "0.50",
                                   "价税合计": "11.00", "开票日期": "2026-04-05"}).build([[Text("普通测试文档", 20, 30)]])


class ConsistencyTest(unittest.TestCase):
    def test_checks_invoice_and_line_arithmetic_separately(self):
        row = invoice_file(total_amount="107.00", items=[LineItem(amount="100.00", tax_amount="7.00")])
        review = review_invoices([row])
        issues = [finding.to_dict() for finding in review.rows[0].findings]
        self.assertEqual(issues, [
            {"code": "total_mismatch", "field": "total_amount", "observed": "107.00", "expected": "106.00"},
            {"code": "line_tax_mismatch", "field": "tax_amount", "observed": "6.00", "expected": "7.00"},
        ])

    def test_rounding_boundary_and_negative_lines(self):
        items = [LineItem(amount="110.00", tax_amount="6.10"), LineItem(amount="-10.01", tax_amount="-0.10")]
        row = invoice_file(total_amount="105.99", items=items)
        self.assertEqual(review_invoices([row]).rows[0].findings, ())

    def test_zero_and_missing_invalid_amounts_are_distinct(self):
        row = invoice_file(number=None, issue_date="2026-02-31", amount_without_tax="0.00", tax_amount=None,
                           total_amount="不可读取", items=[LineItem(amount="0.00")])
        codes = [finding.code for finding in review_invoices([row]).rows[0].findings]
        self.assertEqual(codes, ["number_missing", "date_invalid", "amount_missing", "amount_invalid", "line_tax_incomplete"])

    def test_partial_item_sum_is_not_compared_as_if_complete(self):
        row = invoice_file(items=[LineItem(amount="70.00", tax_amount="5.00"), LineItem(amount=None, tax_amount="1.00")])
        (issue,) = review_invoices([row]).rows[0].findings
        self.assertEqual((issue.code, issue.count), ("line_amount_incomplete", 1))

    def test_arithmetic_preserves_large_exact_amounts(self):
        amount = "1000000000000000000000000000000000.00"
        row = invoice_file(amount_without_tax=amount, tax_amount="0.01", total_amount=amount[:-2] + "03")
        (issue,) = review_invoices([row]).rows[0].findings
        self.assertEqual(issue.expected, amount[:-2] + "01")

    def test_duplicate_comparison_is_done_before_filters(self):
        rows = [invoice_file(), invoice_file(issue_date="2026-06-01", total_amount="107.00")]
        report = review_invoices(rows, filters=ReviewFilters(to_date=dt.date(2026, 4, 5)))
        self.assertEqual(report.counts(), {"scanned": 2, "selected": 1, "invoices": 1, "with_issues": 1,
                                           "by_issue": {"duplicate_conflict": 1}})
        self.assertEqual([f.field for f in report.rows[0].findings], ["total_amount", "issue_date"])

    def test_duplicate_match_incomplete_and_distinct_old_invoice_codes(self):
        complete = [invoice_file(invoice_code="01"), invoice_file(invoice_code="01", total_amount="106.0")]
        incomplete = [invoice_file(invoice_code="02"), invoice_file(invoice_code="02", total_amount=None)]
        standalone = invoice_file(invoice_code="03")
        review = review_invoices([*complete, *incomplete, standalone])
        self.assertEqual([r.findings[-1].code if r.findings else None for r in review.rows],
                         ["duplicate_match", "duplicate_match", "duplicate_incomplete", "duplicate_incomplete", None])

    def test_buyer_expected_check_and_filters_have_separate_purposes(self):
        first = invoice_file(number="1")
        second = invoice_file(number="2", buyer=Party("其他买方"))
        third = InvoiceFile("不是发票.ofd", error=NO_INVOICE)
        filters = ReviewFilters(buyer="购买方( 测试 )", seller="合成销售", from_date=dt.date(2026, 4, 5),
                                to_date=dt.date(2026, 4, 5), issues=("buyer_mismatch", "amount_missing"), only_issues=True)
        report = review_invoices([first, second, third], filters=filters, expected_buyers=("需要的购买方",))
        (row,) = report.rows
        self.assertEqual((row.number, row.findings[0].code), (1, "buyer_mismatch"))
        self.assertEqual(first.buyer_mismatch, [])
        self.assertNotIn("line_items", row.to_dict(include_items=False))

    def test_plain_and_unreadable_files_are_kept_as_distinct_findings(self):
        results = [InvoiceFile("普通文档.ofd", error=NO_INVOICE), InvoiceFile("无法读取.ofd", error="bad archive")]
        counts = review_invoices(results, filters=ReviewFilters(only_issues=True)).counts()
        self.assertEqual(counts["by_issue"], {"not_invoice": 1, "unreadable": 1})

    def test_csv_preserves_quoted_fields_and_protects_spreadsheet_cells(self):
        row = invoice_file(buyer=Party("=公司名称"), amount_without_tax="-100.00")
        row.file = '含"引号",资料.ofd'
        stream = io.StringIO(newline="")
        write_review_csv(review_invoices([row]), stream)
        (data,) = list(csv.DictReader(io.StringIO(stream.getvalue())))
        self.assertEqual(data["file"], row.file)
        self.assertEqual(data["buyer_name"], "'=公司名称")
        self.assertEqual(data["amount_without_tax"], "-100.00")
        self.assertEqual(json.loads(data["issue_details"])[0]["code"], "total_mismatch")


class ReviewIOTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup((folder := tempfile.TemporaryDirectory()).cleanup)
        self.root = Path(folder.name)
        self.archive = self.root / "批次.zip"
        self.archive.write_bytes(zip_parts({"aa.ofd": document_bytes(), "bb.ofd": document_bytes()}))

    def test_archive_limit_is_visible_and_originals_are_unchanged(self):
        original = self.archive.read_bytes()
        report = read_review(self.archive, limit=1, guard=PathGuard(self.root))
        self.assertTrue(report.truncated)
        (row,) = report.rows
        self.assertTrue(row.result.file.endswith(str(Path("批次.zip") / "aa.ofd")))
        self.assertEqual(report.to_dict(include_rows=False)["skipped_outside_root"], 0)
        self.assertNotIn("rows", report.to_dict(include_rows=False))
        self.assertEqual(self.archive.read_bytes(), original)

    def execute(self, *argv):
        parser = argparse.ArgumentParser()
        commands = register_commands(parser.add_subparsers(dest="command"))
        args = parser.parse_args(["review", str(self.archive), *argv])
        return commands[args.command](args)

    def test_cli_json_filters_and_writes_metadata_without_bom(self):
        target = self.root / "检查.json"
        self.assertEqual(self.execute("--from", "2026-04-05", "--to", "2026-04-05", "--issue", "total_mismatch",
                                      "-o", str(target)), 0)
        output = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(output["summary"]["selected"], 2)
        self.assertEqual(output["schema_version"], 1)
        self.assertEqual(output["rows"][0]["invoice_number"], "00000000000000000101")

    def test_invalid_date_or_format_does_not_replace_output(self):
        target = self.root / "已有.json"
        target.write_text("keep", encoding="utf-8")
        self.assertEqual(self.execute("--from", "2026-02-30", "-o", str(target)), 2)
        self.assertEqual(self.execute("--format", "csv", "-o", str(target)), 2)
        self.assertEqual(target.read_text(encoding="utf-8"), "keep")

    def test_cli_refuses_to_overwrite_source_archive(self):
        before = self.archive.read_bytes()
        with self.assertRaises(OutputPathError):
            self.execute("-o", str(self.archive))
        self.assertEqual(self.archive.read_bytes(), before)

    def test_xlsx_contains_four_sheets_and_retains_stable_row_numbers(self):
        row = invoice_file(total_amount="107.00", items=[LineItem(name="测试条目", amount="100.00", tax_amount="6.00")])
        report = review_invoices([invoice_file(number="1"), row], filters=ReviewFilters(only_issues=True))
        output = io.BytesIO()
        write_review_xlsx(report, output)
        with zipfile.ZipFile(output) as workbook:
            self.assertIsNone(workbook.testzip())
            xml = workbook.read("xl/workbook.xml").decode("utf-8")
            for name in ("概览", "核对清单", "文件", "明细"):
                self.assertIn(f'name="{name}"', xml)
            for number in (2, 3, 4):
                xml = workbook.read(f"xl/worksheets/sheet{number}.xml").decode("utf-8")
                self.assertRegex(xml, r'<c r="A2" s="\d+"><v>2</v></c>')
