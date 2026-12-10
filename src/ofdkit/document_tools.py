"""Literal search and structured page extraction for OFD text."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

from ._guard import PathGuard
from ._sources import EMPTY_ARCHIVE, iter_document_inputs, open_document_source
from .batch import find_ofd_files
from .document import OFDDocument
from .errors import OFDError
from .export_output import atomic_output, output_path
from .markdown import escape
from .page_range import parse_page_range

MAX_QUERY_LENGTH = 256


class PageSelectionError(ValueError):
    """The requested pages do not exist or exceed the caller's limit."""

    def __init__(self, message: str, hint_zh: str) -> None:
        super().__init__(message)
        self.hint_zh = hint_zh


def iter_line_hits(text: str, query: str, *, case_sensitive: bool = False) -> Iterator[tuple[int, int, int, str]]:
    """Yield line number, start, exclusive end, and line, without changing text offsets."""
    if not query.strip() or "\n" in query or "\r" in query:
        return
    pattern = re.compile(re.escape(query), 0 if case_sensitive else re.IGNORECASE)
    for number, line in enumerate(text.split("\n"), start=1):
        for match in pattern.finditer(line):
            yield number, match.start(), match.end(), line


def extract_pages(
    document: OFDDocument, *, selection: str | None = None, include_runs: bool = False, max_pages: int | None = None,
) -> dict[str, Any]:
    """Return base-page data, with optional positioned runs, using original 1-based numbers."""
    page_count = len(document.pages)
    try:
        numbers = range(1, page_count + 1) if selection is None else parse_page_range(selection, page_count)
    except ValueError as exc:
        raise PageSelectionError(f"Invalid page selection; the file has {page_count} pages", str(exc)) from exc
    if max_pages is not None and len(numbers) > max_pages:
        raise PageSelectionError(
            f"Select at most {max_pages} pages per call",
            f"一次最多提取 {max_pages} 页，请用 --pages 缩小范围。",
        )

    pages = []
    for number in numbers:
        page = document.pages[number - 1]
        row: dict[str, Any] = {"page": number, "id": page.id, "box_mm": None, "text": "", "error": None}
        if include_runs:
            row["runs"] = []
        if page.location is None:
            row["error"] = "page content is missing"
        else:
            try:
                row["text"] = page.text()
                row["box_mm"] = list(page.box)
                if include_runs:
                    row["runs"] = [
                        {
                            "text": run.text, "x_mm": run.x, "baseline_y_mm": run.y, "size_mm": run.size,
                            "estimated_width_mm": run.width, "object_id": run.object_id, "from_template": run.from_template,
                        }
                        for run in page.runs
                    ]
            except OFDError as exc:
                row["error"] = str(exc)
        pages.append(row)
    return {"page_count": page_count, "selected_count": len(pages), "pages": pages, "warnings": list(document.warnings)}


def _validate_search(query: str, max_hits: int, max_documents: int, max_pages: int) -> None:
    if not query.strip() or len(query) > MAX_QUERY_LENGTH or "\n" in query or "\r" in query:
        raise ValueError(f"Use a non-empty single-line query of at most {MAX_QUERY_LENGTH} characters")
    if not (max_hits > 0 and max_documents > 0 and max_pages > 0):
        raise ValueError("Search limits must be positive")


def search_documents(
    query: str, paths: str | Path | Iterable[str | Path], *, recursive: bool = False, case_sensitive: bool = False,
    max_hits: int = 100, max_documents: int = 1000, max_pages: int = 2000, guard: PathGuard | None = None,
    include_source: bool = False,
) -> dict[str, Any]:
    """Search literal text in OFD files and ZIP members, with explicit work limits.

    Set ``include_source`` to return the physical source path and optional ZIP member
    label separately. The display label ``file`` alone is not a path to open.
    """
    _validate_search(query, max_hits, max_documents, max_pages)
    if isinstance(paths, (str, Path)):
        paths = [paths]
    sources, missing = find_ofd_files(paths, recursive=recursive, guard=guard)
    return _search(query, sources, missing, case_sensitive, max_hits, max_documents, max_pages, guard,
                   include_source=include_source)


