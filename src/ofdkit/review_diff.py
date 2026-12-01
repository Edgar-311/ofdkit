"""Compare two saved local invoice reviews without reopening the source documents."""

from __future__ import annotations

import argparse
import io
import json
import re
import stat
import sys
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from .export_output import atomic_output, output_path
from .invoice import AMOUNT_FIELDS, parse_amount
from .review import ISSUE_LABELS, SCOPE_NOTE, Finding, _date, _FIELD_LABELS

MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024
MAX_ROWS = 50_000
MAX_FINDINGS_PER_ROW = 256
TEXT_LIMIT = 30

_STATUSES = {
    "newly_observed": "本次新出现",
    "resolved": "复核提醒已消失",
    "unconfirmed": "未能确认消失",
    "persistent": "仍出现",
}
_COVERAGE = {
    "filtered": "使用了筛选条件",
    "truncated": "达到扫描上限",
    "missing_paths": "有输入路径找不到",
    "outside_root": "有路径超出允许范围",
    "missing_rows": "导出的记录少于扫描数",
}
_REASONS = {
    "file_not_observed": "另一份报告没有匹配到这个文件",
    "duplicate_label": "一个文件标签对应多条记录",
    "invoice_changed": "同一路径读出的发票标识有变化",
    "missing_identity": "缺少足够的发票信息确认对应关系",
    "incomplete_snapshot": "两份报告并非都覆盖本次扫描的全部记录",
    "check_unavailable": "当前数据不足以确认同一项检查已通过",
}
_SCOPE = "consistency of extracted data only, no authenticity or signature verification"
_SURROGATES = re.compile(r"[\ud800-\udfff]")


class SnapshotError(ValueError):
    """A saved review is malformed, oversized, or incompatible with the comparison."""

    def __init__(self, message: str, hint: str = "报告格式不匹配。请用 ofdkit review --format json 重新导出两份报告。") -> None:
        super().__init__(message)
        self.hint = hint


@dataclass(frozen=True)
class ReviewSnapshot:
    """Validated data from the JSON output of ``ofdkit review``."""

    rows: tuple[_Row, ...]
    scanned: int
    coverage: tuple[str, ...]
    expected_buyers: tuple[str, ...]
    amount_tolerance: str


@dataclass(frozen=True)
class _Row:
    file: str
    label: str
    identity: tuple[str, str] | None
    fields: dict[str, str]
    line_items: tuple[tuple[str | None, str | None], ...]
    findings: dict[tuple[str, str, str], Finding]


def _label(file: str) -> str:
    # Keep the complete path, case and '..' components. ZIP members are labels, not
    # paths to resolve. Normalize an explicitly Windows path's separators.
    windows = PureWindowsPath(file)
    if windows.drive or file.startswith("\\"):
        return windows.as_posix()
    return PurePosixPath(file).as_posix()


def _string(value: Any, description: str) -> str:
    if not isinstance(value, str):
        raise SnapshotError(f"{description} must be a string")
    if _SURROGATES.search(value):
        raise SnapshotError(f"{description} contains an unpaired Unicode surrogate")
    return value


