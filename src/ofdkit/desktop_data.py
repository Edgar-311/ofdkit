"""Read-only data operations shared by the desktop panels and their tests."""

from __future__ import annotations

import csv
import io
import os
import stat
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from importlib import resources
from pathlib import Path
from typing import Any, BinaryIO, Literal

from ._guard import PathGuard
from ._sources import ArchiveMember
from .batch import (
    AMOUNT_LABELS, COLUMNS, NO_INVOICE, InvoiceFile, _duplicate_key, _folder_files, _summarize, check_buyer,
    find_ofd_files, invoice_row, problems, read_invoice_files,
)
from .document import OFDDocument
from .errors import OFDError
from .export_output import atomic_output, output_path
from .invoice import parse_amount
from .markdown import escape
from .page_range import parse_page_range
from .report import _summary_text
from .review import _date as _review_date, _spreadsheet_safe, finding_text, review_invoices
from .xlsx import MONEY, _convert, _total_value, _write_invoices_xlsx


@dataclass(frozen=True)
class Preview:
    source: Path | None
    pages: tuple[str, ...]
    warning_count: int
    unreadable_pages: tuple[int, ...] = ()
    batch_label: str | None = None


@dataclass(frozen=True)
class TextHit:
    page: int
    line: int
    start: int
    end: int
    snippet: str


def read_preview(source: Path | bytes | BinaryIO) -> Preview:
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
ALL_MONTHS = "全部月份"
UNKNOWN_MONTH = "缺失或无效"
_REVIEW_WARNING_CODES = frozenset((
    "date_missing", "date_invalid", "number_missing",
    "line_amount_incomplete", "line_amount_mismatch", "line_tax_incomplete", "line_tax_mismatch",
))


@dataclass(frozen=True)
class ScannedOFD:
    path: Path
    guard: PathGuard
    identity: os.stat_result
    member: ArchiveMember | None = None

    @classmethod
    def capture(cls, path: Path, guard: PathGuard) -> ScannedOFD | None:
        path = path.absolute()
        try:
            identity = guard.check(path).stat()
        except OSError:
            return None
        return cls(path, guard, identity) if stat.S_ISREG(identity.st_mode) else None

    def matches(self, current: os.stat_result) -> bool:
        return (stat.S_ISREG(current.st_mode) and os.path.samestat(current, self.identity)
                and (current.st_size, current.st_mtime_ns) == (self.identity.st_size, self.identity.st_mtime_ns))

    def still_current(self) -> bool:
        try:
            return self.matches(self.guard.check(self.path).stat())
        except OSError:
            return False

    def read(self) -> Preview:
        # Check the original scan boundary and identity, then parse the checked handle itself.
        if not self.matches(self.guard.check(self.path).stat()):
            raise ValueError("文件已更改，请重新检查。")
        with self.guard.open(self.path) as stream:
            if not self.matches(os.fstat(stream.fileno())):
                raise ValueError("文件已更改，请重新检查。")
            preview = read_preview(self.member.read(stream) if self.member else stream)
            if not self.matches(os.fstat(stream.fileno())) or not self.still_current():
                raise ValueError("文件已更改，请重新检查。")
            if len(preview.unreadable_pages) == len(preview.pages):
                raise OFDError("没有可读取的页面。")
            return preview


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
    local_source: ScannedOFD | None = None
    local_unavailable: bool = False
    archive_ordinal: int | None = None
    # Scan-time address for copying only. Never infer it from a ZIP member label
    # or use it instead of the checks in ScannedOFD for opening a document.
    source_path: Path | None = None

    @property
    def label(self) -> str:
        return "、".join(self.statuses) or "无提醒"

    @property
    def issue_month(self) -> str | None:
        if self.result.invoice is None:  # Ordinary documents and read failures are not undated invoices.
            return None
        return self.date[:7] if _review_date(self.date) is not None else UNKNOWN_MONTH

    def preview(self) -> Preview:
        if self.local_source is None:
            raise ValueError("此来源仅显示位置，不可直接打开。")
        label = f"{self.file}（包内第 {self.archive_ordinal} 项）" if self.archive_ordinal is not None else self.file
        return replace(self.local_source.read(), batch_label=label)


_NESTED_SCOPE = "内层 ZIP 未展开，合计和导出不含其内容。"
_NESTED_HELP = "请将最外层 ZIP 解压到单独的文件夹，勾选“包含子文件夹”后检查这个新文件夹。"


