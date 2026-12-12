"""Many files at once: find OFD files, also inside ZIP archives, and read their invoices.

The tax authority's e-invoice service hands out many invoices as one ZIP archive, so an
archive counts as a folder: each ``.ofd`` file inside it becomes its own result, named
after the archive and its path inside it (``下载.zip/发票1.ofd``).
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from ._guard import PathGuard
from ._sources import (
    ARCHIVE_ENTRY_LIMIT, EMPTY_ARCHIVE, MAX_ARCHIVE_MEMBER_SIZE, UNREADABLE_ARCHIVE,
    ArchiveMember, has_ofd_members, iter_document_inputs, open_document_source,
)
from .errors import OFDError
from .invoice import AMOUNT_FIELDS, NOT_A_NUMBER, Invoice, LineItem, parse_amount

COLUMNS = [
    "file",
    "invoice_number",
    "invoice_code",
    "invoice_type",
    "issue_date",
    "buyer_name",
    "buyer_tax_id",
    "seller_name",
    "seller_tax_id",
    "amount_without_tax",
    "tax_amount",
    "total_amount",
    "items",
    "item_names",
    "warnings",
    "error",
]

NO_INVOICE = "no invoice data"
DUPLICATE = "duplicate invoice number"
BUYER_MISMATCH = "buyer is not"


@dataclass
class InvoiceFile:
    """One OFD file read by :func:`read_invoices`."""

    #: The file's path. For a file inside a ZIP archive, the archive's path joined with
    #: the file's path inside it.
    file: str
    #: The invoice, or None when the file could not be read or holds no invoice data.
    invoice: Invoice | None = None
    #: Why there is no invoice.
    error: str | None = None
    #: Another file has the same invoice number (and invoice code, for older invoices).
    duplicate: bool = False
    #: Expected buyer names or tax IDs (see :func:`check_buyer`) this invoice does not match.
    buyer_mismatch: list[str] = field(default_factory=list)


def read_invoices(
    paths: str | Path | Iterable[str | Path], recursive: bool = False, buyer: Sequence[str] = ()
) -> list[InvoiceFile]:
    """Read every OFD file in ``paths``: files, folders and ZIP archives of OFD files.

    Folders are searched for ``.ofd`` files and for ZIP archives that contain some;
    ``recursive`` also searches their subfolders. With ``buyer`` (company names or tax
    IDs), invoices made out to someone else are noted, see :func:`check_buyer`. Raises
    FileNotFoundError if a path does not exist.
    """
    if isinstance(paths, (str, Path)):
        paths = [paths]
    files, missing = find_ofd_files(paths, recursive)
    if missing:
        raise FileNotFoundError(f"{missing[0]} does not exist")
    results = read_invoice_files(files)
    check_buyer(results, buyer)
    return results


def find_ofd_files(
    paths: Iterable[str | Path], recursive: bool = False, guard: PathGuard | None = None
) -> tuple[list[Path], list[str]]:
    """Files to read in ``paths``, plus the paths that do not exist.

    Files given directly are always kept. In folders, ``.ofd`` files are kept, and
    ``.zip`` files that contain at least one ``.ofd`` file. With ``guard``, anything whose
    real location is outside the guard's folder is left out (and noted in
    ``guard.refused``), and links to folders outside it are not followed.
    """
    found: list[Path] = []
    missing: list[str] = []
    for raw in paths:
        path = Path(raw)
        if guard is not None and path.exists() and not guard.inside(path):
            guard.refused.append(str(path))
        elif path.is_dir():
            found.extend(_folder_files(path, recursive, guard))
        elif path.exists():
            found.append(path)
        else:
            missing.append(str(raw))
    return found, missing


def _folder_files(
    path: Path, recursive: bool, guard: PathGuard | None = None, *, zip_issues: dict[Path, str] | None = None,
    include_ofd_packages: bool = False,
) -> list[Path]:
    """One discovery pass; only desktop batch review asks for uninspected ZIPs."""
    if guard is not None:
        candidates = list(guard.walk(path, recursive))
    else:
        candidates = [p for p in (path.rglob("*") if recursive else path.glob("*")) if p.is_file()]
    found = []
    for candidate in sorted(candidates):
        suffix = candidate.suffix.lower()
        if suffix == ".ofd" or (suffix == ".zip" and has_ofd_members(
            candidate, guard, issues=zip_issues, include_ofd_package=include_ofd_packages,
            include_nested=zip_issues is not None,
        )):
            found.append(candidate)
    return found


def read_invoice_files(
    files: Sequence[Path], limit: int | None = None, guard: PathGuard | None = None, *, origins: list[Path] | None = None,
    archive_members: list[ArchiveMember | None] | None = None, on_record: Callable[[], None] | None = None,
    _nested_sources: set[Path] | None = None,
) -> list[InvoiceFile]:
    """Read the files found by :func:`find_ofd_files`, expanding ZIP archives.

    With ``limit``, stop after that many OFD files. With ``guard``, every file is opened
    through it, so one that leads outside its folder is refused even if it changed after
    it was found. The desktop's optional ``_nested_sources`` records outer archives
    with uninspected ZIP entries instead of treating a ZIP-only container as empty.
    """
    results: list[InvoiceFile] = []
    for path in files:
        remaining = None if limit is None else limit - len(results)
        if remaining is not None and remaining <= 0:
            break
        group = _read_path(Path(path), remaining, guard, archive_members, on_record, _nested_sources)
        if origins is not None:  # Real discovery inputs, never the combined archive/member display labels.
            origins.extend([Path(path)] * len(group))
        results.extend(group)
    keys = Counter(key for key in map(_duplicate_key, results) if key)
    for result in results:
        key = _duplicate_key(result)
        result.duplicate = bool(key) and keys[key] > 1
    return results


def invoice_rows(files: Sequence[Path]) -> list[dict[str, Any]]:
    """One row per OFD file, with the columns in :data:`COLUMNS`."""
    return [invoice_row(result) for result in read_invoice_files(files)]


def invoice_row(result: InvoiceFile | Path) -> dict[str, Any]:
    """A result as a flat row with the columns in :data:`COLUMNS`."""
    if not isinstance(result, InvoiceFile):  # a path, as in ofdkit 0.1
        result = _read_one(str(result), result)
    row: dict[str, Any] = dict.fromkeys(COLUMNS, "")
    row["file"] = result.file
    row["error"] = result.error or ""
    invoice = result.invoice
    if invoice is not None:
        warnings = [
            *invoice.warnings,
            *([DUPLICATE] if result.duplicate else []),
            *(f"{BUYER_MISMATCH} {expected}" for expected in result.buyer_mismatch),
        ]
        row.update(
            {
                "invoice_number": invoice.invoice_number or "",
                "invoice_code": invoice.invoice_code or "",
                "invoice_type": invoice.invoice_type or "",
                "issue_date": invoice.issue_date or "",
                "buyer_name": invoice.buyer.name or "",
                "buyer_tax_id": invoice.buyer.tax_id or "",
                "seller_name": invoice.seller.name or "",
                "seller_tax_id": invoice.seller.tax_id or "",
                "amount_without_tax": invoice.amount_without_tax or "",
                "tax_amount": invoice.tax_amount or "",
                "total_amount": invoice.total_amount or "",
                "items": len(invoice.items),
                "item_names": item_names(invoice),
                "warnings": "; ".join(warnings),
            }
        )
    return row


def item_names(invoice: Invoice, limit: int | None = None) -> str:
    """Distinct names of the invoice's line items joined with ；, such as ``*餐饮服务*餐费``.

    With ``limit``, at most that many names are shown, followed by 等 when there are more.
    """
    names = list(dict.fromkeys(item.name for item in invoice.items if item.name))
    if limit is not None and len(names) > limit:
        return "；".join(names[:limit]) + "等"
    return "；".join(names)


_TAX_ID = re.compile(r"(?=.*\d)[0-9A-Z]{15,20}")


def check_buyer(results: Sequence[InvoiceFile], expected: Sequence[str]) -> None:
    """Note the invoices whose buyer is not ``expected`` in :attr:`InvoiceFile.buyer_mismatch`.

    Each expected value is a company name or a tax ID (统一社会信用代码, 15 to 20 letters
    and digits). Names are compared without spaces, case or full-width brackets.
    """
    for result in results:
        if result.invoice is not None:
            result.buyer_mismatch = buyer_mismatch(result.invoice, expected)


def buyer_mismatch(invoice: Invoice, expected: Sequence[str]) -> list[str]:
    """The expected buyer names or tax IDs that ``invoice`` does not match."""
    missed = []
    for value in expected:
        if not value.strip():
            continue
        if _is_tax_id(value):
            matched = _normal_tax_id(invoice.buyer.tax_id or "") == _normal_tax_id(value)
        else:
            matched = _normal_name(invoice.buyer.name or "") == _normal_name(value)
        if not matched:
            missed.append(value.strip())
    return missed


def _is_tax_id(value: str) -> bool:
    return bool(_TAX_ID.fullmatch(_normal_tax_id(value)))


def _normal_tax_id(value: str) -> str:
    return re.sub(r"\s+", "", value).upper()


def _normal_name(value: str) -> str:
    return re.sub(r"\s+", "", value).replace("（", "(").replace("）", ")").casefold()


#: Chinese names of the invoice-level amounts, for people.
AMOUNT_LABELS = {"amount_without_tax": "金额", "tax_amount": "税额", "total_amount": "价税合计"}

_TOTALS_WARNING = re.compile(r"amount_without_tax \+ tax_amount != total_amount \((.*) \+ (.*) != (.*)\)")


def problems(result: InvoiceFile) -> list[str]:
    """What is wrong with a result, in Chinese, for people reading a summary."""
    if result.error == NO_INVOICE:
        return ["不是发票（没有发票数据）"]
    if result.error == EMPTY_ARCHIVE:
        return ["压缩包里没有 OFD 文件"]
    if result.error == UNREADABLE_ARCHIVE:
        return ["无法确认 ZIP 内容，未计入金额。请检查读取权限或重新下载后再检查。"]
    if result.error == ARCHIVE_ENTRY_LIMIT:
        return ["ZIP 条目数超过读取上限，无法确认 ZIP 内容，未计入金额。请分成较小的包再检查。"]
    if result.error and result.error.startswith("not an OFD file"):
        return [f"读不出来：不是 OFD 文件，或者文件已损坏（{result.error}）"]
    if result.error:
        return [f"读不出来：{result.error}"]
    found = []
    if result.duplicate:
        found.append("发票号码重复")
    invoice = result.invoice
    for expected in result.buyer_mismatch:
        tax_id = _is_tax_id(expected)
        actual = (invoice.buyer.tax_id if tax_id else invoice.buyer.name) if invoice else None
        label = "购买方税号" if tax_id else "购买方"
        found.append(f"{label}不是 {expected}（发票上是 {actual or '空的'}）")
    for attribute in AMOUNT_FIELDS if invoice else []:
        value = getattr(invoice, attribute)
        if value is None:
            found.append(f"缺少{AMOUNT_LABELS[attribute]}")
        elif parse_amount(value) is None:
            found.append(f"{AMOUNT_LABELS[attribute]}不是数字（“{value}”）")
    for warning in invoice.warnings if invoice else []:
        if f" {NOT_A_NUMBER}: " in warning:
            continue  # said above, in Chinese
        match = _TOTALS_WARNING.fullmatch(warning)
        found.append(f"金额 + 税额 ≠ 价税合计（{match[1]} + {match[2]} ≠ {match[3]}）" if match else warning)
    return found


def summary(
    results: Sequence[InvoiceFile | dict[str, Any]], *, exclude_duplicates: bool = False
) -> dict[str, Any]:
    """Counts and sums over the results (or rows from :func:`invoice_rows`).

    By default, ``total_amount_sum`` adds every invoice and the alternative
    ``total_amount_sum_without_duplicates`` counts the first row per invoice identity.
    With ``exclude_duplicates``, all three sums and ``not_summed`` use the reviewed
    rows: repeated rows are left out only when the whole group agrees on the
    compared fields and has three numeric amounts. Both total-amount keys then
    represent that same selection. ``duplicates_excluded`` counts left-out rows
    and ``duplicate_review_groups`` counts groups left in for manual review.

    ``not_summed`` counts missing and non-numeric amounts separately for each sum.
    The results themselves and all file counts are unchanged by this option.
    This machine summary compares flat columns only. Use :func:`report_totals`
    on the original results to include per-line comparisons as in Excel.
    """
    return _summarize(results, exclude_duplicates=exclude_duplicates)[0]


_DuplicateAction = Literal["included", "excluded", "review"]
# A difference in any of these fields is a reason to keep the full group. The
# same comparison works for InvoiceFile objects and exported invoice_rows.
_DUPLICATE_FIELDS = ("invoice_type", "issue_date", "items", "item_names")


def _review_text(value: str | None) -> str:
    return "".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def _line_values(item: LineItem) -> tuple[str, Decimal | None, Decimal | None]:
    """Same ordered line comparison in review findings and human totals."""
    return _review_text(item.name), parse_amount(item.amount), parse_amount(item.tax_amount)


def _tax_label(item: LineItem) -> tuple[str, str] | None:
    """Only compare explicit labels literally. Neither a blank nor a label means numeric zero."""
    tax, rate = (item.tax_amount or "").strip(), (item.tax_rate or "").strip()
    labels = ("免税", "不征税")
    if (tax in labels and rate in ("", tax)) or (rate in labels and tax in ("", "***")):
        return tax, rate
    return None


def _duplicate_signature(row: dict[str, Any], invoice: Invoice | None = None) -> tuple[Any, ...] | None:
    amounts = tuple(parse_amount(str(row[column])) for column in AMOUNT_FIELDS)
    if None in amounts:
        return None
    # No lines on either copy: retain the invoice-level comparison. A line
    # that exists but cannot be compared must not confirm a duplicate.
    lines = []
    for item in invoice.items if invoice else ():
        name, amount, tax = _line_values(item)
        tax_key = tax if tax is not None else _tax_label(item)
        if not name or amount is None or tax_key is None:
            return None
        lines.append((name, amount, tax_key))
    return (
        *amounts,
        *(_normal_name(str(row.get(f"{party}_name") or "")) for party in ("buyer", "seller")),
        *(_normal_tax_id(str(row.get(f"{party}_tax_id") or "")) for party in ("buyer", "seller")),
        *(row.get(column) for column in _DUPLICATE_FIELDS),
        tuple(lines),
    )


def _summarize(
    results: Sequence[InvoiceFile | dict[str, Any]], *, exclude_duplicates: bool, for_report: bool = False,
    partial_review: frozenset[tuple[str, str]] = frozenset(),
) -> tuple[dict[str, Any], dict[int, _DuplicateAction]]:
    """Human reports also check duplicate groups when every row is included by default."""
    rows = [result if isinstance(result, dict) else invoice_row(result) for result in results]

    def signature_at(index: int) -> tuple[Any, ...] | None:
        result = results[index] if for_report else None
        invoice = result.invoice if isinstance(result, InvoiceFile) else None
        return _duplicate_signature(rows[index], invoice)

    invoice_indexes = [index for index, row in enumerate(rows) if not row["error"]]
    invoices = [rows[index] for index in invoice_indexes]
    groups: dict[tuple[str, str], list[int]] = {}
    for index in invoice_indexes:
        row = rows[index]
        if row["invoice_number"]:
            key = (row["invoice_code"], row["invoice_number"])
            groups.setdefault(key, []).append(index)
    repeated = sum(len(group) - 1 for group in groups.values())
    actions: dict[int, _DuplicateAction] = {}
    review_count = 0
    if exclude_duplicates or for_report:
        for key, group in groups.items():
            # Filtering a report cannot clear a conflict already seen in the full batch.
            if key in partial_review:
                actions.update(dict.fromkeys(group, "review"))
                review_count += 1
                continue
            if len(group) < 2:
                continue
            first, *others = group
            signature = signature_at(first)
            if signature is None or any(signature_at(index) != signature for index in others):
                actions.update(dict.fromkeys(group, "review"))
                review_count += 1
            else:
                actions[first] = "included"
                actions.update(dict.fromkeys(others, "excluded"))
        excluded = {index for index, action in actions.items() if action == "excluded"}
        unique = [rows[index] for index in invoice_indexes if index not in excluded]
        selected = unique if exclude_duplicates else invoices
    else:
        excluded = set()
        selected = invoices
        after_first = {index for group in groups.values() for index in group[1:]}
        unique = [rows[index] for index in invoice_indexes if index not in after_first]

    def total(column: str, selected: list[dict[str, Any]]) -> str:
        values = (parse_amount(str(row[column])) for row in selected if row[column] != "")
        return str(sum((value for value in values if value is not None), Decimal(0)))

    not_summed = {
        column: {
            "missing": sum(1 for row in selected if row[column] == ""),
            "invalid": sum(1 for row in selected if row[column] != "" and parse_amount(str(row[column])) is None),
        }
        for column in AMOUNT_FIELDS
    }

    totals = {
        "files": len(rows),
        "invoices": len(invoices),
        "without_invoice_data": sum(1 for row in rows if row["error"] == NO_INVOICE),
        "errors": sum(1 for row in rows if row["error"] and row["error"] != NO_INVOICE),
        "duplicates": repeated,
        "buyer_mismatches": sum(1 for row in invoices if BUYER_MISMATCH in row["warnings"]),
        "amount_without_tax_sum": total("amount_without_tax", selected),
        "tax_amount_sum": total("tax_amount", selected),
        "total_amount_sum": total("total_amount", selected),
        "total_amount_sum_without_duplicates": total("total_amount", unique),
        "not_summed": not_summed,
    }
    if exclude_duplicates:
        totals.update(duplicates_excluded=len(excluded), duplicate_review_groups=review_count)
    elif for_report:
        totals["duplicate_review_groups"] = review_count
    return totals, actions


def report_totals(results: Sequence[InvoiceFile], *, exclude_duplicates: bool = False) -> dict[str, Any]:
    """Totals for display; unlike the default machine summary, compare each duplicate group."""
    return _summarize(results, exclude_duplicates=exclude_duplicates, for_report=True)[0]


def _read_path(path: Path, limit: int | None = None, guard: PathGuard | None = None,
               archive_members: list[ArchiveMember | None] | None = None, on_record: Callable[[], None] | None = None,
               nested_sources: set[Path] | None = None) -> list[InvoiceFile]:
    results = []
    for item in iter_document_inputs(path, limit, guard, member_size_limit=MAX_ARCHIVE_MEMBER_SIZE,
                                     capture_members=archive_members is not None, nested_sources=nested_sources):
        if archive_members is not None:
            archive_members.append(item.receipt)
        if item.source is None:
            results.append(InvoiceFile(item.file, error=item.error))
        else:
            results.append(_read_one(item.file, item.source, guard))
        if on_record is not None:
            on_record()  # One completed result, including ordinary documents and read failures.
    return results


def _read_one(label: str, source: Path | bytes, guard: PathGuard | None = None) -> InvoiceFile:
    try:
        with open_document_source(source, guard) as document:
            invoice = document.invoice()
    except (OFDError, OSError) as exc:
        return InvoiceFile(label, error=str(exc))
    if invoice is None:
        return InvoiceFile(label, error=NO_INVOICE)
    return InvoiceFile(label, invoice=invoice)


def _duplicate_key(result: InvoiceFile) -> tuple[str, str] | None:
    """Older invoices are unique only by code and number together; 数电票 have no code."""
    invoice = result.invoice
    if invoice is None or not invoice.invoice_number:
        return None
    return (invoice.invoice_code or "", invoice.invoice_number)
