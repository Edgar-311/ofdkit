"""Read-only data operations shared by the desktop panels and their tests."""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from importlib import resources
from pathlib import Path
from typing import Literal

from .batch import (
    COLUMNS, NO_INVOICE, InvoiceFile, check_buyer, find_ofd_files, invoice_row, problems, read_invoice_files, report_totals,
)
from .document import OFDDocument
from .errors import OFDError
from .export_output import atomic_output, output_path
from .invoice import parse_amount
from .markdown import escape
from .page_range import parse_page_range
from .report import summary_text
from .review import _spreadsheet_safe, finding_text, review_invoices
from .xlsx import write_invoices_xlsx


@dataclass(frozen=True)
class Preview:
    source: Path | None
    pages: tuple[str, ...]
    warning_count: int
    unreadable_pages: tuple[int, ...] = ()


@dataclass(frozen=True)
class TextHit:
    page: int
    line: int
    start: int
    end: int
    snippet: str


def read_preview(source: Path | bytes) -> Preview:
    with OFDDocument(source) as document:
        pages = []
        unreadable = []
        for page in document.pages:
            if page.location is None:
                pages.append("")
                unreadable.append(page.index + 1)
                continue
            try:
                pages.append(page.text())
            except OFDError:
                pages.append("")
                unreadable.append(page.index + 1)
        path = source if isinstance(source, Path) else None
        return Preview(path, tuple(pages), len(unreadable) + len(document.warnings), tuple(unreadable))


def sample_preview() -> Preview:
    from .onboarding import sample_resource

    return read_preview(sample_resource().read_bytes())


def find_preview(
    preview: Preview, query: str, *, case_sensitive: bool = False, limit: int = 500
) -> tuple[list[TextHit], bool]:
    """Return (hits, truncated) with page and line positions for a cached preview."""
    from .document_tools import iter_line_hits

    hits = []
    for page_number, text in enumerate(preview.pages, start=1):
        for line, start, end, content in iter_line_hits(text, query, case_sensitive=case_sensitive):
            if len(hits) == limit:
                return hits, True
            left, right = max(0, start - 25), min(len(content), max(end, start + 1) + 65, start + 100)
            snippet = ("…" if left else "") + content[left:right] + ("…" if right < len(content) else "")
            hits.append(TextHit(page_number, line, start, end, snippet))
    return hits, False


def save_text(preview: Preview, destination: Path, page_spec: str = "") -> Path:
    path = output_path(destination, [preview.source] if preview.source else [])
    suffix = path.suffix.lower()
    if suffix not in (".txt", ".md"):
        raise ValueError("请选择以 .txt 或 .md 结尾的文件名。")
    pages = parse_page_range(page_spec, len(preview.pages)) if page_spec.strip() else range(1, len(preview.pages) + 1)
    selected = [(number, preview.pages[number - 1]) for number in pages]
    if suffix == ".md":
        contents = "\n\n".join(f"## 第 {number} 页\n\n{escape(text)}".rstrip() for number, text in selected)
    else:
        contents = "\n\n".join(text for _, text in selected)
    with atomic_output(path) as stream:
        stream.write(contents.encode("utf-8"))
    return path


BatchColumn = Literal["status", "date", "number", "seller", "amount", "file"]
FILTER_CHOICES = ("全部记录", "有提醒", "重复号码", "购买方不符", "数据提醒", "普通文档", "读取失败", "无提醒")
_REVIEW_WARNING_CODES = frozenset((
    "date_missing", "date_invalid", "number_missing",
    "line_amount_incomplete", "line_amount_mismatch", "line_tax_incomplete", "line_tax_mismatch",
))


@dataclass(frozen=True)
class BatchRow:
    result: InvoiceFile
    file: str
    date: str
    number: str
    seller: str
    buyer: str
    total: str
    amount: Decimal | None
    messages: tuple[str, ...]
    statuses: tuple[str, ...]
    search_key: str

    @property
    def label(self) -> str:
        return "、".join(self.statuses) or "无提醒"


@dataclass(frozen=True)
class Batch:
    sources: list[Path]
    results: list[InvoiceFile]
    exclude_duplicates: bool
    review: str
    rows: tuple[BatchRow, ...]
    read_failures: int

    @property
    def count_text(self) -> str:
        return f"整批 {len(self.rows)} 条，读取失败 {self.read_failures} 条"


def _batch_row(result: InvoiceFile, directory: Path) -> BatchRow:
    invoice = result.invoice
    path = Path(result.file)
    label = str(path.relative_to(directory)) if path.is_relative_to(directory) else str(path)
    messages = tuple(problems(result))
    statuses = []
    if result.error == NO_INVOICE:
        statuses.append("普通文档")
    elif result.error:
        statuses.append("读取失败")
    else:
        if result.duplicate:
            statuses.append("重复号码")
        if result.buyer_mismatch:
            statuses.append("购买方不符")
        if len(messages) > int(result.duplicate) + len(result.buyer_mismatch):
            statuses.append("数据提醒")
    issue_date = (invoice.issue_date or "") if invoice else ""
    number = (invoice.invoice_number or "") if invoice else ""
    seller = (invoice.seller.name or "") if invoice else ""
    buyer = (invoice.buyer.name or "") if invoice else ""
    total = (invoice.total_amount or "") if invoice else ""
    key = "\n".join((label, number, seller, buyer, issue_date, total, *messages, *statuses)).casefold()
    return BatchRow(result, label, issue_date, number, seller, buyer, total, parse_amount(total), messages, tuple(statuses), key)