@dataclass(frozen=True)
class Batch:
    sources: list[Path]
    results: list[InvoiceFile]
    exclude_duplicates: bool
    review: str
    rows: tuple[BatchRow, ...]
    read_failures: int
    review_group_sizes: dict[tuple[str, str], int]
    unchecked_zips: int = 0
    has_nested_zips: bool = False

    @property
    def count_text(self) -> str:
        if self.has_nested_zips and not self.rows:
            return "内层 ZIP 未展开，暂无可直接检查的记录"
        scope = "内层 ZIP 未展开。已查" if self.has_nested_zips else "整批"
        text = f"{scope} {len(self.rows)} 条，读取失败 {self.read_failures} 条"
        return text + (f"（含 {self.unchecked_zips} 个未能检查的 ZIP）" if self.unchecked_zips else "")


def _batch_row(result: InvoiceFile, directory: Path, local_source: ScannedOFD | None = None, *,
               local_unavailable: bool = False, archive_ordinal: int | None = None,
               source_path: Path | None = None) -> BatchRow:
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
    return BatchRow(result, label, issue_date, number, seller, buyer, total, parse_amount(total),
                    messages, tuple(statuses), key, local_source, local_unavailable, archive_ordinal, source_path)


def scan_batch(source: Path, recursive: bool, buyer: str, exclude_duplicates: bool, *,
               progress: Callable[[int, bool], None] | None = None) -> Batch:
    folder = source.is_dir()
    guard = PathGuard(source) if folder else None
    zip_issues: dict[Path, str] = {}
    if folder:
        files = _folder_files(source, recursive, zip_issues=zip_issues, include_ofd_packages=True)
    else:
        files, missing = find_ofd_files([source], recursive)
        if missing:
            raise ValueError(f"找不到 {missing[0]}。请重新选择。")
    if not files and not zip_issues:
        hint = "可以勾选“包含子文件夹”后重新检查。" if not recursive else ""
        raise ValueError(f"这个文件夹里没有找到 OFD 文件。{hint}")

    explicit_zip = not folder and source.suffix.lower() == ".zip"
    return _review_files(files, source if folder else source.parent, buyer, exclude_duplicates,
                         preview_guard=guard, explicit_zip=source if explicit_zip else None,
                         zip_issues=zip_issues, progress=progress)


def review_one_file(source: Path) -> Batch:
    """Review exactly the reader's OFD; never discover files or expand its directory."""
    if source.suffix.lower() != ".ofd":
        raise ValueError("请选择一个 OFD 文件。")
    return _review_files([source], source.parent, "", False)


