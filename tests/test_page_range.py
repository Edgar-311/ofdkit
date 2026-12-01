import unittest

import ofdkit
from ofdkit.page_range import extract_selected_text, parse_page_range

from .ofdbuilder import OFDBuilder, Text, zip_parts
from .test_invoice import DIGITAL_INVOICE_TAG, _values_page


class ParsePageRangeTest(unittest.TestCase):
    def test_ranges_are_sorted_and_overlaps_only_appear_once(self):
        self.assertEqual(parse_page_range("6, 2 - 4, 3, 01, 5-5", 7), (1, 2, 3, 4, 5, 6))

    def test_invalid_syntax_or_empty_selection(self):
        for selection in ("", " ", ",", "1,", "1,,2", "1-", "-1", "+1", "1.0", "1-2-3", "２"):
            with self.subTest(selection=selection), self.assertRaisesRegex(ValueError, "页码格式无效"):
                parse_page_range(selection, 6)

    def test_bounds_and_descending_range(self):
        for selection in ("0", "00", "4", "1-4", "1-" + "9" * 5_000):
            with self.subTest(selection=selection[:20]), self.assertRaisesRegex(ValueError, "1 到 3"):
                parse_page_range(selection, 3)
        with self.assertRaisesRegex(ValueError, "从小到大"):
            parse_page_range("3-1", 3)
        with self.assertRaisesRegex(ValueError, "没有可选的页面"):
            parse_page_range("1", 0)


class SelectedPageTextTest(unittest.TestCase):
    def test_plain_and_markdown_omit_unselected_pages(self):
        parts = OFDBuilder().parts([[Text("第一", 20, 30)], [], [Text("*第三*", 20, 30)]])
        parts["Doc_0/Pages/Page_1/Content.xml"] = b"malformed page"
        with ofdkit.open(zip_parts(parts)) as document:
            pages = parse_page_range("3,1", len(document.pages))
            self.assertEqual(extract_selected_text(document, pages), ("第一\n\n*第三*", True))
            self.assertEqual(
                extract_selected_text(document, pages, markdown=True),
                ("## 第 1 页\n\n第一\n\n## 第 3 页\n\n\\*第三\\*", True),
            )
            self.assertEqual(document.warnings, [])

    def test_markdown_does_not_export_document_wide_invoice_data(self):
        data = OFDBuilder().build(
            [_values_page(), [Text("第二页正文", 20, 30)]], custom_tag=DIGITAL_INVOICE_TAG
        )
        with ofdkit.open(data) as document:
            self.assertIsNotNone(document.invoice())
            self.assertEqual(
                extract_selected_text(document, (2,), markdown=True),
                ("## 第 2 页\n\n第二页正文", True),
            )

    def test_blank_and_unreadable_selected_pages_produce_no_visible_text(self):
        parts = OFDBuilder().parts([[Text("别页正文", 20, 30)], [], []])
        parts["Doc_0/Pages/Page_2/Content.xml"] = b"malformed page"
        with ofdkit.open(zip_parts(parts)) as document:
            self.assertEqual(
                extract_selected_text(document, (2, 3), markdown=True),
                ("## 第 2 页\n\n## 第 3 页", False),
            )
            self.assertEqual(len(document.warnings), 1)
            self.assertTrue(document.warnings[0].startswith("page 3: "))
