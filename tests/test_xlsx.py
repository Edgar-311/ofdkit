"""The Excel workbook written by ``ofdkit batch -o 汇总.xlsx``."""

import io
import unittest
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import replace

from ofdkit.batch import InvoiceFile
from ofdkit.invoice import Invoice, LineItem, Party
from ofdkit.xlsx import write_invoices_xlsx

try:
    import openpyxl
except ImportError:  # only used to check that the workbook reads back; not a dependency
    openpyxl = None

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
LONG_NUMBER = "00000000000000000001"  # 20 digits: Excel turns this into 1 when it is a number


def results():
    invoice = Invoice(
        invoice_number=LONG_NUMBER,
        invoice_code="000000000001",
        invoice_type="电子发票（普通发票）",
        issue_date="2026-01-02",
        seller=Party(name="测试单位乙", tax_id="TESTSELLER0002"),
        buyer=Party(name="测试单位甲"),
        amount_without_tax="100.00",
        tax_amount="6.00",
        total_amount="106.00",
        items=[LineItem(name="*测试*服务", quantity="2", unit_price="50", amount="100.00", tax_rate="6%", tax_amount="6.00")],
    )
    copy = Invoice(invoice_number=LONG_NUMBER, invoice_code="000000000001", issue_date="2026年1月", total_amount="106.00")
    return [
        InvoiceFile("a.ofd", invoice=invoice, duplicate=True),
        InvoiceFile("b.ofd", invoice=copy, duplicate=True),
        InvoiceFile("c.ofd", error="no invoice data"),
        InvoiceFile("d.ofd", error="not an OFD file (not a ZIP container): bad"),
    ]