def _review_files(files: list[Path], directory: Path, buyer: str, exclude_duplicates: bool, *,
                  preview_guard: PathGuard | None = None, explicit_zip: Path | None = None,
                  zip_issues: dict[Path, str] | None = None,
                  progress: Callable[[int, bool], None] | None = None) -> Batch:
    direct = {p: ScannedOFD.capture(p, preview_guard) for p in files
              if preview_guard is not None and p.suffix.lower() == ".ofd"}
    # Keep outer ZIPs separate: a missing receipt must never open the whole
    # archive as a document. Folder entries share the selected folder boundary.
    archives = {p: ScannedOFD.capture(p, preview_guard) for p in files
                if preview_guard is not None and p.suffix.lower() == ".zip"}
    if explicit_zip is not None:
        archives[explicit_zip] = ScannedOFD.capture(explicit_zip, PathGuard(directory))
    origins: list[Path] = []
    members: list[ArchiveMember | None] | None = [] if any(archives.values()) else None
    count = 0

    def recorded() -> None:
        nonlocal count
        count += 1
        if progress is not None:
            progress(count, False)

    nested_sources: set[Path] = set()
    results = read_invoice_files(files, origins=origins, archive_members=members, _nested_sources=nested_sources,
                                 on_record=recorded if progress is not None else None)
    # A failed folder probe is one archive, not a guessed number of invoices.
    # Keep its path protected on export, without reopening it or reading members.
    if zip_issues:
        files = [*files, *zip_issues]
        for path, reason in zip_issues.items():
            results.append(InvoiceFile(str(path), error=reason))
            origins.append(path)
            if members is not None:
                members.append(None)
            recorded()
    if progress is not None:
        progress(len(results), True)  # Only now have all files and archive members been read.
    if buyer:
        check_buyer(results, [buyer])
    # Add checks that the original batch report does not perform. The desktop
    # details and both exports then carry the same explanations.
    for reviewed in review_invoices(results).rows:
        result = reviewed.result
        extra = [finding_text(item) for item in reviewed.findings if item.code in _REVIEW_WARNING_CODES]
        if result.invoice is not None and extra:
            result.invoice = replace(result.invoice, warnings=[*result.invoice.warnings, *extra])
    # Never offer a file that changed between discovery and completion of the batch read.
    stable = {p: ref for p, ref in direct.items() if ref is not None and ref.still_current()}
    stable_archives = {p: ref for p, ref in archives.items() if ref is not None and ref.still_current()}
    rows = []
    for index, (result, origin) in enumerate(zip(results, origins, strict=True)):
        member = members[index] if members is not None else None
        source = stable.get(origin)
        unavailable = (origin in direct and source is None) or (explicit_zip is not None and member is None)
        if member is not None:
            # Origin is the real scanned input, not a name derived from the row label.
            archive = stable_archives.get(origin)
            if (archive is not None and archive.matches(member.archive_stat) and member.digest is not None
                    and result.error in (None, NO_INVOICE)):
                source = replace(archive, member=member)
            else:
                unavailable = True
        rows.append(_batch_row(result, directory, source, local_unavailable=unavailable,
                               archive_ordinal=member.ordinal if member is not None else None,
                               source_path=origin.absolute() if preview_guard is not None or explicit_zip is not None else None))
    totals, actions = _summarize(results, exclude_duplicates=exclude_duplicates, for_report=True)
    # Keep the full-scan verdict, not a chosen representative or an amount from hidden rows.
    review_sizes = Counter(key for i, action in actions.items()
                           if action == "review" and (key := _duplicate_key(results[i])) is not None)
    review = _desktop_summary(totals) if results else "暂无可直接检查的记录。"
    if nested_sources:
        # Only the explicit whole-batch view lists affected outer archives.
        labels = [str(path.relative_to(directory)) for path in sorted(nested_sources)]
        review = f"{_NESTED_SCOPE}{_NESTED_HELP}\n{review}\n涉及的外层 ZIP：\n" + "\n".join(labels)
    if zip_issues:
        review += f"\n有 {len(zip_issues)} 个 ZIP 无法确认内容，未计入金额。点“只看读取失败”查看文件位置。"
    return Batch(files, results, exclude_duplicates, review, tuple(rows), totals["errors"], review_sizes,
                 unchecked_zips=len(zip_issues) if zip_issues else 0, has_nested_zips=bool(nested_sources))


def scan_invoice_sample(buyer: str, exclude_duplicates: bool) -> Batch:
    """Run the ordinary batch workflow on bundled synthetic documents, offline."""
    resource = resources.files("ofdkit").joinpath("samples").joinpath("invoice-practice.zip")
    with resources.as_file(resource) as source:
        # A bundled resource is not a user-selected local ZIP and never receives member receipts.
        batch = _review_files([source], source.parent, buyer, exclude_duplicates)
        # Demo workbooks are shareable: include the member name, not the local install path.
        for result in batch.results:
            result.file = Path(result.file).relative_to(source).as_posix()
    return replace(batch, rows=tuple(_batch_row(result, Path(".")) for result in batch.results))


def month_choices(rows: Sequence[BatchRow]) -> tuple[str, ...]:
    """Offer months from the whole scan, independent of the other filters."""
    months = {month for row in rows if (month := row.issue_month) is not None}
    unknown = (UNKNOWN_MONTH,) if UNKNOWN_MONTH in months else ()
    return (ALL_MONTHS, *sorted(months - {UNKNOWN_MONTH}, reverse=True), *unknown)