def _strings(value: Any, description: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise SnapshotError(f"{description} must be an array of strings")
    return tuple(_string(item, description) for item in value)


def _count(value: Any, description: str) -> int:
    if type(value) is not int or value < 0:
        raise SnapshotError(f"{description} must be a non-negative integer")
    return value


def _flag(value: Any, description: str) -> bool:
    if type(value) is not bool:
        raise SnapshotError(f"{description} must be a boolean")
    return value


def _read_row(row: Any) -> _Row:
    if not isinstance(row, dict):
        raise SnapshotError("Each review row must be an object")
    file = _string(row.get("file"), "file")
    if not file.strip() or "\x00" in file:
        raise SnapshotError("A review row is missing its file label")
    fields = {
        name: _string(row.get(name), name)
        for name in ("invoice_code", "invoice_number", "error", "issue_date", *AMOUNT_FIELDS)
    }
    identity = (fields["invoice_code"], fields["invoice_number"]) if fields["invoice_number"] and not fields["error"] else None
    items = row.get("line_items", [])
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise SnapshotError("line_items must be an array of objects")
    parts = []
    for item in items:
        amount, tax = item.get("amount"), item.get("tax_amount")
        if any(value is not None and not isinstance(value, str) for value in (amount, tax)):
            raise SnapshotError("Line-item amounts must be strings or null")
        parts.append((amount, tax))

    raw_findings = row.get("findings")
    if not isinstance(raw_findings, list) or len(raw_findings) > MAX_FINDINGS_PER_ROW:
        raise SnapshotError(f"findings must be an array of at most {MAX_FINDINGS_PER_ROW} entries")
    findings = {}
    for raw in raw_findings:
        if not isinstance(raw, dict):
            raise SnapshotError("Each finding must be an object")
        code = _string(raw.get("code"), "finding code")
        if code not in ISSUE_LABELS:
            raise SnapshotError(f"Unrecognized finding code: {code[:80]}")
        details = {name: _string(raw[name], name) for name in ("field", "observed", "expected") if name in raw}
        count = _count(raw["count"], "finding count") if "count" in raw else None
        key = (code, details.get("field", ""), details.get("expected", "") if code == "buyer_mismatch" else "")
        finding = Finding(code=code, count=count, **details)
        if key in findings and findings[key] != finding:
            raise SnapshotError("Conflicting evidence for the same finding in one row")
        findings[key] = finding
    return _Row(file, _label(file), identity, fields, tuple(parts), findings)


def _parse_snapshot(data: Any) -> ReviewSnapshot:
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise SnapshotError("Expected schema version 1 from ofdkit review")
    if data.get("scope") != _SCOPE:
        raise SnapshotError("Expected an ofdkit invoice review, not another type of report")
    summary, filters, raw_rows = data.get("summary"), data.get("filters"), data.get("rows")
    if not isinstance(summary, dict) or not isinstance(filters, dict) or not isinstance(raw_rows, list):
        raise SnapshotError("The review must contain summary, filters and a rows array")
    if len(raw_rows) > MAX_ROWS:
        raise SnapshotError(f"The review contains more than {MAX_ROWS} rows")
    scanned = _count(summary.get("scanned"), "scanned count")
    selected = _count(summary.get("selected"), "selected count")
    if not len(raw_rows) == selected <= scanned:
        raise SnapshotError("The scanned and selected counts do not match the review rows")
    buyer_filter = _string(filters.get("buyer"), "buyer filter")
    seller_filter = _string(filters.get("seller"), "seller filter")
    if "from_date" not in filters or "to_date" not in filters:
        raise SnapshotError("The report is missing date-filter settings")
    dates = [filters[name] for name in ("from_date", "to_date")]
    if any(value is not None and (not isinstance(value, str) or _date(value) is None) for value in dates):
        raise SnapshotError("Date filters must be valid ISO dates or null")
    issues = _strings(filters.get("issues"), "issue filters")
    only_issues = _flag(filters.get("only_issues"), "only_issues filter")
    coverage = []
    if any((buyer_filter, seller_filter, *dates, issues, only_issues)):
        coverage.append("filtered")
    if _flag(data.get("truncated"), "truncated flag"):
        coverage.append("truncated")
    if _strings(data.get("missing_paths"), "missing paths"):
        coverage.append("missing_paths")
    if _count(data.get("skipped_outside_root", 0), "skipped paths"):
        coverage.append("outside_root")
    if selected < scanned:
        coverage.append("missing_rows")
    tolerance = _string(data.get("amount_tolerance"), "amount tolerance")
    number = parse_amount(tolerance)
    if number is None or number < 0:
        raise SnapshotError("Amount tolerance must be a non-negative decimal")
    buyers = _strings(data.get("expected_buyers"), "expected buyers")
    return ReviewSnapshot(tuple(map(_read_row, raw_rows)), scanned, tuple(coverage), tuple(sorted(set(buyers))), tolerance)


def _json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise SnapshotError("JSON contains a duplicate object key")
    return data


def _json_int(value: str) -> int:
    if len(value) > 20:
        raise SnapshotError("JSON contains an integer that is too large")
    return int(value)


def _json_constant(value: str) -> Any:
    raise SnapshotError(f"JSON contains an invalid numeric value: {value}")


def load_snapshot(path: str | Path) -> ReviewSnapshot:
    """Load and validate a size-limited saved review report as UTF-8 JSON."""
    path = Path(path)
    if not stat.S_ISREG(path.stat().st_mode):
        raise SnapshotError("A review snapshot must be a regular file")
    with path.open("rb") as stream:
        data = stream.read(MAX_SNAPSHOT_BYTES + 1)
    if len(data) > MAX_SNAPSHOT_BYTES:
        limit = MAX_SNAPSHOT_BYTES // (1024 * 1024)
        raise SnapshotError(f"The JSON file exceeds {limit} MiB", f"单份报告超过 {limit} MiB。请将源文件分成较小的批次再导出。")
    try:
        objects = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_json_object, parse_int=_json_int, parse_constant=_json_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise SnapshotError("The file is not valid UTF-8 review JSON", "报告不是有效的 UTF-8 JSON。请重新导出。") from exc
    return _parse_snapshot(objects)


def _by_label(snapshot: ReviewSnapshot) -> dict[str, list[_Row]]:
    groups: dict[str, list[_Row]] = defaultdict(list)
    for row in snapshot.rows:
        groups[row.label].append(row)
    return groups


def _by_invoice(snapshot: ReviewSnapshot) -> dict[tuple[str, str], list[_Row]]:
    groups: dict[tuple[str, str], list[_Row]] = defaultdict(list)
    for row in snapshot.rows:
        if row.identity is not None:
            groups[row.identity].append(row)
    return groups


def _comparable_finding(finding: Finding, row: _Row) -> bool:
    """Prevent a skipped check from looking like a passing check."""
    code, field = finding.code, finding.field
    if code == "total_mismatch":
        return all(parse_amount(row.fields[name]) is not None for name in AMOUNT_FIELDS)
    if code in {"amount_missing", "amount_invalid"}:
        return field in AMOUNT_FIELDS and parse_amount(row.fields[field]) is not None
    if code in {"date_missing", "date_invalid"}:
        return _date(row.fields["issue_date"]) is not None
    if code == "buyer_mismatch":
        return True  # Both reports use the same expected buyers, and the invoice was readable.
    if code.startswith("line_"):
        index = 0 if code.startswith("line_amount_") else 1
        subtotal = "amount_without_tax" if index == 0 else "tax_amount"
        complete = bool(row.line_items) and all(parse_amount(item[index]) is not None for item in row.line_items)
        return complete and (code.endswith("_incomplete") or parse_amount(row.fields[subtotal]) is not None)
    return False


def _same_duplicate_group(before: list[_Row], after: list[_Row]) -> bool:
    old_labels = {row.label for row in before}
    new_labels = {row.label for row in after}
    return len(old_labels) >= 2 and old_labels == new_labels and len(before) == len(after) == len(old_labels)


def _resolved_duplicate_groups(previous: ReviewSnapshot, current: ReviewSnapshot,
                               old_files: dict[str, list[_Row]], new_files: dict[str, list[_Row]]) -> set[tuple[str, str]]:
    old_invoices, new_invoices = _by_invoice(previous), _by_invoice(current)
    resolved = set()
    for identity in old_invoices.keys() & new_invoices.keys():
        old_group, new_group = old_invoices[identity], new_invoices[identity]
        if not _same_duplicate_group(old_group, new_group):
            continue
        if any(len(old_files[row.label]) > 1 or len(new_files[row.label]) > 1 for row in old_group):
            continue
        if all(any(f.code == "duplicate_match" for f in row.findings.values()) for row in new_group):
            resolved.add(identity)
    return resolved


def _event(status: str, before: _Row | None, after: _Row | None,
           previous: Finding | None, current: Finding | None, reason: str | None = None) -> dict[str, Any]:
    row = after if after is not None else before
    assert row is not None
    return {
        "status": status,
        "file": row.file,
        "previous_file": before.file if before is not None else None,
        "invoice_code": row.fields["invoice_code"],
        "invoice_number": row.fields["invoice_number"],
        "before": previous.to_dict() if previous is not None else None,
        "after": current.to_dict() if current is not None else None,
        "reason": reason,
    }


def _unpaired(before: list[_Row], after: list[_Row], reason: str) -> list[dict[str, Any]]:
    return [
        *(_event("unconfirmed", row, None, finding, None, reason) for row in before for finding in row.findings.values()),
        *(_event("newly_observed", None, row, None, finding, reason) for row in after for finding in row.findings.values()),
    ]


def compare_snapshots(previous: ReviewSnapshot, current: ReviewSnapshot) -> dict[str, Any]:
    """Compare stable evidence, reserving resolved for checks that could be rerun."""
    if previous.expected_buyers != current.expected_buyers or parse_amount(previous.amount_tolerance) != parse_amount(current.amount_tolerance):
        raise SnapshotError(
            "The two reviews use different buyer expectations or amount tolerances",
            "两份报告使用了不同的购买方设置或金额差异门槛。请用相同版本和选项重新核对，再进行比较。",
        )
    complete = not (previous.coverage or current.coverage)
    old_files, new_files = _by_label(previous), _by_label(current)
    duplicate_groups = _resolved_duplicate_groups(previous, current, old_files, new_files) if complete else set()
    changes = []
    matched = 0
    for label in sorted(old_files.keys() | new_files.keys()):
        old_rows, new_rows = old_files.get(label, []), new_files.get(label, [])
        if len(old_rows) > 1 or len(new_rows) > 1:
            changes.extend(_unpaired(old_rows, new_rows, "duplicate_label"))
            continue
        if not old_rows or not new_rows:
            changes.extend(_unpaired(old_rows, new_rows, "file_not_observed"))
            continue
        before, after = old_rows[0], new_rows[0]
        if before.identity != after.identity:
            reason = "invoice_changed" if before.identity and after.identity else "missing_identity"
            changes.extend(_unpaired(old_rows, new_rows, reason))
            continue
        matched += 1
        for key, old in before.findings.items():
            new = after.findings.get(key)
            if new is not None:
                changes.append(_event("persistent", before, after, old, new))
                continue
            reason = None
            if not complete:
                reason = "incomplete_snapshot"
            elif after.identity is None:
                reason = "missing_identity"
            elif old.code in {"duplicate_conflict", "duplicate_incomplete"}:
                if after.identity not in duplicate_groups:
                    reason = "check_unavailable"
            elif not _comparable_finding(old, after):
                reason = "check_unavailable"
            changes.append(_event("unconfirmed" if reason else "resolved", before, after, old, None, reason))
        for key, new in after.findings.items():
            if key not in before.findings:
                changes.append(_event("newly_observed", before, after, None, new))

    counts = Counter(change["status"] for change in changes)
    return {
        "schema_version": 1,
        "kind": "review_diff",
        "scope": _SCOPE,
        "baseline": {"scanned": previous.scanned, "rows": len(previous.rows), "coverage": list(previous.coverage)},
        "current": {"scanned": current.scanned, "rows": len(current.rows), "coverage": list(current.coverage)},
        "summary": {"matched_files": matched, **{status: counts[status] for status in _STATUSES}},
        "changes": changes,
    }


def _visible(value: str) -> str:
    # Keep arbitrary file labels single-line and free of terminal control sequences.
    short = "".join(character if character.isprintable() else ascii(character)[1:-1] for character in value[:180])
    return short + ("…" if len(value) > 180 else "")


def _evidence(finding: dict[str, Any]) -> str:
    return "，".join(f"{label} {_visible(finding[key])}" for key, label in (("observed", "读到"), ("expected", "核对值")) if key in finding)


def _report_text(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [f"匹配到 {summary['matched_files']} 个文件标签。", SCOPE_NOTE]
    for name, title in (("baseline", "上次"), ("current", "本次")):
        snapshot = report[name]
        limit = "、".join(_COVERAGE[reason] for reason in snapshot["coverage"])
        lines.append(f"{title}扫描 {snapshot['scanned']} 条，报告包含 {snapshot['rows']} 条。" + (f"限于部分记录（{limit}）。" if limit else ""))
    lines.append("，".join(f"{title} {summary[status]} 条" for status, title in _STATUSES.items()) + "。")
    shown = 0
    for status, title in _STATUSES.items():
        for change in report["changes"]:
            if change["status"] != status:
                continue
            if shown == TEXT_LIMIT:
                left = len(report["changes"]) - shown
                lines.append(f"另有 {left} 条结果，可加 --format json 查看全部。")
                return "\n".join(lines) + "\n"
            finding = change["after"] or change["before"]
            detail = ISSUE_LABELS[finding["code"]]
            if finding.get("field"):
                detail += f"（{_visible(_FIELD_LABELS.get(finding['field'], finding['field']))}）"
            evidence = _evidence(finding)
            if evidence:
                detail += f"，{evidence}"
            if change["reason"]:
                detail += f"。{_REASONS[change['reason']]}"
            lines.append(f"[{title}] {_visible(change['file'])} · {detail}")
            shown += 1
    return "\n".join(lines) + "\n"


def _review_diff_command(args: argparse.Namespace) -> int:
    paths = (Path(args.previous), Path(args.current))
    target = output_path(args.output, paths) if args.output else None
    output_format = args.format or ("json" if target and target.suffix.lower() == ".json" else "text")
    if target is not None and target.suffix.lower() not in (".json", ".txt", ""):
        print("错误：请用 .json 或 .txt 保存对比结果。", file=sys.stderr)
        return 2
    if target is not None and (target.suffix.lower(), output_format) in {(".json", "text"), (".txt", "json")}:
        print("错误：文件后缀与输出格式不一致。", file=sys.stderr)
        return 2
    try:
        previous, current = (load_snapshot(path) for path in paths)
        result = compare_snapshots(previous, current)
    except SnapshotError as exc:
        print(f"错误：{exc.hint}", file=sys.stderr)
        return 2
    def write(stream: Any) -> None:
        if output_format == "json":
            json.dump(result, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        else:
            stream.write(_report_text(result))

    if target is not None:
        with atomic_output(target) as stream:
            writer = io.TextIOWrapper(stream, encoding="utf-8", newline="\n")
            try:
                write(writer)
            finally:
                writer.detach()
        print(f"已保存到 {target}", file=sys.stderr)
    else:
        write(sys.stdout)
    return 0


def register_commands(subparsers: Any) -> dict[str, Callable[[argparse.Namespace], int]]:
    parser = subparsers.add_parser("review-diff", help="对比两份核对报告，查看新增、持续和已消失的提醒")
    parser.add_argument("previous", metavar="上次.json", help="上次由 review 生成的 JSON 报告")
    parser.add_argument("current", metavar="本次.json", help="本次由 review 生成的 JSON 报告")
    parser.add_argument("--format", choices=("text", "json"), help="输出格式，默认由输出文件后缀决定")
    parser.add_argument("-o", "--output", metavar="输出文件", help="保存为文本或 JSON")
    return {"review-diff": _review_diff_command}
