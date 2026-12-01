"""Parse page selections and extract only the requested pages."""

from __future__ import annotations

import re
from collections.abc import Sequence

from .document import OFDDocument
from .errors import OFDError
from .markdown import escape

_PAGE_OR_RANGE = re.compile(r"([0-9]+)(?:\s*-\s*([0-9]+))?")


def parse_page_range(spec: str, page_count: int) -> tuple[int, ...]:
    """Parse a selection such as ``2,5-7`` into unique 1-based pages in document order."""
    if page_count < 1:
        raise ValueError("文件没有可选的页面。")

    max_digits = len(str(page_count))
    bounds_message = f"页码必须在 1 到 {page_count} 之间。"

    def page_number(token: str) -> int:
        digits = token.lstrip("0")
        if not digits or len(digits) > max_digits:
            raise ValueError(bounds_message)
        value = int(digits)
        if value > page_count:
            raise ValueError(bounds_message)
        return value

    intervals = []
    for part in spec.split(","):
        match = _PAGE_OR_RANGE.fullmatch(part.strip())
        if match is None:
            raise ValueError("页码格式无效。请输入单个页码或范围，例如 2,5-7。")
        first, last = match.groups()
        start = page_number(first)
        end = page_number(last) if last is not None else start
        if start > end:
            raise ValueError("页码范围应从小到大，例如 2-5。")
        intervals.append((start, end))

    pages: list[int] = []
    last_page = 0
    for start, end in sorted(intervals):
        pages.extend(range(max(start, last_page + 1), end + 1))
        last_page = max(last_page, end)
    return tuple(pages)


def extract_selected_text(
    document: OFDDocument, pages: Sequence[int], *, markdown: bool = False
) -> tuple[str, bool]:
    """Return the selected page text and whether any selected page contains text.

    ``pages`` consists of validated 1-based page numbers. The Markdown form includes
    original page headings instead of a document-wide invoice summary.
    """
    sections = []
    has_text = False
    for number in pages:
        page = document.pages[number - 1]
        try:
            text = page.text()
        except OFDError as exc:
            document.warnings.append(f"page {number}: {exc}")
            text = ""
        has_text = has_text or bool(text.strip())
        sections.append(f"## 第 {number} 页\n\n{escape(text)}".rstrip() if markdown else text)
    return "\n\n".join(sections), has_text