class WorkbookXmlTest(unittest.TestCase):
    """Checks on the raw parts, so the test runs without any third-party package."""

    def setUp(self):
        self.load_workbook(results())

    def load_workbook(self, source, *, exclude_duplicates=False):
        buffer = io.BytesIO()
        write_invoices_xlsx(source, buffer, exclude_duplicates=exclude_duplicates)
        self.archive = zipfile.ZipFile(io.BytesIO(buffer.getvalue()))
        self.addCleanup(self.archive.close)
        self.strings = [
            "".join(t.text or "" for t in si.iter(f"{{{NS['m']}}}t"))
            for si in ET.fromstring(self.archive.read("xl/sharedStrings.xml"))
        ]

    def cells(self, sheet):
        root = ET.fromstring(self.archive.read(f"xl/worksheets/sheet{sheet}.xml"))
        found = {}
        for cell in root.iterfind(".//m:c", NS):
            value = cell.find("m:v", NS)
            formula = cell.find("m:f", NS)
            text = value.text if value is not None else None
            if cell.get("t") == "s":
                text = self.strings[int(text)]
            found[cell.get("r")] = (text, cell.get("t"), formula.text if formula is not None else None, cell.get("s"))
        return root, found

    def test_every_part_is_well_formed_xml(self):
        for name in self.archive.namelist():
            ET.fromstring(self.archive.read(name))
        self.assertIn("xl/worksheets/sheet2.xml", self.archive.namelist())

    def test_sheet_names(self):
        workbook = ET.fromstring(self.archive.read("xl/workbook.xml"))
        self.assertEqual([s.get("name") for s in workbook.iterfind(".//m:sheet", NS)], ["发票", "明细"])

    def test_identifiers_are_text_and_amounts_are_numbers(self):
        _, cells = self.cells(1)
        self.assertEqual(cells["A1"][0], "序号")
        self.assertEqual(cells["C1"][0], "发票号码")
        self.assertEqual(cells["C2"][:2], (LONG_NUMBER, "s"))
        self.assertEqual(cells["D2"][:2], ("000000000001", "s"))
        self.assertEqual(cells["M2"][:2], ("106.00", None))
        self.assertEqual(cells["B2"][:2], ("46024", None), "2026-01-02 as an Excel date")
        self.assertEqual(cells["B3"][:2], ("2026年1月", "s"), "a date that cannot be read stays text")

    def test_problems_and_files(self):
        _, cells = self.cells(1)
        self.assertIn("发票号码重复", cells["N2"][0])
        self.assertIn("需核对", cells["N2"][0])
        self.assertIn("需核对", cells["N3"][0])
        self.assertEqual(cells["N4"][0], "不是发票（没有发票数据）")
        self.assertTrue(cells["N5"][0].startswith("读不出来"))
        self.assertEqual(cells["O5"][0], "d.ofd")

    def test_rows_are_coloured_by_problem(self):
        _, cells = self.cells(1)
        styles = {row: cells[f"O{row}"][3] for row in (2, 4, 5)}
        self.assertEqual(len(set(styles.values())), 3, "duplicate, not an invoice and unreadable differ")

    def test_other_buyer_is_coloured_and_explained(self):
        amounts = {"amount_without_tax": "1.00", "tax_amount": "0.10", "total_amount": "1.10"}
        results = [
            InvoiceFile("a.ofd", invoice=Invoice(invoice_number="1", **amounts), buyer_mismatch=["测试单位甲"]),
            InvoiceFile("b.ofd", invoice=Invoice(invoice_number="2", **amounts)),
        ]
        buffer = io.BytesIO()
        write_invoices_xlsx(results, buffer)
        archive = zipfile.ZipFile(buffer)
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        styles = {c.get("r"): c.get("s") for c in sheet.iterfind(".//m:c", NS)}
        self.assertNotEqual(styles["O2"], styles["O3"])
        self.assertIn("购买方不是 测试单位甲", archive.read("xl/sharedStrings.xml").decode("utf-8"))

    def test_totals(self):
        root, cells = self.cells(1)
        self.assertEqual(cells["A6"][0], "合计")
        self.assertEqual(cells["M6"][1:3], (None, 'IF(SUBTOTAL(102,M2:M5)>0,SUBTOTAL(109,M2:M5),"")'))
        self.assertEqual(cells["M6"][0], "212.00")
        self.assertEqual(cells["A7"][0], "需核对")
        self.assertIn("1 组同号记录", cells["B7"][0])
        self.assertEqual(cells["M7"][:3], (None, None, None))
        self.assertEqual(root.find("m:autoFilter", NS).get("ref"), "A1:O5", "the filter leaves the totals out")
        self.assertEqual(root.find(".//m:pane", NS).get("state"), "frozen")

    def test_totals_distinguish_no_numbers_from_zero_per_column(self):
        good = InvoiceFile("正数.ofd", invoice=Invoice(invoice_number="001", amount_without_tax="10.00",
                                                    tax_amount="0.00", total_amount="10.00"))
        red = InvoiceFile("红字.ofd", invoice=Invoice(invoice_number="002", amount_without_tax="-10.00",
                                                   tax_amount="0.00", total_amount="-10.00"))
        partial = InvoiceFile("少字段.ofd", invoice=Invoice(invoice_number="003", amount_without_tax="2.00",
                                                       tax_amount="不可识别", total_amount=None))
        bad = InvoiceFile("损坏.ofd", error="not an OFD file")
        ordinary = InvoiceFile("普通.ofd", error="no invoice data")
        for strict in (False, True):
            for records, expected in (
                ([ordinary, bad], (None, None, None)), ([partial, bad], ("2.00", None, None)),
                ([good], ("10.00", "0.00", "10.00")), ([red], ("-10.00", "0.00", "-10.00")),
                ([good, red, bad], ("0.00", "0.00", "0.00")),
                ([good, good, red, partial, bad], ("2.00", "0.00", "0.00") if strict else ("12.00", "0.00", "10.00")),
            ):
                with self.subTest(records=[r.file for r in records], strict=strict):
                    self.load_workbook(records, exclude_duplicates=strict)
                    root, cells = self.cells(1)
                    end = len(records) + 1
                    self.assertEqual(root.find("m:autoFilter", NS).get("ref"), f"A1:O{end}")
                    self.assertEqual(cells[f"N{end + 1}"][0], "空白=无可计入数值")
                    for col, value in zip("KLM", expected):
                        ref = f"{col}{end + 1}"
                        span = f"{col}2:{col}{end}"
                        formula = None if strict else f'IF(SUBTOTAL(102,{span})>0,SUBTOTAL(109,{span}),"")'
                        cache_type = "str" if value is None and not strict else None
                        self.assertEqual(cells[ref][:3], (value, cache_type, formula))
                        if value is None:
                            node = root.find(f'.//m:c[@r="{ref}"]/m:v', NS)
                            self.assertEqual(node is not None, not strict)

    def test_confirmed_negative_and_zero_copies_keep_signs_and_reference(self):
        def row(name, number, amount):
            return InvoiceFile(name, invoice=Invoice(invoice_number=number, amount_without_tax=amount,
                                                     tax_amount="0", total_amount=amount), duplicate=True)
        copies = [row("a", "0001", "-3.25"), row("b", "0001", "-3.250"),
                  row("c", "0002", "0.00"), row("d", "0002", "0")]
        self.load_workbook(copies)
        _, cells = self.cells(1)
        self.assertEqual(cells["M6"][:3], ("-6.500", None, 'IF(SUBTOTAL(102,M2:M5)>0,SUBTOTAL(109,M2:M5),"")'))
        self.assertEqual(cells["M7"][:3], ("-3.25", None, None))
        self.assertIn("仅排除一致副本", cells["A7"][0])
        self.assertTrue(all(cells[f"N{n}"][0] == "发票号码重复" for n in range(2, 6)))

    def test_opt_in_totals_keep_rows_and_identify_their_treatment(self):
        original, conflict, *_ = results()
        more = [
            original,
            InvoiceFile("copy.ofd", invoice=original.invoice),
            InvoiceFile("other.ofd", invoice=replace(original.invoice, invoice_number="2")),
            InvoiceFile("conflict.ofd", invoice=replace(conflict.invoice, invoice_number="2")),
        ]
        self.load_workbook(more, exclude_duplicates=True)
        root, cells = self.cells(1)
        self.assertEqual(root.find("m:autoFilter", NS).get("ref"), "A1:O5")
        self.assertEqual([cells[f"O{n}"][0] for n in range(2, 6)], [result.file for result in more])
        self.assertIn("计入合计", cells["N2"][0])
        self.assertIn("未计入合计", cells["N3"][0])
        self.assertIn("需核对", cells["N4"][0])
        self.assertIn("需核对", cells["N5"][0])
        self.assertEqual(cells["A6"][0], "全表合计（排除 1 个重复文件）")
        self.assertEqual(cells["K6"][:3], ("200.00", None, None))
        self.assertEqual(cells["L6"][:3], ("12.00", None, None))
        self.assertEqual(cells["M6"][:3], ("318.00", None, None))
        self.assertIn("1 组同号文件需核对", cells["A7"][0])
        _, line_items = self.cells(2)
        self.assertEqual([line_items[f"A{n}"][0] for n in range(2, 5)], ["1", "2", "3"])

    def test_item_sheet(self):
        _, cells = self.cells(2)
        self.assertEqual([cells[f"{c}1"][0] for c in "ABCDE"], ["发票序号", "发票号码", "开票日期", "销售方名称", "名称"])
        self.assertEqual(cells["B2"][:2], (LONG_NUMBER, "s"))
        self.assertEqual(cells["E2"][0], "*测试*服务")
        self.assertEqual(cells["H2"][:2], ("2", None))
        self.assertNotIn("A3", cells, "the copy has no items")

    def test_empty_results(self):
        buffer = io.BytesIO()
        write_invoices_xlsx([], buffer)
        archive = zipfile.ZipFile(buffer)
        for name in archive.namelist():
            ET.fromstring(archive.read(name))

    def test_control_characters_are_removed(self):
        buffer = io.BytesIO()
        write_invoices_xlsx([InvoiceFile("a\x0bb.ofd", error="x\x01y")], buffer)
        archive = zipfile.ZipFile(buffer)
        ET.fromstring(archive.read("xl/sharedStrings.xml"))


