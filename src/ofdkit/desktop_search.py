"""The desktop tab for searching across local OFD documents."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from typing import TYPE_CHECKING, Any

from .document_tools import MAX_QUERY_LENGTH, search_documents

if TYPE_CHECKING:
    from .desktop import _Window

_LIMIT_LABELS = {"matches": "匹配数", "documents": "文件数", "pages": "页数"}
_DETAIL_LIMIT = 200


class SearchTab:
    def __init__(self, window: _Window) -> None:
        self.window = window
        self.source: Path | None = None
        self.result: dict[str, Any] | None = None
        self.tab = ttk.Frame(window.tabs, padding=10)
        window.tabs.add(self.tab, text="跨文件搜索")

        selectors = ttk.Frame(self.tab)
        selectors.pack(fill="x", pady=(0, 5))
        self.open_file = window._button(selectors, "选择 OFD 或 ZIP…", lambda: self.choose_source(folder=False))
        self.open_folder = window._button(selectors, "选择文件夹…", lambda: self.choose_source(folder=True))
        self.source_label = tk.StringVar(value="尚未选择搜索范围")
        ttk.Label(self.tab, textvariable=self.source_label, wraplength=700).pack(anchor="w", pady=(0, 5))

        controls = ttk.Frame(self.tab)
        controls.pack(fill="x", pady=(0, 5))
        ttk.Label(controls, text="关键词").pack(side="left", padx=(0, 5))
        self.query = tk.StringVar()
        self.entry = ttk.Entry(controls, textvariable=self.query)
        self.entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.entry.bind("<Return>", self._enter)
        self.recursive = tk.BooleanVar()
        self.case_sensitive = tk.BooleanVar()
        self.recurse_toggle = ttk.Checkbutton(controls, text="包含子文件夹", variable=self.recursive)
        self.recurse_toggle.pack(side="left", padx=(0, 5))
        self.case_toggle = ttk.Checkbutton(controls, text="区分大小写", variable=self.case_sensitive)
        self.case_toggle.pack(side="left", padx=(0, 5))
        self.search_button = window._button(controls, "搜索", self.start)

        self.summary = tk.StringVar(value="可搜索单个文件、文件夹或 ZIP 中的文字。")
        ttk.Label(self.tab, textvariable=self.summary, wraplength=700).pack(anchor="w", pady=(0, 5))
        self.table = window._table(self.tab, (("file", "文件", 225), ("page", "页", 45), ("line", "行", 45),
                                             ("snippet", "附近文字", 380)), height=8, horizontal=True)
        self.table.bind("<<TreeviewSelect>>", self._selection_changed)
        self.table.bind("<Double-1>", self._activate_row)
        self.table.bind("<Return>", self._activate_row)

        actions = ttk.Frame(self.tab)
        actions.pack(fill="x", pady=(5, 5))
        self.jump = window._button(actions, "打开原页", self.open_page)
        self.copy = window._button(actions, "复制位置和片段", self.copy_hit)
        self.issues = window._button(actions, "查看读取问题…", self.show_issues)
        self.detail = window._text_area(self.tab, height=4)
        window._display(self.detail, "选中一条结果可查看来源和附近文字。")

    def choose_source(self, *, folder: bool) -> None:
        if self.window.busy:
            return
        if folder:
            name = filedialog.askdirectory(parent=self.window.root, title="选择搜索文件夹", mustexist=True)
        else:
            name = filedialog.askopenfilename(parent=self.window.root, title="选择 OFD 或 ZIP", filetypes=[
                ("OFD 和 ZIP", ("*.ofd", "*.OFD", "*.zip", "*.ZIP")),
            ])
        if name:
            self.source = Path(name)
            self.source_label.set(str(self.source))
            self.result = None
            self._clear_table()
            self.summary.set("输入关键词后开始搜索。")
            self.sync(not self.window.busy)
            self.entry.focus_set()

    def _enter(self, _event: tk.Event) -> str:
        self.start()
        return "break"

    def start(self) -> None:
        if self.window.busy or self.source is None:
            return
        source = self.source
        query = self.query.get()
        if not query.strip() or len(query) > MAX_QUERY_LENGTH or "\n" in query or "\r" in query:
            self.window.status.set(f"请输入 1 至 {MAX_QUERY_LENGTH} 字符的单行关键词。")
            return
        recursive = self.recursive.get() and source.is_dir()
        case_sensitive = self.case_sensitive.get()
        self.result = None
        self._clear_table()
        self.summary.set("结果会在搜索后显示。")
        self.window._start("正在搜索多个文件…", lambda: search_documents(
            query, source, recursive=recursive, case_sensitive=case_sensitive, include_source=True,
        ), self._show_result)

    def _clear_table(self) -> None:
        self.table.delete(*self.table.get_children())
        self.window._display(self.detail, "选中一条结果可查看来源和附近文字。")

    def _show_result(self, result: dict[str, Any]) -> None:
        self.result = result
        matches = result["matches"]
        for index, hit in enumerate(matches):
            path = Path(hit["source_path"]).name
            if hit["archive_member"] is not None:
                path += " / " + hit["archive_member"]
            self.table.insert("", "end", iid=str(index), values=(path, hit["page"], hit["line"], hit["text"]))
        query = result["query"]
        label = query if len(query) <= 40 else query[:40] + "…"
        summary = (f"「{label}」命中 {len(matches)} 处。检查了 {result['documents_checked']} 个文档、"
                   f"{result['pages_checked']} 页。")
        if result["limits_reached"]:
            summary += "已到上限（" + "、".join(_LIMIT_LABELS[item] for item in result["limits_reached"]) + "），结果可能不完整。"
        if result["errors"] or result["warnings"]:
            summary += f"读取失败 {len(result['errors'])} 项，提示 {len(result['warnings'])} 项。"
        self.summary.set(summary)
        self.window.status.set("搜索完成。" if matches else "没有找到匹配文字。")

    def selected_hit(self) -> dict[str, Any] | None:
        selected = self.table.selection()
        return self.result["matches"][int(selected[0])] if selected and self.result else None

    @staticmethod
    def _hit_details(hit: dict[str, Any]) -> str:
        return f"{hit['file']}\n第 {hit['page']} 页，第 {hit['line']} 行，第 {hit['column']} 列\n{hit['text']}"

    def _selection_changed(self, _event: tk.Event) -> None:
        hit = self.selected_hit()
        if hit:
            details = self._hit_details(hit)
            if hit["archive_member"] is not None:
                details += "\n此文档在 ZIP 中，可复制位置和片段。"
            self.window._display(self.detail, details)
        else:
            self.window._display(self.detail, "选中一条结果可查看来源和附近文字。")
        self.sync(not self.window.busy)

    def copy_hit(self) -> None:
        hit = self.selected_hit()
        if hit is not None and not self.window.busy:
            root = self.window.root
            root.clipboard_clear()
            root.clipboard_append(self._hit_details(hit))
            self.window.status.set("已复制命中位置和片段。")

    def _activate_row(self, event: tk.Event) -> str:
        if event.keysym == "Return" or self.table.identify_row(event.y):
            self.open_page()
        return "break"

    def open_page(self) -> None:
        hit = self.selected_hit()
        if hit is None or self.window.busy:
            return
        if hit["archive_member"] is not None:
            self.window.status.set("此文档在 ZIP 中，请用「复制位置和片段」。")
            return
        self.window._open_search_page(Path(hit["source_path"]), hit["page"])

    def show_issues(self) -> None:
        if self.result is None:
            return
        errors = self.result["errors"]
        warnings = self.result["warnings"]
        lines = []
        for item in errors[:_DETAIL_LIMIT]:
            page = f" · 第 {item['page']} 页" if item["page"] is not None else ""
            lines.append(f"读取失败：{item['file']}{page}\n{item['error']}")
        lines.extend(f"读取提示：{item['file']}\n{item['warning']}" for item in warnings[:_DETAIL_LIMIT])
        if len(errors) > _DETAIL_LIMIT or len(warnings) > _DETAIL_LIMIT:
            lines.append(f"这里只列出每类前 {_DETAIL_LIMIT} 项。建议缩小搜索范围后再试。")
        dialog = tk.Toplevel(self.window.root)
        dialog.title("搜索读取问题")
        dialog.transient(self.window.root)
        dialog.geometry("700x400")
        layout = ttk.Frame(dialog, padding=10)
        layout.pack(fill="both", expand=True)
        self.window._display(self.window._text_area(layout, height=14, expand=True), "\n\n".join(lines))
        ttk.Button(layout, text="关闭", command=dialog.destroy).pack(anchor="e", pady=(6, 0))

    def sync(self, active: bool) -> None:
        hit = self.selected_hit()
        has_issues = bool(self.result and (self.result["errors"] or self.result["warnings"]))
        for widget, enabled in (
            (self.open_file, active), (self.open_folder, active), (self.entry, active), (self.case_toggle, active),
            (self.recurse_toggle, active and self.source is not None and self.source.is_dir()),
            (self.search_button, active and self.source is not None), (self.copy, active and hit is not None),
            (self.jump, active and hit is not None and hit["archive_member"] is None), (self.issues, active and has_issues),
        ):
            widget.state(["!disabled" if enabled else "disabled"])
