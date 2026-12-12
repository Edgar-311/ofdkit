"""Optional independent recalculation: OFDKIT_TEST_CALC=1 python -m unittest tests.test_xlsx_calc."""
import csv
import io
import os
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from ofdkit.batch import InvoiceFile
from ofdkit.invoice import Invoice
from ofdkit.xlsx import write_invoices_xlsx

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def filtered_copy(path, rows, visible, *, strict=False, edit=None):
    source = io.BytesIO()
    write_invoices_xlsx(rows, source, exclude_duplicates=strict)
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as copy:
        for name in original.namelist():
            contents = original.read(name)
            if name == "xl/worksheets/sheet1.xml":
                sheet = ET.fromstring(contents)
                # A saved worksheet filter on the record number (column A).
                filters = ET.SubElement(ET.SubElement(sheet.find(_NS + "autoFilter"), _NS + "filterColumn",
                                                      colId="0"), _NS + "filters")
                for index in visible:
                    ET.SubElement(filters, _NS + "filter", val=str(index))
                for row in sheet.find(_NS + "sheetData"):
                    index = int(row.get("r")) - 1
                    if 1 <= index <= len(rows) and index not in visible:
                        row.set("hidden", "1")
                if edit:
                    cell = sheet.find(f'.//{_NS}c[@r="{edit[0]}"]')
                    ET.SubElement(cell, _NS + "v").text = edit[1]  # Enter a number in a formerly empty amount cell.
                for cell in sheet.iter(_NS + "c"):
                    if cell.find(_NS + "f") is not None:
                        cell.attrib.pop("t", None)
                        cell.remove(cell.find(_NS + "v"))  # Recalculate, do not merely return the original cache.
                contents = ET.tostring(sheet, encoding="utf-8")
            copy.writestr(name, contents)


@unittest.skipUnless(os.getenv("OFDKIT_TEST_CALC") == "1" and shutil.which("soffice"),
                     "set OFDKIT_TEST_CALC=1 with LibreOffice installed")
class CalcSubtotalTest(unittest.TestCase):
    def test_default_filters_edits_and_fixed_exclusion(self):
        def row(number, amount, tax, gross):
            return InvoiceFile(number + ".ofd", invoice=Invoice(invoice_number=number, amount_without_tax=amount,
                                                                tax_amount=tax, total_amount=gross))
        good = row("001", "100.00", "6.00", "106.00")
        records = [good, good, row("002", "-100.00", "-6.00", "-106.00"), row("003", "50.00", "3.00", None),
                   InvoiceFile("bad.ofd", error="not an OFD file")]
        cases = [
            ("bad-only", [5], False, ["", "", ""]),
            ("partial", [4], False, ["50.00", "3.00", ""]),
            ("offset", [1, 3], False, ["0.00", "0.00", "0.00"]),
            ("fixed", [5], True, ["50.00", "3.00", "0.00"]),
        ]
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            out = base / "out"
            out.mkdir()
            for name, visible, strict, _ in cases:
                filtered_copy(base / (name + ".xlsx"), records, visible, strict=strict)
            # This formula originally had an empty-string cache; entering a real zero must now show 0.00.
            filtered_copy(base / "edited.xlsx", [records[3]], [1], edit=("M2", "0.00"))
            subprocess.run([shutil.which("soffice"), "--headless", "-env:UserInstallation=" + (base / "profile").as_uri(),
                            "--convert-to", "csv:Text - txt - csv (StarCalc):44,34,76,1,,0,false,true,true,false,false,1",
                            "--outdir", str(out), *map(str, base.glob("*.xlsx"))], check=True, capture_output=True, timeout=180)
            for name, expected in [(case[0], case[-1]) for case in cases] + [("edited", ["50.00", "3.00", "0.00"])]:
                with self.subTest(case=name):
                    path, = out.glob(name + "*.csv")
                    with path.open(encoding="utf-8-sig", newline="") as stream:
                        total = next(row for row in csv.reader(stream) if row[0] == "合计" or row[0].startswith("全表合计"))
                    self.assertEqual(total[10:13], expected)