@unittest.skipIf(openpyxl is None, "openpyxl is not installed")
class OpenpyxlTest(unittest.TestCase):
    def test_conditional_subtotal_cache_reads_as_blank_or_numeric_zero(self):
        partial = InvoiceFile("缺字段.ofd", invoice=Invoice(invoice_number="001", amount_without_tax="-3.00",
                                                      tax_amount="0.00", total_amount=None))
        for strict in (False, True):
            stream = io.BytesIO()
            write_invoices_xlsx([partial], stream, exclude_duplicates=strict)
            stream.seek(0)
            book = openpyxl.load_workbook(stream, data_only=True, read_only=True)
            self.addCleanup(book.close)
            sheet = book["发票"]
            self.assertEqual([sheet[c].value for c in ("K3", "L3", "M3")], [-3, 0, None])
            self.assertEqual(sheet["M3"].number_format, "#,##0.00")

    def test_reads_back(self):
        buffer = io.BytesIO()
        write_invoices_xlsx(results(), buffer)
        buffer.seek(0)
        workbook = openpyxl.load_workbook(buffer)
        sheet = workbook["发票"]
        self.assertEqual(sheet["C2"].value, LONG_NUMBER)
        self.assertEqual(sheet["M2"].value, 106)
        self.assertEqual(sheet["M2"].number_format, "#,##0.00")
        self.assertEqual(sheet["B2"].value.date().isoformat(), "2026-01-02")
        self.assertEqual(sheet["M6"].value, '=IF(SUBTOTAL(102,M2:M5)>0,SUBTOTAL(109,M2:M5),"")')
        self.assertEqual(sheet.freeze_panes, "A2")
        self.assertEqual(workbook["明细"]["E2"].value, "*测试*服务")


if __name__ == "__main__":
    unittest.main()