def scan_batch(source: Path, recursive: bool, buyer: str, exclude_duplicates: bool) -> Batch:
    files, missing = find_ofd_files([source], recursive)
    if missing:
        raise ValueError(f"找不到 {missing[0]}。请重新选择。")
    if not files:
        hint = "可以勾选“包含子文件夹”后重新检查。" if not recursive else ""
        raise ValueError(f"这个文件夹里没有找到 OFD 文件。{hint}")

    return _review_files(files, source if source.is_dir() else source.parent, buyer, exclude_duplicates)


def review_one_file(source: Path) -> Batch:
    """Review exactly the reader's OFD; never discover files or expand its directory."""
    if source.suffix.lower() != ".ofd":
        raise ValueError("请选择一个 OFD 文件。")
    return _review_files([source], source.parent, "", False)


def _review_files(files: list[Path], directory: Path, buyer: str, exclude_duplicates: bool) -> Batch:
    results = read_invoice_files(files)
    if buyer:
        check_buyer(results, [buyer])
    # Add checks that the original batch report does not perform. The desktop
    # details and both exports then carry the same explanations.
    for reviewed in review_invoices(results).rows:
        result = reviewed.result
        extra = [finding_text(item) for item in reviewed.findings if item.code in _REVIEW_WARNING_CODES]
        if result.invoice is not None and extra:
            result.invoice = replace(result.invoice, warnings=[*result.invoice.warnings, *extra])
    rows = tuple(_batch_row(result, directory) for result in results)
    totals = report_totals(results, exclude_duplicates=exclude_duplicates)
    return Batch(files, results, exclude_duplicates, summary_text(totals), rows, totals["errors"])


def scan_invoice_sample(buyer: str, exclude_duplicates: bool) -> Batch:
    """Run the ordinary batch workflow on bundled synthetic documents, offline."""
    resource = resources.files("ofdkit").joinpath("samples").joinpath("invoice-practice.zip")
    with resources.as_file(resource) as source:
        batch = scan_batch(source, False, buyer, exclude_duplicates)
        # Demo workbooks are shareable: include the member name, not the local install path.
        for result in batch.results:
            result.file = Path(result.file).relative_to(source).as_posix()
    return replace(batch, rows=tuple(_batch_row(result, Path(".")) for result in batch.results))


def select_batch_rows(
    rows: Sequence[BatchRow], *, status: str = "全部记录", query: str = "", sort: BatchColumn | None = None, reverse: bool = False
) -> list[BatchRow]:
    """Filter without changing batch findings. Blank or invalid amounts/dates sort last."""
    needle = query.strip().casefold()

    def status_matches(row: BatchRow) -> bool:
        if status == "全部记录":
            return True
        if status == "有提醒":
            return bool(row.messages)
        if status == "无提醒":
            return not row.messages
        return status in row.statuses

    filtered = [row for row in rows if status_matches(row) and needle in row.search_key]
    if sort is None:
        return filtered

    def sort_value(row: BatchRow) -> Decimal | date | str | None:
        if sort == "amount":
            return row.amount
        if sort == "date":
            try:
                return date.fromisoformat(row.date)
            except ValueError:
                return None
        if sort == "status":
            return row.label
        return getattr(row, sort).casefold() or None

    known = []
    missing = []
    for row in filtered:
        value = sort_value(row)
        if value is None:
            missing.append(row)
        else:
            known.append((value, row))
    known.sort(key=lambda item: item[0], reverse=reverse)
    return [row for _, row in known] + missing


def save_batch(batch: Batch, destination: Path, rows: Sequence[BatchRow] | None = None) -> Path:
    """Save all inputs or all matching rows, keeping source paths guarded in both cases."""
    path = output_path(destination, batch.sources)
    suffix = path.suffix.lower()
    if suffix not in (".xlsx", ".csv"):
        raise ValueError("请选择以 .xlsx 或 .csv 结尾的文件名。")
    results = batch.results if rows is None else [row.result for row in rows]
    if not results:
        raise ValueError("没有可以导出的记录。")
    with atomic_output(path) as stream:
        if suffix == ".xlsx":
            write_invoices_xlsx(results, stream, exclude_duplicates=batch.exclude_duplicates)
        else:
            text = io.TextIOWrapper(stream, newline="", encoding="utf-8-sig")
            try:
                writer = csv.DictWriter(text, fieldnames=COLUMNS)
                writer.writeheader()
                for result in results:
                    row = invoice_row(result)
                    writer.writerow({
                        name: value if name in ("amount_without_tax", "tax_amount", "total_amount")
                        and parse_amount(value) is not None else _spreadsheet_safe(value)
                        for name, value in row.items()
                    })
            finally:
                text.detach()
    return path