def select_batch_rows(
    rows: Sequence[BatchRow], *, status: str = "全部记录", query: str = "", month: str = ALL_MONTHS,
    sort: BatchColumn | None = None, reverse: bool = False,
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

    filtered = [row for row in rows if status_matches(row) and needle in row.search_key
                and (month == ALL_MONTHS or row.issue_month == month)]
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


def _partial_review(batch: Batch, results: Sequence[InvoiceFile]) -> frozenset[tuple[str, str]]:
    if not batch.review_group_sizes:
        return frozenset()
    counts = Counter(_duplicate_key(result) for result in results)
    return frozenset(key for key, size in batch.review_group_sizes.items() if 0 < counts[key] < size)


def _desktop_summary(totals: dict[str, Any]) -> str:
    values = {field: _total_value(totals, field) for field in AMOUNT_LABELS}
    if totals["duplicates"] and not totals["duplicate_review_groups"] and "duplicates_excluded" not in totals:
        values["reference"] = totals["total_amount_sum_without_duplicates"]
    amounts = {}
    more_digits = False
    for name, value in values.items():
        cached = _convert(value, MONEY)
        if value is None:
            amounts[name] = "无可计入数值"
        elif cached is None:  # The workbook preserves non-plain decimals as text.
            amounts[name] = f"{value}（Excel 按文本保存）"
        else:
            # Pad to cents, but never round the export cache to a different value.
            whole, _, fraction = format(Decimal(cached), ",f").partition(".")
            fraction = fraction.rstrip("0")
            more_digits |= len(fraction) > 2
            amounts[name] = f"{whole}.{fraction.ljust(2, '0')} 元"
    text = _summary_text(totals, desktop_amounts=amounts)
    if more_digits:
        text += "\n此处保留合计原值，Excel 界面可能只显示两位小数。"
    return text


def filtered_summary(batch: Batch, rows: Sequence[BatchRow]) -> str:
    """Summarize exactly the rows in a filtered Excel export, without writing a file."""
    notice = _NESTED_SCOPE + "\n" if batch.has_nested_zips else ""
    if not rows:
        return notice + (_NESTED_HELP if not batch.rows else "没有匹配的记录。请修改或清除筛选条件。")
    results = [row.result for row in rows]
    partial = _partial_review(batch, results)
    totals, actions = _summarize(results, exclude_duplicates=batch.exclude_duplicates, for_report=True,
                                 partial_review=partial)
    scope = "匹配所有已查记录。" if notice else "匹配整批记录。"
    if len(rows) < len(batch.rows):
        scope = "仅含筛选结果（所有匹配页），非整批。"
    lines = [notice + scope, _desktop_summary(totals)]
    if batch.read_failures > totals["errors"]:
        lines.append("筛选范围外另有读取失败，无法确认这些文件的开票月份，未计入合计。")
    if not totals["invoices"]:
        lines.append("没有可计入的发票数据。")
    elif batch.exclude_duplicates:
        groups = sum(action == "included" for action in actions.values())
        if groups:
            lines.append(f"已开启排重：{groups} 组一致副本各计一次。")
    if partial:
        lines.append("另有同号记录在筛选范围外，未计入本次合计。")
    return "\n".join(lines)


def _desktop_results(batch: Batch, rows: Sequence[BatchRow], *, xlsx: bool) -> list[InvoiceFile]:
    """Export labels, not local paths. Never change scan results or the paths used for input checks."""
    # A ZIP can contain multiple entries with the same label. Filtering must
    # not lose their original positions, even if only one of them is exported.
    members = Counter(row.file for row in batch.rows if row.archive_ordinal is not None)
    results = []
    for row in rows:
        path = Path(row.file)
        label = path.name if path.anchor else row.file
        if row.archive_ordinal is not None and members[row.file] > 1:
            label += f"（包内第 {row.archive_ordinal} 项）"
        # Errors from the OS can quote full filenames, including escaped
        # Windows paths. Keep those diagnostics in the local review only.
        error = row.result.error
        if error and ("/" in error or "\\" in error):
            error = "请在本机查看读取失败详情。" if xlsx else "read failed; see desktop details"
        results.append(replace(row.result, file=label, error=error))
    return results


def save_batch(batch: Batch, destination: Path, rows: Sequence[BatchRow] | None = None, *,
               relative_sources: bool = False) -> Path:
    """Save all or matching rows; desktop exports opt into relative source labels."""
    path = output_path(destination, batch.sources)
    suffix = path.suffix.lower()
    if suffix not in (".xlsx", ".csv"):
        raise ValueError("请选择以 .xlsx 或 .csv 结尾的文件名。")
    if relative_sources:
        results = _desktop_results(batch, batch.rows if rows is None else rows, xlsx=suffix == ".xlsx")
    else:
        results = batch.results if rows is None else [row.result for row in rows]
    if not results:
        raise ValueError("没有可以导出的记录。")
    with atomic_output(path) as stream:
        if suffix == ".xlsx":
            partial_review = _partial_review(batch, results) if rows is not None else frozenset()
            _write_invoices_xlsx(results, stream, exclude_duplicates=batch.exclude_duplicates,
                                 partial_review=partial_review, partial_batch=len(results) < len(batch.results),
                                 unchecked_nested_zips=batch.has_nested_zips,
                                 hidden_read_failures=(rows is not None and batch.read_failures > sum(
                                     bool(r.error and r.error != NO_INVOICE) for r in results)))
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
