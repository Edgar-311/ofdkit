import asyncio
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from .ofdbuilder import OFDBuilder, Text
from .test_invoice import DIGITAL_INVOICE_TAG, _values_page

HAS_MCP = importlib.util.find_spec("mcp") is not None


class _Files(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.invoice = self.root / "invoice.ofd"
        self.invoice.write_bytes(OFDBuilder().build([_values_page()], custom_tag=DIGITAL_INVOICE_TAG))
        self.plain = self.root / "plain.ofd"
        self.plain.write_bytes(OFDBuilder().build([[Text("第一页", 20, 30)], [Text("第二页", 20, 30)]]))

    def tearDown(self):
        self.directory.cleanup()


@unittest.skipUnless(HAS_MCP, "mcp is not installed")
class InProcessTest(_Files):
    def call(self, name, arguments, root=None):
        from mcp import Client

        from ofdkit.mcp_server import create_server

        async def go():
            async with Client(create_server(root=root)) as client:
                return await client.call_tool(name, arguments)

        return asyncio.run(go())

    def test_tools_are_listed_as_read_only(self):
        from mcp import Client

        from ofdkit.mcp_server import create_server

        async def go():
            async with Client(create_server()) as client:
                return await client.list_tools()

        tools = {tool.name: tool for tool in asyncio.run(go()).tools}
        self.assertEqual(set(tools), {
            "read_ofd_text", "read_ofd_invoice", "ofd_info", "list_ofd_invoices",
            "read_ofd_pages", "search_ofd_text", "review_ofd_invoices",
        })
        for tool in tools.values():
            self.assertTrue(tool.annotations.read_only_hint)
            self.assertFalse(tool.annotations.destructive_hint)

    def test_read_invoice(self):
        result = self.call("read_ofd_invoice", {"path": str(self.invoice)})
        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content["invoice_number"], "00000000000000000001")
        self.assertEqual(json.loads(result.content[0].text)["total_amount"], "106.00")

    def test_read_invoice_on_plain_file_is_an_error(self):
        result = self.call("read_ofd_invoice", {"path": str(self.plain)})
        self.assertTrue(result.is_error)
        self.assertIn("read_ofd_text", result.content[0].text)

    def test_read_text_with_page_range(self):
        self.assertEqual(self.call("read_ofd_text", {"path": str(self.plain)}).content[0].text, "第一页\n\n第二页")
        result = self.call("read_ofd_text", {"path": str(self.plain), "first_page": 2})
        self.assertEqual(result.content[0].text, "第二页")
        result = self.call("read_ofd_text", {"path": str(self.plain), "first_page": 5})
        self.assertTrue(result.is_error)

    def test_damaged_page_in_range_is_reported(self):
        from .ofdbuilder import zip_parts

        parts = OFDBuilder().parts([[Text("一", 20, 30)], [Text("二", 20, 30)]])
        parts["Doc_0/Pages/Page_0/Content.xml"] = b"<broken"
        damaged = self.root / "damaged.ofd"
        damaged.write_bytes(zip_parts(parts))
        result = self.call("read_ofd_text", {"path": str(damaged), "first_page": 1, "last_page": 2})
        self.assertFalse(result.is_error)
        self.assertIn("[page 1 could not be read", result.content[0].text)
        self.assertTrue(result.content[0].text.endswith("二"))

    def test_read_text_markdown(self):
        result = self.call("read_ofd_text", {"path": str(self.invoice), "markdown": True})
        self.assertTrue(result.content[0].text.startswith("## 发票信息"))

    def test_structured_pages_and_search(self):
        result = self.call("read_ofd_pages", {"path": str(self.plain), "pages": "2"}, root=self.root)
        self.assertFalse(result.is_error)
        data = result.structured_content
        self.assertEqual((data["page_count"], data["selected_count"]), (2, 1))
        self.assertEqual((data["pages"][0]["page"], data["pages"][0]["text"]), (2, "第二页"))
        result = self.call("search_ofd_text", {"path": str(self.root), "query": "第二页"}, root=self.root)
        self.assertFalse(result.is_error)
        matches = result.structured_content["matches"]
        self.assertEqual([(Path(hit["file"]).name, hit["page"], hit["line"]) for hit in matches], [("plain.ofd", 2, 1)])

    def test_search_reports_an_empty_archive_without_counting_a_document(self):
        from .ofdbuilder import zip_parts

        empty = self.root / "notes.zip"
        empty.write_bytes(zip_parts({"notes.txt": b"ordinary text"}))
        result = self.call("search_ofd_text", {"path": str(empty), "query": "sample"}, root=self.root)
        self.assertFalse(result.is_error)
        report = result.structured_content
        self.assertEqual((report["documents_checked"], report["pages_checked"]), (0, 0))
        self.assertEqual(report["matches"], [])
        self.assertEqual(report["limits_reached"], [])
        self.assertEqual(report["errors"], [
            {"file": str(empty.resolve()), "page": None, "error": "no .ofd files in this ZIP archive"},
        ])

    def test_structured_pages_limit_and_transparent_text_truncation(self):
        from unittest.mock import patch

        with patch("ofdkit.mcp_server.MAX_PAGE_SELECTION", 1):
            result = self.call("read_ofd_pages", {"path": str(self.plain)})
        self.assertTrue(result.is_error)
        with patch("ofdkit.mcp_server.MAX_PAGE_CHARS", 2):
            result = self.call("read_ofd_pages", {"path": str(self.plain), "pages": "2"})
        self.assertFalse(result.is_error)
        data = result.structured_content
        self.assertTrue(data["text_truncated"])
        self.assertTrue(data["pages"][0]["text_truncated"])
        self.assertEqual(data["pages"][0]["text"], "第二")

    def test_review_invoices_filters_issues_and_omits_line_items(self):
        result = self.call("review_ofd_invoices", {"path": str(self.root), "only_issues": True}, root=self.root)
        self.assertFalse(result.is_error)
        data = result.structured_content
        self.assertEqual(data["summary"]["scanned"], 2)
        self.assertEqual(data["skipped_outside_root"], 0)
        self.assertTrue(any(Path(row["file"]).name == "plain.ofd" for row in data["rows"]))
        self.assertTrue(all(row["findings"] and "line_items" not in row for row in data["rows"]))

    def test_info_and_folder_listing(self):
        info = self.call("ofd_info", {"path": str(self.plain)}).structured_content
        self.assertEqual(len(info["pages"]), 2)
        listing = self.call("list_ofd_invoices", {"folder": str(self.root)}).structured_content
        self.assertEqual(listing["summary"]["invoices"], 1)
        self.assertEqual(listing["summary"]["without_invoice_data"], 1)
        self.assertFalse(listing["truncated"])

    def test_conflicting_numbers_keep_legacy_machine_summary(self):
        from .test_batch import invoice_ofd

        folder = self.root / "合成冲突"
        folder.mkdir()
        for name, value in (("a.ofd", "53.00"), ("b.ofd", "79.50")):
            (folder / name).write_bytes(invoice_ofd("0001", value))
        listing = self.call("list_ofd_invoices", {"folder": str(folder)}).structured_content
        self.assertEqual([row["total_amount"] for row in listing["rows"]], ["53.00", "79.50"])
        self.assertEqual(listing["summary"]["total_amount_sum"], "132.50")
        self.assertEqual(listing["summary"]["total_amount_sum_without_duplicates"], "53.00")
        self.assertNotIn("duplicate_review_groups", listing["summary"])
        checked = self.call("list_ofd_invoices", {"folder": str(folder), "exclude_duplicates": True}).structured_content
        self.assertEqual(checked["summary"]["duplicate_review_groups"], 1)
        self.assertEqual(checked["summary"]["total_amount_sum"], "132.50")

    def test_folder_listing_reads_zip_archives_and_stops_at_the_limit(self):
        from unittest import mock

        from ofdkit import mcp_server

        from .ofdbuilder import zip_parts

        archive = self.root / "下载.zip"
        archive.write_bytes(zip_parts({"a.ofd": self.invoice.read_bytes(), "b.ofd": self.invoice.read_bytes()}))
        listing = self.call("list_ofd_invoices", {"folder": str(self.root)}).structured_content
        self.assertEqual(listing["summary"]["invoices"], 3)
        self.assertEqual(listing["summary"]["duplicates"], 2)
        self.assertEqual(listing["summary"]["total_amount_sum_without_duplicates"], "106.00")
        # The server resolves the folder, which on Windows can expand a short temp path.
        inside = str(Path("下载.zip") / "a.ofd")
        self.assertTrue(any(row["file"].endswith(inside) for row in listing["rows"]), listing["rows"])
        listing = self.call("list_ofd_invoices", {"folder": str(self.root), "buyer": ["测试单位甲"]}).structured_content
        self.assertEqual(listing["summary"]["buyer_mismatches"], 0)
        listing = self.call("list_ofd_invoices", {"folder": str(self.root), "buyer": ["测试单位乙"]}).structured_content
        self.assertEqual(listing["summary"]["buyer_mismatches"], 3)
        with mock.patch.object(mcp_server, "MAX_BATCH_FILES", 2):
            listing = self.call("list_ofd_invoices", {"folder": str(self.root)}).structured_content
        self.assertTrue(listing["truncated"])
        self.assertEqual(len(listing["rows"]), 2)

    def test_root_restricts_paths(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        other = Path(outside.name) / "other.ofd"
        other.write_bytes(self.plain.read_bytes())
        result = self.call("read_ofd_text", {"path": str(other)}, root=self.root)
        self.assertTrue(result.is_error)
        self.assertIn("outside the allowed folder", result.content[0].text)
        result = self.call("read_ofd_text", {"path": str(self.root / ".." / self.root.name / "plain.ofd")}, root=self.root)
        self.assertFalse(result.is_error)

    def _links_to_outside(self, junction=False):
        from .test_guard import invoice, link_file, link_folder

        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        secret = Path(outside.name) / "secret.ofd"
        secret.write_bytes(invoice("99999999"))
        link_folder(Path(outside.name), self.root / "linked", junction=junction, test=self)
        if not junction:
            link_file(secret, self.root / "link.ofd")
        return secret

    def _assert_root_holds(self, junction=False):
        self._links_to_outside(junction)
        through_folder = self.root / "linked" / "secret.ofd"
        for tool in ("read_ofd_invoice", "read_ofd_text", "ofd_info", "read_ofd_pages", "search_ofd_text", "review_ofd_invoices"):
            arguments = {"path": str(through_folder)}
            if tool == "search_ofd_text":
                arguments["query"] = "plain text"
            result = self.call(tool, arguments, root=self.root)
            self.assertTrue(result.is_error, tool)
            self.assertIn("outside the allowed folder", result.content[0].text)
        for recursive in (False, True):
            listing = self.call("list_ofd_invoices", {"folder": str(self.root), "recursive": recursive}, root=self.root)
            listing = listing.structured_content
            self.assertNotIn("99999999", [row["invoice_number"] for row in listing["rows"]])
            self.assertGreaterEqual(listing["skipped_outside_root"], 1)
            self.assertEqual(listing["summary"]["invoices"], 1)

    def test_root_holds_against_links(self):
        # Regression: a recursive listing used to read OFD files behind links to other folders.
        self._assert_root_holds()
        result = self.call("read_ofd_invoice", {"path": str(self.root / "link.ofd")}, root=self.root)
        self.assertTrue(result.is_error)

    def test_root_holds_against_directory_junctions(self):
        from .test_guard import remove_junction

        try:
            self._assert_root_holds(junction=True)
        finally:  # before tearDown deletes the folder that holds the junction
            remove_junction(self.root / "linked")

    def test_folder_listing_reports_amounts_it_could_not_add(self):
        from .test_amounts import amounts_ofd

        (self.root / "unreadable.ofd").write_bytes(amounts_ofd("00000009", "无法识别", "1.00", "0.10"))
        listing = self.call("list_ofd_invoices", {"folder": str(self.root)}).structured_content
        self.assertEqual(listing["summary"]["total_amount_sum"], "106.00")
        self.assertEqual(listing["summary"]["not_summed"]["total_amount"], {"missing": 0, "invalid": 1})
        row = next(row for row in listing["rows"] if row["invoice_number"] == "00000009")
        self.assertEqual(row["total_amount"], "无法识别")
        self.assertIn("total_amount is not a number", row["warnings"])

    def test_without_root_links_are_followed(self):
        self._links_to_outside()
        listing = self.call("list_ofd_invoices", {"folder": str(self.root)}).structured_content
        self.assertIn("99999999", [row["invoice_number"] for row in listing["rows"]])
        self.assertNotIn("skipped_outside_root", listing)

    def test_missing_file(self):
        result = self.call("ofd_info", {"path": str(self.root / "missing.ofd")})
        self.assertTrue(result.is_error)
        self.assertIn("does not exist", result.content[0].text)


@unittest.skipUnless(HAS_MCP, "mcp is not installed")
class StdioHandshakeTest(_Files):
    """Speak the initialize-handshake protocol over real stdio, as most AI apps do."""

    def test_handshake_list_and_call(self):
        requests = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "read_ofd_invoice", "arguments": {"path": str(self.invoice)}},
            },
        ]
        process = subprocess.Popen(
            [sys.executable, "-m", "ofdkit", "mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            responses = {}
            for request in requests:
                process.stdin.write((json.dumps(request) + "\n").encode("utf-8"))
                process.stdin.flush()
                if "id" in request:
                    while True:
                        line = process.stdout.readline()
                        self.assertTrue(line, process.stderr.read().decode("utf-8", "replace") if process.poll() is not None else "no response")
                        message = json.loads(line)
                        if message.get("id") == request["id"]:
                            responses[request["id"]] = message
                            break
        finally:
            process.stdin.close()
            process.wait(timeout=30)
            process.stdout.close()
            process.stderr.close()

        initialize = responses[1]["result"]
        self.assertEqual(initialize["protocolVersion"], "2025-06-18")
        self.assertEqual(initialize["serverInfo"]["name"], "ofdkit")
        self.assertIn("tools", initialize["capabilities"])
        tools = {tool["name"] for tool in responses[2]["result"]["tools"]}
        self.assertTrue({"read_ofd_invoice", "read_ofd_pages", "search_ofd_text", "review_ofd_invoices"} <= tools)
        call = responses[3]["result"]
        self.assertFalse(call.get("isError", False))
        self.assertEqual(call["structuredContent"]["issue_date"], "2026-01-02")


class MissingExtraTest(unittest.TestCase):
    @unittest.skipIf(HAS_MCP, "mcp is installed")
    def test_helpful_message_without_mcp(self):
        process = subprocess.run([sys.executable, "-m", "ofdkit", "mcp"], capture_output=True, timeout=60)
        self.assertEqual(process.returncode, 2)
        self.assertIn(b'pip install "ofdkit[mcp]"', process.stderr)


if __name__ == "__main__":
    unittest.main()
