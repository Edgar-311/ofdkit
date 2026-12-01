import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ofdkit.cli import main
from ofdkit.review_diff import SnapshotError, compare_snapshots, load_snapshot

from .ofdbuilder import OFDBuilder, Text


def run_cli(*args):
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = main(args)
    return code, stdout.getvalue(), stderr.getvalue()


class ReviewDiffTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.directory = Path(root.name)
        self.baseline = self.directory / "上次核对.json"
        self.current = self.directory / "本次核对.json"

    def file(self, name, number="00000000000000000001", total="106.00", tax="6.00", date="2026-04-05"):
        fields = {"发票号码": number, "开票日期": date, "合计金额": "100.00", "合计税额": tax, "价税合计": total}
        path = self.directory / name
        path.write_bytes(OFDBuilder(custom_data={k: v for k, v in fields.items() if v is not None}).build([
            [Text("普通测试文档", 20, 30)],
        ]))
        return path

    def snapshot(self, target, *inputs, flags=()):
        code, stdout, stderr = run_cli("review", *map(str, inputs), *flags, "--format", "json", "-o", str(target))
        self.assertEqual(code, 0, (stdout, stderr))
        return target

    def compare(self):
        return compare_snapshots(load_snapshot(self.baseline), load_snapshot(self.current))

    def simple_pair(self):
        path = self.file("资料.ofd", total="107.00")
        self.snapshot(self.baseline, path)
        self.file(path.name)
        return path

    def test_uses_cli_reports_to_compare_new_existing_and_resolved_issues(self):
        fixed = self.file("金额改善.ofd", number="00000000000000000011", total="107.00")
        same = self.file("金额仍有差异.ofd", number="00000000000000000012", total="107.00")
        date = self.file("日期变化.ofd", number="00000000000000000013")
        self.snapshot(self.baseline, self.directory)
        self.file(fixed.name, number="00000000000000000011")
        self.file(same.name, number="00000000000000000012", total="108.00")
        self.file(date.name, number="00000000000000000013", date=None)
        self.snapshot(self.current, self.directory)

        out = self.directory / "变化.json"
        code, _, stderr = run_cli("review-diff", str(self.baseline), str(self.current), "-o", str(out))
        self.assertEqual(code, 0, stderr)
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["summary"], {"matched_files": 3, "newly_observed": 1, "persistent": 1,
                                             "resolved": 1, "unconfirmed": 0})
        by_name = {Path(change["file"]).name: change for change in report["changes"]}
        self.assertEqual(by_name[same.name]["before"]["observed"], "107.00")
        self.assertEqual(by_name[same.name]["after"]["observed"], "108.00")
        self.assertEqual(by_name[fixed.name]["status"], "resolved")
        self.assertEqual(by_name[date.name]["after"]["code"], "date_missing")
        code, stdout, stderr = run_cli("review-diff", str(self.baseline), str(self.current))
        self.assertEqual(code, 0, stderr)
        self.assertIn("复核提醒已消失 1 条", stdout)

    def test_missing_amount_does_not_pass_an_arithmetic_check(self):
        file = self.simple_pair()
        self.file(file.name, tax=None)
        self.snapshot(self.current, file)
        report = self.compare()
        self.assertEqual(report["summary"]["resolved"], 0)
        pending = next(change for change in report["changes"] if change["status"] == "unconfirmed")
        self.assertEqual(pending["before"]["code"], "total_mismatch")
        self.assertEqual(pending["reason"], "check_unavailable")

    def test_filtered_report_cannot_confirm_old_finding_disappeared(self):
        file = self.simple_pair()
        self.file(file.name, date=None)
        self.snapshot(self.current, file, flags=("--only-issues",))
        report = self.compare()
        self.assertEqual(report["current"]["coverage"], ["filtered"])
        self.assertEqual(report["summary"]["resolved"], 0)
        self.assertEqual(report["changes"][0]["reason"], "incomplete_snapshot")

    def test_missing_input_paths_block_resolution_even_for_rows_present(self):
        file = self.simple_pair()
        self.snapshot(self.current, file, self.directory / "未找到.ofd")
        report = self.compare()
        self.assertIn("missing_paths", report["current"]["coverage"])
        self.assertEqual(report["summary"]["resolved"], 0)
        self.assertEqual(report["summary"]["unconfirmed"], 1)

    def test_moved_and_replaced_file_are_not_the_same_invoice(self):
        file = self.simple_pair()
        different = self.file("新位置.ofd")
        self.snapshot(self.current, different)
        report = self.compare()
        self.assertEqual(report["changes"][0]["reason"], "file_not_observed")
        self.file(file.name, number="00000000000000000002")
        self.snapshot(self.current, file)
        report = self.compare()
        self.assertEqual(report["changes"][0]["reason"], "invoice_changed")
        self.assertEqual(report["summary"]["resolved"], 0)

    def test_duplicate_file_label_prevents_matching(self):
        file = self.simple_pair()
        self.snapshot(self.current, file)
        data = json.loads(self.baseline.read_text(encoding="utf-8"))
        data["rows"].append({**data["rows"][0], "number": 2})
        data["summary"]["scanned"] = data["summary"]["selected"] = 2
        self.baseline.write_text(json.dumps(data), encoding="utf-8")
        report = self.compare()
        self.assertEqual(report["summary"]["matched_files"], 0)
        self.assertEqual({change["reason"] for change in report["changes"]}, {"duplicate_label"})

    def test_duplicate_conflict_resolution_requires_the_same_group(self):
        first = self.file("资料甲.ofd", total="107.00")
        second = self.file("资料乙.ofd")
        self.snapshot(self.baseline, first, second)
        self.file(first.name)
        self.snapshot(self.current, first)
        report = self.compare()
        conflicts = [change for change in report["changes"] if (change["before"] or {}).get("code") == "duplicate_conflict"]
        self.assertEqual({change["status"] for change in conflicts}, {"unconfirmed"})
        self.snapshot(self.current, first, second)
        report = self.compare()
        conflicts = [change for change in report["changes"] if (change["before"] or {}).get("code") == "duplicate_conflict"]
        self.assertEqual({change["status"] for change in conflicts}, {"resolved"})

    def test_incompatible_settings_and_invalid_json_preserve_output(self):
        path = self.simple_pair()
        self.snapshot(self.current, path, flags=("--expect-buyer", "示例购买方"))
        output = self.directory / "原来的报告.json"
        output.write_text("保留原来内容", encoding="utf-8")
        code, _, stderr = run_cli("review-diff", str(self.baseline), str(self.current), "-o", str(output))
        self.assertEqual(code, 2)
        self.assertIn("不同的购买方设置", stderr)
        self.current.write_text("{", encoding="utf-8")
        code, _, stderr = run_cli("review-diff", str(self.baseline), str(self.current), "-o", str(output))
        self.assertEqual(code, 2)
        self.assertIn("不是有效的 UTF-8 JSON", stderr)
        self.assertEqual(output.read_text(encoding="utf-8"), "保留原来内容")

    def test_rejects_overwriting_either_input_snapshot(self):
        file = self.simple_pair()
        self.snapshot(self.current, file)
        saved = self.baseline.read_bytes()
        code, _, stderr = run_cli("review-diff", str(self.baseline), str(self.current), "-o", str(self.baseline))
        self.assertEqual(code, 2)
        self.assertIn("输出文件不能与输入文件相同", stderr)
        self.assertEqual(self.baseline.read_bytes(), saved)

    def test_reports_size_and_schema_errors(self):
        self.baseline.write_text('{"schema_version": 2}', encoding="utf-8")
        with self.assertRaisesRegex(SnapshotError, "schema version 1"):
            load_snapshot(self.baseline)
        with patch("ofdkit.review_diff.MAX_SNAPSHOT_BYTES", 4):
            with self.assertRaisesRegex(SnapshotError, "file exceeds"):
                load_snapshot(self.baseline)
        self.baseline.write_text('{"schema_version": 1, "schema_version": 1}', encoding="utf-8")
        with self.assertRaisesRegex(SnapshotError, "duplicate object key"):
            load_snapshot(self.baseline)