def _search(
    query: str, sources: list[Path], missing: list[str], case_sensitive: bool, max_hits: int, max_documents: int,
    max_pages: int, guard: PathGuard | None, *, include_source: bool = False,
) -> dict[str, Any]:
    matches: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = [{"file": path, "page": None, "error": "path does not exist"} for path in missing]
    warnings: list[dict[str, str]] = []
    counts = {"documents": 0, "pages": 0}

    def search_input(document: OFDDocument, label: str, path: Path, member: str | None) -> None:
        for page in document.pages:
            if counts["pages"] >= max_pages or len(matches) >= max_hits:
                break
            counts["pages"] += 1
            try:
                if page.location is None:
                    raise OFDError("page content is missing")
                content = page.text()
            except OFDError as exc:
                errors.append({"file": label, "page": page.index + 1, "error": str(exc)})
                continue
            for line, start, end, full_line in iter_line_hits(content, query, case_sensitive=case_sensitive):
                left, right = max(0, start - 40), min(len(full_line), end + 50)
                excerpt = ("…" if left else "") + full_line[left:right] + ("…" if right < len(full_line) else "")
                hit = {"file": label, "page": page.index + 1, "line": line, "column": start + 1, "text": excerpt}
                if include_source:
                    hit.update(source_path=str(path), archive_member=member)
                matches.append(hit)
                if len(matches) == max_hits:
                    break
        warnings.extend({"file": label, "warning": warning} for warning in document.warnings[:20])

    for path in sources:
        remaining = max_documents - counts["documents"]
        if remaining <= 0 or counts["pages"] >= max_pages or len(matches) >= max_hits:
            break
        with closing(iter_document_inputs(path, remaining, guard)) as inputs:
            for item in inputs:
                # A ZIP with no OFD members is a diagnostic, not an attempted document.
                if item.error != EMPTY_ARCHIVE:
                    counts["documents"] += 1
                if item.source is None:
                    errors.append({"file": item.file, "page": None, "error": item.error})
                else:
                    try:
                        with open_document_source(item.source, guard) as document:
                            search_input(document, item.file, path, item.member)
                    except (OSError, OFDError) as exc:
                        errors.append({"file": item.file, "page": None, "error": str(exc)})
                if counts["pages"] >= max_pages or len(matches) >= max_hits:
                    break

    report = {
        "query": query, "matches": matches, "errors": errors, "warnings": warnings,
        "documents_checked": counts["documents"], "pages_checked": counts["pages"],
        "limits_reached": [name for name, count, limit in (
            ("matches", len(matches), max_hits), ("documents", counts["documents"], max_documents),
            ("pages", counts["pages"], max_pages),
        ) if count >= limit],
    }
    if guard is not None:
        report["skipped_outside_root"] = len(guard.refused)
    return report


def _json_lines(records: Iterable[dict[str, Any]]) -> str:
    return "\n".join(json.dumps(record, ensure_ascii=False) for record in records)


def _write(result: str, destination: Path | None) -> None:
    result = result.rstrip("\n") + "\n"
    if destination is None:
        sys.stdout.write(result)
    else:
        with atomic_output(destination) as stream:
            stream.write(result.encode("utf-8"))


def _search_command(args: argparse.Namespace) -> int:
    try:
        _validate_search(args.query, args.max_hits, args.max_documents, args.max_pages)
    except ValueError:
        print(f"错误：请输入 1 至 {MAX_QUERY_LENGTH} 字符的单行关键词，且各项上限须为正整数。", file=sys.stderr)
        return 2
    sources, missing = find_ofd_files(args.paths, recursive=args.recursive)
    destination = output_path(args.output, sources) if args.output else None
    result = _search(args.query, sources, missing, args.case_sensitive, args.max_hits, args.max_documents, args.max_pages, None)
    if args.format == "json":
        contents = json.dumps(result, ensure_ascii=False, indent=2)
    elif args.format == "ndjson":
        records = [{"kind": kind, **record} for key, kind in (
            ("matches", "match"), ("errors", "error"), ("warnings", "warning"),
        ) for record in result[key]]
        records.append({"kind": "summary", **{k: v for k, v in result.items() if k not in ("matches", "errors", "warnings")}})
        contents = _json_lines(records)
    else:
        lines = [f"{row['file']} · 第 {row['page']} 页，第 {row['line']} 行：{row['text']}" for row in result["matches"]]
        if not lines:
            lines.append("没有找到匹配文字。")
        lines.append(f"检查 {result['documents_checked']} 个文件、{result['pages_checked']} 页，找到 {len(result['matches'])} 处匹配。")
        limits = {"matches": "匹配", "documents": "文件", "pages": "页数"}
        if result["limits_reached"]:
            lines.append("已达到上限：" + "、".join(limits[item] for item in result["limits_reached"]) + "。结果可能不完整。")
        for row in result["errors"]:
            page = f" 第 {row['page']} 页" if row['page'] is not None else ""
            lines.append(f"读取失败：{row['file']}{page}（{row['error']}）")
        lines.extend(f"读取提示：{row['file']}（{row['warning']}）" for row in result["warnings"])
        contents = "\n".join(lines)
    _write(contents, destination)
    return 0 if result["matches"] else 2 if not sources else 1


