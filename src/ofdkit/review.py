"""Check consistency of extracted invoice data for local manual review."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any, BinaryIO, TextIO

from ._guard import PathGuard
from .batch import AMOUNT_LABELS, NO_INVOICE, InvoiceFile, buyer_mismatch, find_ofd_files, invoice_row, read_invoice_files
from .export_output import atomic_output, output_path
from .invoice import AMOUNT_FIELDS, Invoice, parse_amount

# Greater differences need review. Small rounding differences across line items are common.
AMOUNT_TOLERANCE = Decimal("0.01")
SCOPE_NOTE = "仅核对文件中可读出的数据。结果不能用于验真或验签。"

ISSUE_LABELS = {
    "unreadable": "文件无法读取",
    "not_invoice": "未读出发票数据",
    "number_missing": "缺少发票号码",
    "date_missing": "缺少开票日期",
    "date_invalid": "开票日期无效",
    "buyer_mismatch": "购买方需要核对",
    "amount_missing": "缺少金额字段",
    "amount_invalid": "金额字段不是数字",
    "total_mismatch": "金额加税额与价税合计不一致",
    "line_amount_incomplete": "明细金额不全或不能求和",
    "line_tax_incomplete": "明细税额不全或不能求和",
    "line_amount_mismatch": "明细金额之和与票面金额不一致",
    "line_tax_mismatch": "明细税额之和与票面税额不一致",
    "duplicate_match": "同号且关键信息一致",
    "duplicate_conflict": "同号且关键信息存在差异",
    "duplicate_incomplete": "同号但信息不全",
}


@dataclass(frozen=True)
class Finding:
    """A stable code plus optional affected field or arithmetic evidence."""

    code: str
    field: str | None = None
    observed: str | None = None
    expected: str | None = None
    count: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {key: value for key, value in self.__dict__.items() if value is not None}


@dataclass(frozen=True)
class ReviewFilters:
    """Keep records that meet all filters. Issue codes within ``issues`` match any."""

    buyer: str = ""
    seller: str = ""
    from_date: dt.date | None = None
    to_date: dt.date | None = None
    issues: tuple[str, ...] = ()
    only_issues: bool = False

    def __post_init__(self) -> None:
        if self.from_date is not None and self.to_date is not None and self.from_date > self.to_date:
            raise ValueError("from_date must not be later than to_date")
        for code in self.issues:
            if code not in ISSUE_LABELS:
                raise ValueError(f"unknown issue code: {code}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "buyer": self.buyer,
            "seller": self.seller,
            "from_date": self.from_date.isoformat() if self.from_date else None,
            "to_date": self.to_date.isoformat() if self.to_date else None,
            "issues": list(self.issues),
            "only_issues": self.only_issues,
        }


@dataclass(frozen=True)
class ReviewRow:
    number: int
    result: InvoiceFile
    findings: tuple[Finding, ...]

    def to_dict(self, *, include_items: bool = True) -> dict[str, Any]:
        invoice = self.result.invoice
        return {
            "number": self.number,
            **invoice_row(self.result),
            "findings": [finding.to_dict() for finding in self.findings],
            **({"line_items": [item.to_dict() for item in invoice.items] if invoice else []} if include_items else {}),
        }


@dataclass(frozen=True)
class ReviewReport:
    rows: tuple[ReviewRow, ...]
    scanned: int
    filters: ReviewFilters
    sources: tuple[Path, ...] = ()
    missing: tuple[str, ...] = ()
    truncated: bool = False
    skipped_outside_root: int | None = None
    expected_buyers: tuple[str, ...] = ()

    def counts(self) -> dict[str, Any]:
        # Count files affected by each issue, even when multiple fields have the same issue.
        by_issue = Counter(code for row in self.rows for code in {f.code for f in row.findings})
        return {
            "scanned": self.scanned,
            "selected": len(self.rows),
            "invoices": sum(row.result.invoice is not None for row in self.rows),
            "with_issues": sum(bool(row.findings) for row in self.rows),
            "by_issue": dict(sorted(by_issue.items())),
        }

    def to_dict(self, *, include_items: bool = True, include_rows: bool = True) -> dict[str, Any]:
        data = {
            "schema_version": 1,
            "scope": "consistency of extracted data only, no authenticity or signature verification",
            "amount_tolerance": str(AMOUNT_TOLERANCE),
            "summary": self.counts(),
            "filters": self.filters.to_dict(),
            "expected_buyers": list(self.expected_buyers),
            "missing_paths": list(self.missing),
            "truncated": self.truncated,
        }
        if self.skipped_outside_root is not None:
            data["skipped_outside_root"] = self.skipped_outside_root
        if include_rows:
            data["rows"] = [row.to_dict(include_items=include_items) for row in self.rows]
        return data


def _date(value: str | None) -> dt.date | None:
    if not value or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def _normal(value: str | None) -> str:
    return "".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def _amount_difference(observed: Decimal, parts: Sequence[Decimal]) -> tuple[str, str] | None:
    # Preserve exact comparisons for sums that exceed the process's Decimal precision.
    values = (observed, *parts)
    digits = max(value.adjusted() for value in values) - min(int(value.as_tuple().exponent) for value in values)
    with localcontext() as context:
        context.prec = max(context.prec, digits + len(str(len(parts))) + 3)
        expected = sum(parts, Decimal(0))
        if abs(observed - expected) > AMOUNT_TOLERANCE:
            return format(observed, "f"), format(expected, "f")
    return None


def _line_check(invoice: Invoice, field: str, line_field: str, code: str, total: Decimal | None) -> Finding | None:
    if not invoice.items:
        return None
    values = [parse_amount(getattr(item, line_field)) for item in invoice.items]
    numbers = [value for value in values if value is not None]
    if len(numbers) < len(values):
        return Finding(f"line_{code}_incomplete", field, count=len(values) - len(numbers))
    difference = _amount_difference(total, numbers) if total is not None else None
    return Finding(f"line_{code}_mismatch", field, *difference) if difference else None


def _findings(result: InvoiceFile, expected_buyers: Sequence[str]) -> list[Finding]:
    invoice = result.invoice
    if invoice is None:
        return [Finding("not_invoice" if result.error == NO_INVOICE else "unreadable", observed=result.error)]
    found = []
    if not invoice.invoice_number:
        found.append(Finding("number_missing", "invoice_number"))
    if not invoice.issue_date:
        found.append(Finding("date_missing", "issue_date"))
    elif _date(invoice.issue_date) is None:
        found.append(Finding("date_invalid", "issue_date", invoice.issue_date))
    for expected in buyer_mismatch(invoice, expected_buyers):
        found.append(Finding("buyer_mismatch", "buyer", expected=expected))

    money = {}
    for column in AMOUNT_FIELDS:
        raw = getattr(invoice, column)
        money[column] = parse_amount(raw)
        if raw is None or not raw.strip():
            found.append(Finding("amount_missing", column))
        elif money[column] is None:
            found.append(Finding("amount_invalid", column, raw))

    amount, tax, total = (money[column] for column in AMOUNT_FIELDS)
    if amount is not None and tax is not None and total is not None:
        difference = _amount_difference(total, (amount, tax))
        if difference:
            found.append(Finding("total_mismatch", "total_amount", *difference))
    for check in (
        _line_check(invoice, "amount_without_tax", "amount", "amount", amount),
        _line_check(invoice, "tax_amount", "tax_amount", "tax", tax),
    ):
        if check:
            found.append(check)
    return found


def _duplicate_values(invoice: Invoice) -> dict[str, Any]:
    return {
        **{column: parse_amount(getattr(invoice, column)) for column in AMOUNT_FIELDS},
        "issue_date": _date(invoice.issue_date),
        "buyer": _normal(invoice.buyer.name) or None,
        "buyer_tax_id": _normal(invoice.buyer.tax_id) or None,
        "seller": _normal(invoice.seller.name) or None,
        "seller_tax_id": _normal(invoice.seller.tax_id) or None,
        "invoice_type": _normal(invoice.invoice_type) or None,
        "line_items": tuple(
            (_normal(item.name), parse_amount(item.amount), parse_amount(item.tax_amount)) for item in invoice.items
        ) or None,
    }


def _duplicate_findings(results: Sequence[InvoiceFile]) -> dict[int, tuple[Finding, ...]]:
    grouped: dict[tuple[str, str], list[tuple[int, Invoice]]] = defaultdict(list)
    for index, result in enumerate(results):
        invoice = result.invoice
        if invoice is not None and invoice.invoice_number:
            grouped[(invoice.invoice_code or "", invoice.invoice_number)].append((index, invoice))
    found = {}
    for group in grouped.values():
        if len(group) < 2:
            continue
        values = [_duplicate_values(invoice) for _, invoice in group]
        conflicts = []
        incomplete = False
        for key in values[0]:
            known = {record[key] for record in values if record[key] is not None}
            if len(known) > 1:
                conflicts.append(key)
            elif any(record[key] is None for record in values) and (known or key in (*AMOUNT_FIELDS, "issue_date")):
                incomplete = True
        if conflicts:
            group_issues = tuple(Finding("duplicate_conflict", key, count=len(group)) for key in conflicts)
        elif incomplete:
            group_issues = (Finding("duplicate_incomplete", count=len(group)),)
        else:
            group_issues = (Finding("duplicate_match", count=len(group)),)
        for index, _ in group:
            found[index] = group_issues
    return found


def _matches(row: ReviewRow, filters: ReviewFilters) -> bool:
    if filters.only_issues and not row.findings:
        return False
    if filters.issues and not any(issue.code in filters.issues for issue in row.findings):
        return False
    invoice = row.result.invoice
    for key, search in (("buyer", filters.buyer), ("seller", filters.seller)):
        query = _normal(search)
        if query:
            party = getattr(invoice, key) if invoice else None
            if party is None or all(query not in _normal(value) for value in (party.name, party.tax_id)):
                return False
    if filters.from_date or filters.to_date:
        date = _date(invoice.issue_date) if invoice else None
        if date is None or (filters.from_date and date < filters.from_date) or (filters.to_date and date > filters.to_date):
            return False
    return True


def review_invoices(
    results: Sequence[InvoiceFile], *, filters: ReviewFilters | None = None, expected_buyers: Sequence[str] = ()
) -> ReviewReport:
    """Review extracted invoices, detecting duplicates before applying the filters."""
    filters = filters or ReviewFilters()
    duplicates = _duplicate_findings(results)
    rows = []
    for index, result in enumerate(results):
        found = (*_findings(result, expected_buyers), *duplicates.get(index, ()))
        row = ReviewRow(index + 1, result, found)
        if _matches(row, filters):
            rows.append(row)
    return ReviewReport(tuple(rows), len(results), filters, expected_buyers=tuple(expected_buyers))


def read_review(
    paths: str | Path | Iterable[str | Path], recursive: bool = False, *, filters: ReviewFilters | None = None,
    expected_buyers: Sequence[str] = (), guard: PathGuard | None = None, limit: int | None = None,
) -> ReviewReport:
    """Read and review OFDs and archive members. An optional scan limit precedes filtering."""
    if limit is not None and limit < 1:
        raise ValueError("review limit must be positive")
    if isinstance(paths, (str, Path)):
        paths = [paths]
    sources, missing = find_ofd_files(paths, recursive, guard=guard)
    results = read_invoice_files(sources, limit=limit + 1 if limit is not None else None, guard=guard)
    truncated = limit is not None and len(results) > limit
    report = review_invoices(results[:limit], filters=filters, expected_buyers=expected_buyers)
    return replace(report, sources=tuple(sources), missing=tuple(missing), truncated=truncated,
                   skipped_outside_root=len(guard.refused) if guard is not None else None)


_FIELD_LABELS = {**AMOUNT_LABELS, "invoice_number": "发票号码", "issue_date": "开票日期", "buyer": "购买方",
                 "buyer_tax_id": "购买方税号", "seller": "销售方", "seller_tax_id": "销售方税号", "invoice_type": "发票种类",
                 "line_items": "明细名称和金额"}


def finding_text(finding: Finding) -> str:
    message = ISSUE_LABELS[finding.code]
    if finding.field:
        message += f"（{_FIELD_LABELS[finding.field]}）"
    if finding.observed is not None:
        message += f"，读到 {finding.observed}"
    if finding.expected is not None:
        message += f"，核对值 {finding.expected}"
    if finding.count is not None:
        message += f"，涉及 {finding.count} 项"
    return message


def _overview(report: ReviewReport) -> list[tuple[str, str | int]]:
    counts = report.counts()
    rows = [("扫描记录", counts["scanned"]), ("筛选后记录", counts["selected"]), ("读到的发票", counts["invoices"]),
            ("有提醒的记录", counts["with_issues"])]
    rows.extend((ISSUE_LABELS[code], count) for code, count in counts["by_issue"].items())
    filters = report.filters
    if report.expected_buyers:
        rows.append(("核对购买方", "、".join(report.expected_buyers)))
    if filters.buyer:
        rows.append(("购买方筛选", filters.buyer))
    if filters.seller:
        rows.append(("销售方筛选", filters.seller))
    if filters.from_date or filters.to_date:
        rows.append(("开票日期筛选", f"{filters.from_date or '不限'} 至 {filters.to_date or '不限'}"))
    if filters.issues:
        rows.append(("问题筛选", "、".join(ISSUE_LABELS[code] for code in filters.issues)))
    elif filters.only_issues:
        rows.append(("问题筛选", "只列出有提醒的记录"))
    for path in report.missing:
        rows.append(("找不到路径", path))
    if report.truncated:
        rows.append(("扫描上限", "已达到。结果只包含本次扫描的记录。"))
    rows.append(("金额差异提示门槛", "超过 0.01 元"))
    rows.append(("核对范围", SCOPE_NOTE))
    return rows


def report_text(report: ReviewReport) -> str:
    overview = [f"{name}：{value}" for name, value in _overview(report)]
    issue_rows = [row for row in report.rows if row.findings]
    selected = [f"[{row.number}] {row.result.file}\n  " + "；".join(map(finding_text, row.findings)) for row in issue_rows[:25]]
    if len(issue_rows) > 25:
        selected.append(f"另有 {len(issue_rows) - 25} 条提醒，可用 --format json 或 -o 表格.xlsx 查看全部。")
    return "\n".join((*overview, "", *selected)).rstrip() + "\n"


def _spreadsheet_safe(value: Any) -> Any:
    # Protect CSV fields when a spreadsheet app interprets the first character as a formula.
    if isinstance(value, str) and (value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@"))):
        return "'" + value
    return value


_CSV_FIELDS = (
    "number", "file", "invoice_number", "invoice_code", "issue_date", "buyer_name", "seller_name",
    *AMOUNT_FIELDS, "issue_codes", "issue_details", "error",
)


def write_review_csv(report: ReviewReport, stream: TextIO) -> None:
    writer = csv.DictWriter(stream, _CSV_FIELDS)
    writer.writeheader()
    for row in report.rows:
        flat = {"number": row.number, **invoice_row(row.result)}
        flat["issue_codes"] = "|".join(dict.fromkeys(f.code for f in row.findings))
        flat["issue_details"] = json.dumps([f.to_dict() for f in row.findings], ensure_ascii=False, separators=(",", ":"))
        writer.writerow({column: flat[column] if column in AMOUNT_FIELDS and parse_amount(flat[column]) is not None
                         else _spreadsheet_safe(flat[column]) for column in _CSV_FIELDS})


def write_review_xlsx(report: ReviewReport, target: str | Path | BinaryIO) -> None:
    """Write overview, findings queue, file rows and line items to Excel."""
    from .xlsx import DATE, INTEGER, TEXT, _Cell, _INVOICE_COLUMNS, _ITEM_COLUMNS, _Sheet, _write_workbook

    overview = _Sheet("概览", ["统计", "结果"], [TEXT, TEXT], [
        ([_Cell(name), _Cell(value, INTEGER if isinstance(value, int) else TEXT)], None) for name, value in _overview(report)
    ])
    queue = _Sheet("核对清单", ["序号", "发票号码", "问题代码", "提醒", "文件"], [INTEGER, TEXT, TEXT, TEXT, TEXT], [])
    filed = _Sheet("文件", ["序号", *(name for name, _, _ in _INVOICE_COLUMNS), "提醒数量", "文件"],
                   [INTEGER, *(kind for _, _, kind in _INVOICE_COLUMNS), INTEGER, TEXT], [])
    items = _Sheet("明细", ["序号", "发票号码", "开票日期", *(name for name, _, _ in _ITEM_COLUMNS)],
                   [INTEGER, TEXT, DATE, *(kind for _, _, kind in _ITEM_COLUMNS)], [])
    for row in report.rows:
        result = row.result
        invoice = result.invoice
        number = _Cell(row.number, INTEGER)
        invoice_number = _Cell(invoice.invoice_number if invoice else None)
        path = _Cell(result.file)
        fill = "error" if invoice is None and result.error != NO_INVOICE else "attention" if row.findings else None
        for finding in row.findings:
            queue.rows.append(([number, invoice_number, _Cell(finding.code), _Cell(finding_text(finding)), path], fill))
        fields = [_Cell(get(invoice) if invoice else None, kind) for _, get, kind in _INVOICE_COLUMNS]
        filed.rows.append(([number, *fields, _Cell(len(row.findings), INTEGER), path], fill))
        if invoice:
            for item in invoice.items:
                fields = [_Cell(get(item), kind) for _, get, kind in _ITEM_COLUMNS]
                items.rows.append(([number, invoice_number, _Cell(invoice.issue_date, DATE), *fields], None))
    _write_workbook([overview, queue, filed, items], target)


def register_commands(subparsers: Any) -> dict[str, Any]:
    parser = subparsers.add_parser("review", help="核对发票金额、购买方和同号记录，可导出核对清单")
    parser.add_argument("paths", nargs="+", metavar="路径", help="OFD 文件、文件夹或 ZIP 压缩包")
    parser.add_argument("-r", "--recursive", action="store_true", help="也看子文件夹")
    parser.add_argument("--expect-buyer", action="append", default=[], metavar="名称或税号", help="核对购买方，可重复指定")
    parser.add_argument("--buyer", default="", metavar="关键词", help="筛选购买方名称或税号")
    parser.add_argument("--seller", default="", metavar="关键词", help="筛选销售方名称或税号")
    parser.add_argument("--from", dest="from_date", metavar="YYYY-MM-DD", help="从这一天起，包含该日")
    parser.add_argument("--to", dest="to_date", metavar="YYYY-MM-DD", help="到这一天止，包含该日")
    parser.add_argument("--only-issues", action="store_true", help="只列出有提醒的记录")
    parser.add_argument("--issue", action="append", default=[], metavar="问题代码", help="筛选问题代码，可指定多次")
    parser.add_argument("--format", choices=("text", "json", "csv", "xlsx"), help="输出格式，默认由输出文件后缀决定")
    parser.add_argument("-o", "--output", metavar="输出文件", help="例如 核对清单.xlsx、核对清单.json")
    return {"review": _review_command}


def _review_command(args: argparse.Namespace) -> int:
    from_date, to_date = _date(args.from_date), _date(args.to_date)
    if (args.from_date is not None and from_date is None) or (args.to_date is not None and to_date is None):
        print("错误：请使用真实的日期，例如 2026-01-01。", file=sys.stderr)
        return 2
    if from_date is not None and to_date is not None and from_date > to_date:
        print("错误：起始日期不能晚于结束日期。", file=sys.stderr)
        return 2
    unknown = [code for code in args.issue if code not in ISSUE_LABELS]
    if unknown:
        print(f"错误：未知问题代码 {unknown[0]}。可用代码：{', '.join(ISSUE_LABELS)}", file=sys.stderr)
        return 2
    suffix = Path(args.output).suffix.lower().lstrip(".") if args.output else ""
    output_format = args.format or {"json": "json", "csv": "csv", "xlsx": "xlsx"}.get(suffix, "text")
    if output_format == "xlsx" and (not args.output or suffix != "xlsx"):
        print("错误：导出 Excel 需要指定 .xlsx 输出文件。", file=sys.stderr)
        return 2
    if suffix in {"json", "csv", "xlsx"} and suffix != output_format:
        print("错误：输出文件后缀与指定的格式不一致。", file=sys.stderr)
        return 2

    filters = ReviewFilters(args.buyer, args.seller, from_date, to_date, tuple(args.issue), args.only_issues)
    report = read_review(args.paths, recursive=args.recursive, filters=filters, expected_buyers=args.expect_buyer)
    for path in report.missing:
        print(f"找不到 {path}", file=sys.stderr)
    if not report.sources:
        print("错误：没有找到 OFD 文件。若文件在子文件夹中，请加 -r。", file=sys.stderr)
        return 2
    if not args.output:
        _write_textual_report(report, output_format, sys.stdout)
        return 0
    target = output_path(args.output, report.sources)
    with atomic_output(target) as stream:
        if output_format == "xlsx":
            write_review_xlsx(report, stream)
        else:
            wrapper = io.TextIOWrapper(stream, encoding="utf-8-sig" if output_format == "csv" else "utf-8", newline="")
            try:
                _write_textual_report(report, output_format, wrapper)
                wrapper.flush()
            finally:
                wrapper.detach()
    print(f"已保存到 {target}", file=sys.stderr)
    return 0


def _write_textual_report(report: ReviewReport, output_format: str, stream: TextIO) -> None:
    if output_format == "json":
        json.dump(report.to_dict(), stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    elif output_format == "csv":
        write_review_csv(report, stream)
    else:
        stream.write(report_text(report))