def _pages_command(args: argparse.Namespace) -> int:
    source = Path(args.path)
    destination = output_path(args.output, [source]) if args.output else None
    if args.runs and args.format not in ("json", "ndjson"):
        print("错误：--runs 需配合 --format json 或 ndjson。", file=sys.stderr)
        return 2
    try:
        with OFDDocument(source) as document:
            result = extract_pages(document, selection=args.pages, include_runs=args.runs, max_pages=args.max_pages)
    except PageSelectionError as exc:
        print(f"错误：{exc.hint_zh}", file=sys.stderr)
        return 2
    if args.format == "json":
        contents = json.dumps(result, ensure_ascii=False, indent=2)
    elif args.format == "ndjson":
        contents = _json_lines([
            *({"kind": "page", **page} for page in result["pages"]),
            {"kind": "summary", **{k: v for k, v in result.items() if k != "pages"}},
        ])
    else:
        lines = []
        for page in result["pages"]:
            title = f"第 {page['page']} 页"
            content = f"读取失败：{page['error']}" if page["error"] else page["text"]
            if args.format == "markdown":
                lines.append(f"## {title}\n\n{escape(content)}".rstrip())
            else:
                lines.append(f"{title}\n{content}".rstrip())
        contents = "\n\n".join(lines) if lines else "这个文件没有可提取的页面。"
    _write(contents, destination)
    return 0


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("请输入正整数")
    return number


def register_commands(subparsers: Any) -> dict[str, Callable[[argparse.Namespace], int]]:
    search = subparsers.add_parser("search", help="在 OFD 文件、文件夹或 ZIP 中搜索文字")
    search.add_argument("query", metavar="关键词", help="查找的原文片段")
    search.add_argument("paths", nargs="+", metavar="路径", help="OFD 文件、文件夹或 ZIP 压缩包")
    search.add_argument("-r", "--recursive", action="store_true", help="搜索子文件夹")
    search.add_argument("--case-sensitive", action="store_true", help="区分大小写")
    search.add_argument("--max-hits", type=_positive, default=100, metavar="数量", help="匹配上限（默认 100）")
    search.add_argument("--max-documents", type=_positive, default=1000, metavar="数量", help="文件上限（默认 1000）")
    search.add_argument("--max-pages", type=_positive, default=2000, metavar="数量", help="页面上限（默认 2000）")
    search.add_argument("--format", choices=("text", "json", "ndjson"), default="text", help="输出格式（默认 text）")
    search.add_argument("-o", "--output", metavar="输出文件", help="保存结果，默认输出到终端")

    pages = subparsers.add_parser("pages", help="逐页导出页号、页面尺寸、文字或坐标")
    pages.add_argument("path", metavar="文件", help="一个 OFD 文件")
    pages.add_argument("--pages", metavar="页码", help="按原文页码选择，例如 1,3-5")
    pages.add_argument("--runs", action="store_true", help="JSON 和 NDJSON 额外包含文字片段及坐标")
    pages.add_argument("--max-pages", type=_positive, default=1000, metavar="数量", help="单次导出页面上限（默认 1000）")
    pages.add_argument("--format", choices=("json", "ndjson", "text", "markdown"), default="json", help="输出格式（默认 json）")
    pages.add_argument("-o", "--output", metavar="输出文件", help="保存结果，默认输出到终端")
    return {"search": _search_command, "pages": _pages_command}
