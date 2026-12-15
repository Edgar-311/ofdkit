"""Optional desktop tools for reading local OFD documents and reviewing batches."""

from __future__ import annotations

import queue
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from pathlib import Path
from typing import Any

from .desktop_data import (
    ALL_MONTHS,
    FILTER_CHOICES,
    Batch,
    BatchColumn,
    BatchRow,
    Preview,
    TextHit,
    filtered_summary,
    find_preview,
    month_choices,
    read_preview,
    review_one_file,
    sample_preview,
    save_batch,
    save_text,
    scan_batch,
    scan_invoice_sample,
    select_batch_rows,
)
from .errors import OFDError
from .document_tools import MAX_QUERY_LENGTH
from .page_range import parse_page_range

try:
    import tkinter as tk
    from tkinter import filedialog, font, messagebox, ttk
    from tkinter.scrolledtext import ScrolledText
except (ImportError, OSError):
    tk = None  # type: ignore[assignment]


_PREVIEW_CHARS = 250_000
_BATCH_PAGE_SIZE = 250
_RECENT_LIMIT = 8
_SCAN_PROGRESS_DELAY = 1.0
_SCAN_PROGRESS_INTERVAL = 0.25
_BATCH_COLUMNS: tuple[tuple[BatchColumn, str, int], ...] = (
    ("status", "状态", 118),
    ("date", "开票日期", 100),
    ("number", "发票号码", 153),
    ("seller", "销售方", 144),
    ("amount", "价税合计", 96),
    ("file", "文件", 230),
)


@dataclass(frozen=True)
class _ScanNotice:
    token: object
    count: int
    summarizing: bool


def main(initial_path: str | Path | None = None) -> int:
    """Open the desktop window, optionally with an OFD, ZIP, or folder selected."""
    if tk is None:
        print("无法打开窗口。请安装带 Tkinter 的 Python，或使用 ofdkit 命令行。", file=sys.stderr)
        return 2
    try:
        root = tk.Tk()
    except tk.TclError:
        print("无法打开窗口。请在桌面环境中运行，并确认 Python 支持 Tkinter。", file=sys.stderr)
        return 2
    window = _Window(root)
    if initial_path is not None:
        root.after_idle(lambda: window.open_path(Path(initial_path).expanduser()))
    root.mainloop()
    return 0


class _Window:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.preview: Preview | None = None
        # A failed attempt to open another file must not leave the old export action live.
        self._invoice_source: Path | None = None
        self.page_index = 0
        self.recent_files: list[Path] = []
        self.hits: list[TextHit] = []
        self.batch: Batch | None = None
        self.source: Path | None = None
        self.source_is_folder = False
        # Keep real-file checks separate from the repeatable practice exercise.
        self._options_before_sample: tuple[str, bool] | None = None
        self._scope_notice = ""
        self._before_failure_filter: tuple[str, str, str] | None = None
        self.sort_column: BatchColumn | None = None
        self.sort_reverse = False
        self.filtered_rows: list[BatchRow] = []
        self.batch_page = 0
        self.busy = False
        self.result_queue: queue.Queue[_ScanNotice | tuple[Callable[[Any], None], Any, Exception | None, object | None]] = queue.Queue()
        self._scan_notice: _ScanNotice | None = None
        self._shown_notice: _ScanNotice | None = None
        self._scan_started = 0.0

        root.title("ofdkit · OFD 文件工具")
        root.geometry("995x730")
        root.minsize(760, 570)
        root.protocol("WM_DELETE_WINDOW", self._close)
        self.heading_font = font.nametofont("TkDefaultFont").copy()
        self.heading_font.configure(size=19, weight="bold")

        layout = ttk.Frame(root, padding=(18, 12, 18, 10))
        layout.pack(fill="both", expand=True)
        header = ttk.Frame(layout)
        header.pack(fill="x", pady=(0, 8))
        ttk.Label(header, text="OFD 文件工具", font=self.heading_font).pack(side="left")
        self.diagnostic_button = ttk.Button(header, text="保存诊断…", command=self._choose_diagnostic_destination)
        self.diagnostic_button.pack(side="right")

        self.tabs = ttk.Notebook(layout)
        self.tabs.pack(fill="both", expand=True)
        self._add_preview_tab()
        self._add_batch_tab()
        from .desktop_search import SearchTab

        self.cross_search = SearchTab(self)

        footer = ttk.Frame(layout)
        footer.pack(fill="x", pady=(8, 0))
        self.status = tk.StringVar(value="打开 OFD 阅读文字，或用内置发票样例导出 Excel。")
        ttk.Label(footer, textvariable=self.status, wraplength=650).pack(side="left", fill="x", expand=True)
        self.progress = ttk.Progressbar(footer, mode="indeterminate", length=86)
        self.progress.pack(side="right", padx=(8, 0))
        modifier = "Command" if root.tk.call("tk", "windowingsystem") == "aqua" else "Control"
        root.bind(f"<{modifier}-o>", self._shortcut_open)
        root.bind(f"<{modifier}-f>", self._shortcut_find)
        root.bind(f"<{modifier}-s>", self._shortcut_save)
        self._sync_controls()

    def _add_preview_tab(self) -> None:
        tab = self.reader_tab = ttk.Frame(self.tabs, padding=10)
        self.tabs.add(tab, text="查看 OFD")
        controls = ttk.Frame(tab)
        controls.pack(fill="x", pady=(0, 6))
        self.open_file = self._button(controls, "打开 OFD…", self._choose_document)
        self.open_sample = self._button(controls, "文字样例", self._choose_sample)
        self.recent_button = ttk.Menubutton(controls, text="本次打开")
        self.recent_menu = tk.Menu(self.recent_button, tearoff=False)
        self.recent_button.configure(menu=self.recent_menu)
        self.recent_button.pack(side="left", padx=(0, 7))
        self.copy_text = self._button(controls, "复制本页", self._copy_page)
        self.save_text = self._button(controls, "保存文字…", self._choose_text_destination)
        ttk.Label(controls, text="页码范围").pack(side="left", padx=(6, 4))
        self.export_pages = tk.StringVar()
        self.export_pages_entry = ttk.Entry(controls, textvariable=self.export_pages, width=10)
        self.export_pages_entry.pack(side="left")
        ttk.Label(controls, text="如 1,3-5，留空为全文").pack(side="left", padx=(5, 0))

        self.document_name = tk.StringVar(value="尚未打开文件")
        current = ttk.Frame(tab)
        current.pack(fill="x", pady=(0, 6))
        current.columnconfigure(0, weight=1)
        ttk.Label(current, textvariable=self.document_name, wraplength=560).grid(row=0, column=0, sticky="w")
        self.export_current = ttk.Button(current, text="导出发票数据…", command=self._export_current_invoice)
        self.export_current.grid(row=0, column=1, sticky="e")
        self.reader_batch = ttk.Button(current, command=self._open_reader_batch)
        self.reader_batch.grid(row=0, column=1, sticky="e")

        find = ttk.Frame(tab)
        find.pack(fill="x", pady=(0, 6))
        ttk.Label(find, text="关键词").pack(side="left", padx=(0, 5))
        self.search_query = tk.StringVar()
        self.search_entry = ttk.Entry(find, textvariable=self.search_query, width=24)
        self.search_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.search_entry.bind("<Return>", self._search_enter)
        self.search_case = tk.BooleanVar()
        self.case_toggle = ttk.Checkbutton(find, text="区分大小写", variable=self.search_case)
        self.case_toggle.pack(side="left", padx=(0, 6))
        self.search_button = self._button(find, "查找", self._start_search)
        self.clear_search = self._button(find, "清除结果", self._clear_hits)

        self.preview_text = self._text_area(tab, height=6, expand=True)
        self.preview_text.tag_configure("match", background="#ffe69c", foreground="#171717")
        self._display(self.preview_text, "打开 OFD 后，提取出的文字会按页显示。\n\n"
                      "第一次导出 Excel？可用 3 条虚构发票记录练习，不需要准备自己的文件。")

        pages = ttk.Frame(tab)
        pages.pack(fill="x", pady=(6, 0))
        self.previous_page = self._button(pages, "上一页", lambda: self._change_page(-1))
        self.next_page = self._button(pages, "下一页", lambda: self._change_page(1))
        self.page_label = tk.StringVar(value="0 页")
        ttk.Label(pages, textvariable=self.page_label, width=14).pack(side="left", padx=(2, 5))
        self.jump_number = tk.StringVar()
        self.jump_entry = ttk.Entry(pages, textvariable=self.jump_number, width=5)
        self.jump_entry.pack(side="left", padx=(0, 5))
        self.jump_entry.bind("<Return>", self._jump_enter)
        self.jump_button = self._button(pages, "跳到页码", self._jump_to_page)

        self.search_results = ttk.LabelFrame(tab, text="查找结果", padding=5)
        self.hit_table = self._table(self.search_results, (("page", "页", 60), ("line", "行", 60), ("snippet", "附近文字", 660)), height=4)
        self.hit_table.bind("<<TreeviewSelect>>", self._select_hit)

    def _add_batch_tab(self) -> None:
        tab = self.batch_tab = ttk.Frame(self.tabs, padding=10)
        self.tabs.add(tab, text="批量复核")
        selectors = ttk.Frame(tab)
        selectors.pack(fill="x", pady=(0, 5))
        self.try_invoice_sample = self._button(selectors, "试用发票样例", self._choose_invoice_sample)
        self.select_folder = self._button(selectors, "选择文件夹…", lambda: self._choose_source(is_folder=True))
        self.select_zip = self._button(selectors, "选择 ZIP…", lambda: self._choose_source(is_folder=False))
        self.batch_source = tk.StringVar(value="尚未选择文件夹或 ZIP")
        ttk.Label(selectors, textvariable=self.batch_source, wraplength=560).pack(side="left", padx=(3, 0))

        options = ttk.Frame(tab)
        options.pack(fill="x", pady=(0, 5))
        self.recursive = tk.BooleanVar()
        self.recursion_toggle = ttk.Checkbutton(options, text="包含子文件夹", variable=self.recursive)
        self.recursion_toggle.pack(side="left", padx=(0, 10))
        self.exclude_duplicates = tk.BooleanVar()
        self.duplicate_toggle = ttk.Checkbutton(options, text="合计时排除一致的重复发票", variable=self.exclude_duplicates)
        self.duplicate_toggle.pack(side="left", padx=(0, 10))
        ttk.Label(options, text="核对购买方").pack(side="left", padx=(0, 5))
        self.buyer = tk.StringVar()
        self.buyer_entry = ttk.Entry(options, textvariable=self.buyer, width=20)
        self.buyer_entry.pack(side="left", fill="x", expand=True)
        ttk.Label(options, text="公司全名或税号（选填）").pack(side="left", padx=(6, 0))

        actions, summaries = self._split_bar(tab)
        self.check_batch = self._button(actions, "检查文件", self._start_scan)
        self.export_all = self._button(actions, "导出全部…", self._choose_batch_destination)
        self.export_filtered = self._button(actions, "导出筛选结果…", lambda: self._choose_batch_destination(filtered=True))
        self.show_filtered_summary = self._button(summaries, "筛选结果合计", lambda: self._show_batch_summary(filtered=True))
        self.show_filtered_summary.configure(takefocus=True)
        self.show_summary = self._button(summaries, "查看整批合计", self._show_batch_summary)
        self.copy_source = self._button(summaries, "复制来源路径", self._copy_batch_source)

        choices, keywords = self._split_bar(tab)
        ttk.Label(choices, text="筛选状态").pack(side="left", padx=(0, 5))
        self.filter_status = tk.StringVar(value=FILTER_CHOICES[0])
        self.filter_combo = ttk.Combobox(choices, textvariable=self.filter_status, values=FILTER_CHOICES, state="readonly", width=12)
        self.filter_combo.pack(side="left", padx=(0, 9))
        ttk.Label(choices, text="开票月份").pack(side="left", padx=(0, 5))
        self.filter_month = tk.StringVar(value=ALL_MONTHS)
        self.month_combo = ttk.Combobox(choices, textvariable=self.filter_month, values=(ALL_MONTHS,), state="readonly", width=11)
        self.month_combo.pack(side="left", padx=(0, 9))
        self.only_read_failures = self._button(keywords, "只看读取失败", self._show_read_failures)
        ttk.Label(keywords, text="筛选关键词").pack(side="left", padx=(0, 5))
        self.filter_query = tk.StringVar()
        self.filter_entry = ttk.Entry(keywords, textvariable=self.filter_query, width=10)
        self.filter_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.clear_filters = self._button(keywords, "清除筛选", self._reset_filters)

        self.batch_table = self._table(tab, _BATCH_COLUMNS, height=7, horizontal=True)
        self.batch_table.bind("<<TreeviewSelect>>", self._show_selected_row)
        self._update_sort_headings()
        nav = ttk.Frame(tab)
        nav.pack(fill="x", pady=(6, 4))
        self.open_selected = self._button(nav, "查看所选原文", self._open_selected_row)
        self.previous_batch = self._button(nav, "上一组", lambda: self._change_batch_page(-1))
        self.next_batch = self._button(nav, "下一组", lambda: self._change_batch_page(1))
        self.batch_count = tk.StringVar(value="检查后可查看记录")
        # Keep the scope warning and the matching-page count visible together.
        self.count_label = ttk.Label(nav, textvariable=self.batch_count, anchor="w", justify="left")
        self.count_label.pack(side="left", fill="x", expand=True, padx=(5, 0))
        self.count_label.bind("<Configure>", lambda event: self.count_label.configure(wraplength=max(1, event.width - 8)))
        self.row_detail = self._text_area(tab, height=4)
        self._display(self.row_detail, "选中一行可查看来源、金额和提醒。")

        self._filter_timer: str | None = None
        for option in (self.recursive, self.buyer, self.exclude_duplicates):
            option.trace_add("write", self._clear_batch)
        for option in (self.filter_status, self.filter_query, self.filter_month):
            option.trace_add("write", self._schedule_filter)

    @staticmethod
    def _split_bar(parent: ttk.Frame) -> tuple[ttk.Frame, ttk.Frame]:
        """Wrap a group of controls rather than clipping it on narrow screens."""
        bar = ttk.Frame(parent)
        bar.pack(fill="x", pady=(0, 5))
        bar.columnconfigure(1, weight=1)
        left, right = ttk.Frame(bar), ttk.Frame(bar)
        left.grid(row=0, column=0, sticky="w")
        right.grid(row=0, column=1, sticky="ew")

        def fit(event: tk.Event) -> None:
            if event.width < left.winfo_reqwidth() + right.winfo_reqwidth():
                right.grid(row=1, column=0, columnspan=2)
            else:
                right.grid(row=0, column=1, columnspan=1)

        bar.bind("<Configure>", fit)
        return left, right

    @staticmethod
    def _button(parent: ttk.Frame, text: str, command: Callable[[], None]) -> ttk.Button:
        button = ttk.Button(parent, text=text, command=command)
        button.pack(side="left", padx=(0, 7))
        return button

    @staticmethod
    def _text_area(parent: ttk.Frame, *, height: int, expand: bool = False) -> ScrolledText:
        area = ScrolledText(parent, height=height, wrap="word", padx=8, pady=5, font="TkTextFont")
        area.pack(fill="both" if expand else "x", expand=expand)
        return area

    @staticmethod
    def _table(parent: ttk.Frame, columns: tuple, *, height: int, horizontal: bool = False) -> ttk.Treeview:
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=horizontal)
        table = ttk.Treeview(frame, columns=[column for column, _, _ in columns], show="headings", height=height, selectmode="browse")
        for column, label, width in columns:
            table.heading(column, text=label)
            table.column(column, width=width, minwidth=width, stretch=column in ("file", "snippet"),
                         anchor="e" if column == "amount" else "w")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=table.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        table.configure(yscrollcommand=scrollbar.set)
        if horizontal:
            xbar = ttk.Scrollbar(frame, orient="horizontal", command=table.xview)
            xbar.grid(row=1, column=0, sticky="ew")
            table.configure(xscrollcommand=xbar.set)
        table.grid(row=0, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        return table

    @staticmethod
    def _display(area: ScrolledText, text: str) -> None:
        area.configure(state="normal")
        area.delete("1.0", "end")
        area.insert("1.0", text)
        area.configure(state="disabled")

    def _shortcut_open(self, _event: tk.Event) -> str:
        if self.tabs.select() == str(self.cross_search.tab):
            self.cross_search.choose_source(folder=False)
        else:
            self._choose_document()
        return "break"

    def _shortcut_find(self, _event: tk.Event) -> str:
        if not self.busy:
            tab = self.tabs.select()
            if tab == str(self.cross_search.tab):
                widget = self.cross_search.entry
            else:
                widget = self.filter_entry if tab == str(self.batch_tab) else self.search_entry
            widget.focus_set()
        return "break"

    def _batch_filtered(self) -> bool:
        return (self.filter_status.get() != FILTER_CHOICES[0] or self.filter_month.get() != ALL_MONTHS
                or bool(self.filter_query.get().strip()))

    def _shortcut_save(self, _event: tk.Event) -> str:
        tab = self.tabs.select()
        if tab == str(self.batch_tab):
            self._choose_batch_destination(filtered=self._batch_filtered())
        elif tab == str(self.reader_tab):
            self._choose_text_destination()
        return "break"

    def open_path(self, source: Path) -> None:
        if self.busy:
            return
        if source.suffix.lower() == ".ofd":
            self._invoice_source = None
        if source.is_dir() or (source.is_file() and source.suffix.lower() == ".zip"):
            self.tabs.select(self.batch_tab)
            self._set_batch_source(source)
        elif source.is_file() and source.suffix.lower() == ".ofd":
            self.tabs.select(self.reader_tab)
            self._start("正在提取文字…", lambda: read_preview(source), self._preview_ready)
        else:
            self.status.set("找不到可打开的 OFD、ZIP 或文件夹，请重新选择。")
            self._sync_controls()

    def _choose_document(self) -> None:
        if self.busy:
            return
        name = filedialog.askopenfilename(
            parent=self.root, title="打开 OFD", filetypes=[("OFD 文件", ("*.ofd", "*.OFD"))],
            initialdir=str(self.recent_files[0].parent) if self.recent_files else None,
        )
        if name:
            self.open_path(Path(name))

    def _choose_sample(self) -> None:
        if self.busy:
            return
        self._invoice_source = None
        self._start("正在打开内置样例…", sample_preview, self._preview_ready)

    def _choose_diagnostic_destination(self) -> None:
        if self.busy or (self.preview is not None and self.preview.batch_label is not None):
            return
        source = self.preview.source if self.preview is not None else None
        name = filedialog.asksaveasfilename(
            parent=self.root, title="保存不含文件名和正文的诊断报告", initialfile="ofdkit-诊断.json",
            defaultextension=".json", filetypes=[("JSON 诊断报告", "*.json")],
        )
        if not name:
            return

        def save() -> Path:
            from .onboarding import diagnostic_destination, diagnostic_report, write_diagnostic_report

            target = diagnostic_destination(name, source)
            return write_diagnostic_report(diagnostic_report(source=source), target)

        self._start("正在生成诊断…", save, self._saved)

    def _open_search_page(self, source: Path, page: int) -> None:
        if self.busy:
            return
        self._invoice_source = None

        def show(preview: Preview) -> None:
            self.tabs.select(self.reader_tab)
            self._preview_ready(preview, page=page)
            if page > len(preview.pages):
                self.status.set("搜索时的页码已不存在。文件可能已更改，请重新搜索。")

        self._start(f"正在打开原文第 {page} 页…", lambda: read_preview(source), show)

    def _preview_ready(self, preview: Preview, *, page: int = 1) -> None:
        self.preview = preview
        self._invoice_source = preview.source
        self.page_index = page - 1 if 1 <= page <= len(preview.pages) else 0
        self.export_pages.set("")
        self.search_query.set("")
        self._clear_hits()
        if preview.source:
            self._remember(preview.source)
        if preview.batch_label is not None:
            self.document_name.set(f"批次原文（只读）：{preview.batch_label}")
        else:
            self.document_name.set(preview.source.name if preview.source else "内置普通文档样例")
        self._render_page()
        notice = f"，发现 {preview.warning_count} 处读取提示" if preview.warning_count else ""
        self.status.set(f"已读取 {len(preview.pages)} 页{notice}。")

    def _export_current_invoice(self) -> None:
        source = self._invoice_source
        if self.busy or source is None:
            return

        def ready(batch: Batch) -> None:
            row = batch.rows[0]
            if batch.read_failures:
                self.status.set("当前文件读取失败，未导出。")
                messagebox.showerror("读取失败", "\n".join(row.messages), parent=self.root)
            elif row.result.invoice is None:
                notice = "未提取到发票数据，未导出表格。需要本文件的文字，可点“保存文字…”。"
                self.status.set(notice)
                messagebox.showinfo("没有发票数据", notice, parent=self.root)
            else:
                self._save_report_as(batch, None, title=f"导出 {source.name} 的发票数据",
                                     filename=f"{source.stem[:64]}-发票数据")

        self._start("正在读取当前文件的发票数据…", lambda: review_one_file(source), ready)

    def _remember(self, path: Path) -> None:
        self.recent_files = [path, *(item for item in self.recent_files if item != path)][:_RECENT_LIMIT]
        self.recent_menu.delete(0, "end")
        for item in self.recent_files:
            label = str(item)
            if len(label) > 75:
                label = "…" + label[-74:]
            self.recent_menu.add_command(label=label, command=lambda item=item: self.open_path(item))

    def _render_page(self, hit: TextHit | None = None) -> None:
        assert self.preview is not None
        pages = self.preview.pages
        if not pages:
            self._display(self.preview_text, "这个 OFD 没有可读取的页面。")
            self.page_label.set("0 页")
            self.jump_number.set("")
            return
        content = pages[self.page_index]
        shown = content[:_PREVIEW_CHARS]
        display = shown
        if len(shown) < len(content):
            display += ("\n\n……本页文字较长，批次预览仅显示前一部分。" if self.preview.batch_label is not None
                        else "\n\n……本页文字较长，可保存完整文字。")
        if not display:
            display = "本页未能读取。" if self.page_index + 1 in self.preview.unreadable_pages else "本页没有可提取的文字，可能是扫描页。"
        self._display(self.preview_text, display)
        self.page_label.set(f"第 {self.page_index + 1} / {len(pages)} 页")
        self.jump_number.set(str(self.page_index + 1))
        if hit is not None:
            lines = shown.split("\n")
            if hit.line <= len(lines) and hit.end <= len(lines[hit.line - 1]):
                line = lines[hit.line - 1]
                # Tk 8.6 on Windows counts supplementary characters as two units.
                start = self.root.tk.call("string", "length", line[:hit.start])
                end = self.root.tk.call("string", "length", line[:hit.end])
                self.preview_text.tag_add("match", f"{hit.line}.{start}", f"{hit.line}.{end}")
                self.preview_text.see(f"{hit.line}.{start}")
            else:
                self.status.set("这里超出本页的预览长度，请查看查找结果中的附近文字。")
        self._sync_controls()

    def _change_page(self, change: int) -> None:
        if self.preview and 0 <= self.page_index + change < len(self.preview.pages):
            self.page_index += change
            self._clear_hit_selection()
            self._render_page()

    def _jump_enter(self, _event: tk.Event) -> str:
        self._jump_to_page()
        return "break"

    def _jump_to_page(self) -> None:
        if self.busy or not self.preview or not self.preview.pages:
            return
        value = self.jump_number.get().strip()
        if not (value.isascii() and value.isdecimal()):
            self.status.set("请输入一个页码，例如 3。")
            return
        try:
            number, = parse_page_range(value, len(self.preview.pages))
        except ValueError as error:
            self.status.set(str(error))
            return
        self.page_index = number - 1
        self._clear_hit_selection()
        self._render_page()

    def _copy_page(self) -> None:
        if self.preview and self.preview.pages:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.preview.pages[self.page_index])
            self.status.set("已复制本页文字。")

    def _choose_text_destination(self) -> None:
        preview = self.preview
        if self.busy or preview is None or not preview.pages or preview.batch_label is not None:
            return
        page_spec = self.export_pages.get().strip()
        if page_spec:
            try:
                parse_page_range(page_spec, len(preview.pages))
            except ValueError as error:
                self.status.set(str(error))
                self.export_pages_entry.focus_set()
                return
        name = filedialog.asksaveasfilename(
            parent=self.root, title="保存 OFD 文字", defaultextension=".txt",
            filetypes=[("文本文件", "*.txt"), ("Markdown 文件", "*.md")],
            initialfile=preview.source.stem if preview.source else "样例文字",
        )
        if name:
            self._start("正在保存文字…", lambda: save_text(preview, Path(name), page_spec), self._saved)

    def _search_enter(self, _event: tk.Event) -> str:
        self._start_search()
        return "break"

    def _start_search(self) -> None:
        preview = self.preview
        if self.busy or not preview or not preview.pages:
            return
        query = self.search_query.get().strip()
        if not query or len(query) > MAX_QUERY_LENGTH:
            self.status.set(f"请输入 1 到 {MAX_QUERY_LENGTH} 个字符的关键词。")
            return
        case_sensitive = self.search_case.get()
        self._start("正在查找…", lambda: find_preview(preview, query, case_sensitive=case_sensitive), self._search_done)

    def _clear_hit_selection(self) -> None:
        selected = self.hit_table.selection()
        if selected:
            self.hit_table.selection_remove(*selected)

    def _clear_hits(self) -> None:
        self.hits = []
        self.hit_table.delete(*self.hit_table.get_children())
        self.search_results.pack_forget()
        self.preview_text.tag_remove("match", "1.0", "end")
        self._sync_controls()

    def _search_done(self, found: tuple[list[TextHit], bool]) -> None:
        self._clear_hits()
        self.hits, truncated = found
        if not self.hits:
            self.status.set("没有找到匹配文字。")
            return
        for index, hit in enumerate(self.hits):
            self.hit_table.insert("", "end", iid=str(index), values=(hit.page, hit.line, hit.snippet))
        self.search_results.pack(fill="x", pady=(7, 0))
        self.status.set(f"找到 {len(self.hits)} 处{'，还有更多结果' if truncated else ''}。选中一条可跳到对应页。")

    def _select_hit(self, _event: tk.Event) -> None:
        selected = self.hit_table.selection()
        if self.busy or not selected or not self.hits:
            return
        hit = self.hits[int(selected[0])]
        self.page_index = hit.page - 1
        self._render_page(hit)

    def _choose_source(self, *, is_folder: bool) -> None:
        if is_folder:
            name = filedialog.askdirectory(parent=self.root, title="选择 OFD 文件夹", mustexist=True)
        else:
            name = filedialog.askopenfilename(parent=self.root, title="选择 ZIP", filetypes=[("ZIP 压缩包", ("*.zip", "*.ZIP"))])
        if name:
            self._set_batch_source(Path(name))

    def _has_batch_source(self) -> bool:
        return self.source is not None or self._options_before_sample is not None

    def _open_reader_batch(self) -> None:
        if self.busy:
            return
        self.tabs.select(self.batch_tab)
        # The reader shortcut is a way back, never a reason to replace a selected batch.
        if not self._has_batch_source():
            self._choose_invoice_sample()

    def _choose_invoice_sample(self) -> None:
        if self.busy:
            return
        if self._options_before_sample is None:
            self._options_before_sample = self.buyer.get(), self.exclude_duplicates.get()
        self.source = None
        self.source_is_folder = False
        self.buyer.set("")
        self.exclude_duplicates.set(False)
        self._reset_source_filters()
        self.batch_source.set("内置练习：3 份虚构文件，含 1 份一致副本")
        self._start_scan()

    def _reset_source_filters(self) -> None:
        self._scope_notice = "已清除上批筛选。" if self._batch_filtered() else ""
        self._reset_filters()

    def _set_batch_source(self, name: Path) -> None:
        prompt = "可以检查文件，或先选择核对选项。"
        if self._options_before_sample is not None:
            buyer, exclude = self._options_before_sample
            if self.buyer.get() != buyer or self.exclude_duplicates.get() != exclude:
                prompt = "已恢复练习前的设置。请核对购买方和排重选项，再点“检查文件”。"
            self._options_before_sample = None
            self.buyer.set(buyer)
            self.exclude_duplicates.set(exclude)
            self._reset_source_filters()
        elif self.source is not None and name != self.source and (self._batch_filtered() or self.filter_query.get()):
            # Re-selecting the same source via another path is still a recheck.
            try:
                same = name.samefile(self.source)
            except OSError:
                same = False
            if not same:
                self._reset_source_filters()
        self.source = name
        self.source_is_folder = name.is_dir()
        self.batch_source.set(str(name))
        self._clear_batch()
        self.status.set(self._scope_notice + prompt)

    def _clear_batch(self, *_: str) -> None:
        self._scan_notice = self._shown_notice = None
        if self.batch is not None:
            self.status.set("核对条件已变更，请重新检查。")
        self.batch = None
        self._apply_filter()
        self._sync_controls()

    def _start_scan(self) -> None:
        source = self.source
        if self.busy or (source is None and self._options_before_sample is None):
            return
        recursive = self.source_is_folder and self.recursive.get()
        buyer = self.buyer.get().strip()
        exclude_duplicates = self.exclude_duplicates.get()
        self._clear_batch()
        if source is None:
            self._start("正在检查内置练习…", lambda: scan_invoice_sample(buyer, exclude_duplicates), self._batch_ready)
        else:
            token = object()
            self._scan_started = monotonic()
            self._scan_notice = _ScanNotice(token, 0, False)
            next_update = self._scan_started

            def progress(count: int, summarizing: bool) -> None:
                # Worker: send counts only, at most four times a second plus the phase change.
                nonlocal next_update
                now = monotonic()
                if summarizing or now >= next_update:
                    self.result_queue.put(_ScanNotice(token, count, summarizing))
                    next_update = now + _SCAN_PROGRESS_INTERVAL

            self._start("正在检查文件…", lambda: scan_batch(source, recursive, buyer, exclude_duplicates,
                                                       progress=progress), self._batch_ready)

    def _batch_ready(self, batch: Batch) -> None:
        self.batch = batch
        # Update the menu, not the selection. A month absent after a recheck must still match nothing.
        self.month_combo.configure(values=month_choices(batch.rows))
        self._apply_filter()
        notice, self._scope_notice = self._scope_notice, ""
        if batch.has_nested_zips:
            self.status.set(f"{batch.count_text}。{notice}点“查看整批合计”定位外层 ZIP，解压后另行检查。")
        elif self._options_before_sample is not None:
            self.status.set(f"样例检查完成。{batch.count_text}。{notice}点击“导出全部…”即可保存样例 Excel。")
        else:
            self.status.set(f"检查完成。{batch.count_text}。{notice}可筛选、查看合计或导出。")

    def _filter_values(self) -> tuple[str, str, str]:
        return self.filter_status.get(), self.filter_month.get(), self.filter_query.get()

    def _show_read_failures(self) -> None:
        if self.busy or self.batch is None:
            return
        if self._before_failure_filter is not None:
            status, month, query = self._before_failure_filter
            self._before_failure_filter = None
            self.filter_status.set(status)
            self.filter_month.set(month)
            self.filter_query.set(query)
        elif self.batch.read_failures:
            failure_filter = "读取失败", ALL_MONTHS, ""
            previous = self._filter_values() if self._batch_filtered() else None
            if previous == failure_filter:
                return
            self.filter_query.set("")
            self.filter_month.set(ALL_MONTHS)
            self.filter_status.set("读取失败")
            # Store after writes so the traces do not treat this as a manual filter edit.
            self._before_failure_filter = previous
        self._apply_filter()

    def _reset_filters(self) -> None:
        self._before_failure_filter = None
        self.filter_status.set(FILTER_CHOICES[0])
        self.filter_month.set(ALL_MONTHS)
        self.filter_query.set("")

    def _schedule_filter(self, *_: str) -> None:
        if self._before_failure_filter is not None and self._filter_values() != ("读取失败", ALL_MONTHS, ""):
            self._before_failure_filter = None  # A manual edit supersedes the saved scope.
        self.copy_source.state(["disabled"])  # The current row may disappear before the filter runs.
        if self._filter_timer is not None:
            self.root.after_cancel(self._filter_timer)
        self._filter_timer = self.root.after(120, self._apply_filter)

    def _apply_filter(self) -> None:
        if self._filter_timer is not None:
            self.root.after_cancel(self._filter_timer)
            self._filter_timer = None
        self.filtered_rows = select_batch_rows(
            self.batch.rows if self.batch else (), status=self.filter_status.get(), query=self.filter_query.get(),
            month=self.filter_month.get(), sort=self.sort_column, reverse=self.sort_reverse,
        )
        self.batch_page = 0
        self._render_batch_page()

    def _update_sort_headings(self) -> None:
        for column, label, _ in _BATCH_COLUMNS:
            indicator = " ↓" if self.sort_reverse else " ↑"
            self.batch_table.heading(column, text=label + (indicator if self.sort_column == column else ""),
                                     command=lambda column=column: self._sort_batch(column))

    def _sort_batch(self, column: BatchColumn) -> None:
        if self.busy:
            return
        self.sort_reverse = self.sort_column == column and not self.sort_reverse
        self.sort_column = column
        self._update_sort_headings()
        self._apply_filter()

    def _change_batch_page(self, delta: int) -> None:
        page = self.batch_page + delta
        if 0 <= page and page * _BATCH_PAGE_SIZE < len(self.filtered_rows):
            self.batch_page = page
            self._render_batch_page()

    def _render_batch_page(self) -> None:
        self.batch_table.delete(*self.batch_table.get_children())
        start = self.batch_page * _BATCH_PAGE_SIZE
        visible = self.filtered_rows[start:start + _BATCH_PAGE_SIZE]
        for index, row in enumerate(visible, start=start):
            self.batch_table.insert("", "end", iid=str(index), values=(row.label, row.date, row.number, row.seller, row.total, row.file))
        self.batch_table.yview_moveto(0)
        if self.batch is None:
            self.batch_count.set("检查后可查看记录")
        elif not self.batch.rows:
            self.batch_count.set(self.batch.count_text)
        elif not visible:
            month = self.filter_month.get()
            if month != ALL_MONTHS:
                self.batch_count.set(f"开票月份：{month}，匹配 0 条。{self.batch.count_text}。")
            else:
                self.batch_count.set(f"{self.batch.count_text}。未找到符合筛选条件的记录。")
        else:
            self.batch_count.set(f"{self.batch.count_text}。匹配 {len(self.filtered_rows)} 条，显示第 {start + 1}–{start + len(visible)} 条。")
        self._display(self.row_detail, "选中一行可查看来源、金额和提醒。")
        self._sync_controls()

    def _selected_batch_row(self) -> BatchRow | None:
        selected = self.batch_table.selection()
        return self.filtered_rows[int(selected[0])] if self.batch is not None and selected else None

    def _copy_batch_source(self) -> None:
        if self.busy or self._filter_timer is not None:
            return
        row = self._selected_batch_row()
        if row is None or row.source_path is None:
            return
        path = row.source_path
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(str(path))
        except (tk.TclError, UnicodeError):
            self.status.set("未能复制来源路径，请稍后重试。")
            return
        kind = "外层 ZIP 路径" if path.suffix.lower() == ".zip" else "OFD 文件路径"
        self.status.set(f"已复制扫描时的 {kind}。文件可能已移动或更换。")

    def _open_selected_row(self) -> None:
        row = self._selected_batch_row()
        if self.busy or row is None or row.local_source is None:
            return
        batch = self.batch
        self.preview = None
        self._invoice_source = None
        self.page_index = 0
        self.document_name.set("尚未打开所选原文")
        self.page_label.set("0 页")
        self.jump_number.set("")
        self._clear_hits()
        self._display(self.preview_text, "尚未打开所选原文。")

        def read() -> Preview | str:
            try:
                return row.preview()
            except OSError:
                return "文件已移动、无法读取或不在原文件夹内。"
            except OFDError:
                return "无法读取这个 OFD 文件。"
            except ValueError:
                return "文件已更改或无法读取。"

        def show(result: Preview | str) -> None:
            if self.batch is not batch or self._selected_batch_row() is not row:
                self.status.set("选择已改变，未显示先前记录的原文。")
            elif isinstance(result, str):
                self.status.set(f"未打开所选原文：{result}可选其他记录，或重新检查。")
            else:
                self._preview_ready(result)
                self.tabs.select(self.reader_tab)

        self._start("正在读取所选原文…", read, show)

    def _show_selected_row(self, _event: tk.Event) -> None:
        row = self._selected_batch_row()
        self._sync_controls()
        if row is None:
            self._display(self.row_detail, "选中一行可查看来源、金额和提醒。")
            return
        invoice = row.result.invoice
        lines = [f"文件  {row.result.file}"]
        if invoice is not None:
            lines.extend((f"发票号码  {row.number or '缺少'}    开票日期  {row.date or '缺少'}",
                          f"购买方  {row.buyer or '缺少'}    销售方  {row.seller or '缺少'}",
                          f"金额  {invoice.amount_without_tax or '缺少'}    税额  {invoice.tax_amount or '缺少'}    价税合计  {row.total or '缺少'}"))
        lines.extend("• " + message for message in (row.messages or ("无提醒",)))
        if row.archive_ordinal is not None:
            lines.append(f"扫描时位置：包内第 {row.archive_ordinal} 项（含目录和非 OFD 条目）。")
        if row.archive_ordinal is not None and row.local_unavailable:
            lines.append("此 ZIP 条目未能读取或来源已变化；仅显示位置，请重新检查。")
        elif row.local_unavailable:
            lines.append("未能确认本机来源或文件已变化；仅显示位置，请重新检查。")
        elif row.local_source is None:
            lines.append("此来源仅显示位置，不可直接打开。")
        self._display(self.row_detail, "\n".join(lines))

    def _show_batch_summary(self, *, filtered: bool = False) -> None:
        if self.busy or self.batch is None:
            return
        if filtered and self._filter_timer is not None:
            self._apply_filter()
        text = filtered_summary(self.batch, self.filtered_rows) if filtered else self.batch.review
        summary = tk.Toplevel(self.root)
        summary.title("筛选结果合计" if filtered else "整批合计")
        summary.transient(self.root)
        summary.geometry("650x360")
        content = ttk.Frame(summary, padding=10)
        content.pack(fill="both", expand=True)
        self._display(self._text_area(content, height=9, expand=True), text)
        close = ttk.Button(content, text="关闭", command=summary.destroy)
        close.pack(anchor="e", pady=(7, 0))
        summary.bind("<Escape>", lambda _: summary.destroy())
        if filtered:
            # Do not let the underlying filter change while these figures are displayed.
            summary.grab_set()
            close.focus_set()

    def _choose_batch_destination(self, *, filtered: bool = False) -> None:
        batch = self.batch
        if self.busy or batch is None:
            return
        if self._filter_timer is not None:
            self._apply_filter()
        rows = tuple(self.filtered_rows) if filtered else None
        if not batch.rows:
            self.status.set("内层 ZIP 未展开，暂无可导出记录。请点“查看整批合计”查看处理方法。")
            return
        if rows == ():
            self.status.set("当前没有可以导出的记录。")
            return
        export_rows = batch.rows if rows is None else rows
        if batch.read_failures and any(row.result.invoice is not None for row in export_rows):
            notice = f"整批有 {batch.read_failures} 条读取失败，失败记录不计入金额。"
            if batch.has_nested_zips:
                notice += "\n另有内层 ZIP 未展开，也不计入金额。"
            notice += "\n\n继续导出？如需先定位问题，选“否”后点“只看读取失败”。"
            if not messagebox.askyesno("部分文件未读到", notice, default="no", parent=self.root):
                self.status.set("已取消，未导出。可点“只看读取失败”查看。")
                return
        filename = "筛选结果" if filtered else "发票汇总"
        if self._options_before_sample is not None:
            filename = "样例" + filename
            if batch.exclude_duplicates:
                filename += "-排重对照"
        title = "导出筛选结果" if filtered else "导出全部记录"
        if batch.has_nested_zips:
            title = ("导出筛选结果" if filtered else "导出全部已查记录") + "（不含内层 ZIP）"
        self._save_report_as(batch, rows, title=title, filename=filename)

    def _save_report_as(self, batch: Batch, rows: tuple[BatchRow, ...] | None, *, title: str, filename: str) -> None:
        name = filedialog.asksaveasfilename(
            parent=self.root, title=title, defaultextension=".xlsx",
            initialfile=filename, filetypes=[("Excel 工作簿", "*.xlsx"), ("CSV 文件", "*.csv")],
        )
        if name:
            def saved(path: Path) -> None:
                if batch.has_nested_zips:
                    self.status.set(f"本次导出不含内层 ZIP。已保存到 {path}")
                else:
                    self._saved(path)

            self._start("正在导出…", lambda: save_batch(batch, Path(name), rows, relative_sources=True), saved)
        else:
            # A previous success may refer to a different export scope.
            self.status.set("已取消保存，未导出。")

    def _saved(self, path: Path) -> None:
        self.status.set(f"已保存到 {path}")

    def _start(self, status: str, job: Callable[[], Any], receive: Callable[[Any], None]) -> None:
        if self.busy:
            return
        self.busy = True
        self.status.set(status)
        self.progress.start(12)
        self._sync_controls()

        token = self._scan_notice.token if self._scan_notice is not None else None

        def run() -> None:
            try:
                result = job()
            except Exception as exc:
                self.result_queue.put((receive, None, exc, token))
            else:
                self.result_queue.put((receive, result, None, token))

        threading.Thread(target=run, daemon=True).start()
        self.root.after(50, self._receive)

    def _receive(self) -> None:
        while True:
            try:
                event = self.result_queue.get_nowait()
            except queue.Empty:
                current = self._scan_notice
                if (current is not None and current != self._shown_notice
                        and monotonic() - self._scan_started >= _SCAN_PROGRESS_DELAY):
                    suffix = "，正在汇总…" if current.summarizing else "…"
                    self.status.set(f"已检查 {current.count} 条{suffix}")
                    self._shown_notice = current
                self.root.after(50, self._receive)
                return
            if not isinstance(event, _ScanNotice):
                receive, result, error, token = event
                break  # An available completion takes precedence over progress.
            if self._scan_notice is not None and event.token is self._scan_notice.token:
                self._scan_notice = event
        current = self._scan_notice
        self._scan_notice = self._shown_notice = None
        self.busy = False
        self.progress.stop()
        if token is not None and (current is None or token is not current.token):
            self._sync_controls()
            return  # This batch was invalidated before its worker returned.
        if error is None:
            receive(result)
        else:
            self.status.set("操作未完成。")
            messagebox.showerror("ofdkit", _error_text(error), parent=self.root)
        self._sync_controls()

    def _sync_controls(self) -> None:
        pages = self.preview.pages if self.preview else ()
        active = not self.busy
        reader = active and bool(pages)
        batch = active and self.batch is not None
        row = self._selected_batch_row()
        snapshot = self.preview is not None and self.preview.batch_label is not None
        has_source = self._has_batch_source()
        opened_file = self.preview is not None and self.preview.source is not None
        if opened_file:
            self.reader_batch.grid_remove()
            self.export_current.grid()
        else:
            self.export_current.grid_remove()
            self.reader_batch.configure(text="返回批量复核" if has_source else "试用发票样例")
            self.reader_batch.grid()
        can_restore = self._before_failure_filter is not None
        self.only_read_failures.configure(text="返回原筛选" if can_restore else "只看读取失败")
        states = (
            (self.open_selected, batch and row is not None and row.local_source is not None),
            (self.copy_source, batch and self._filter_timer is None and row is not None and row.source_path is not None),
            (self.diagnostic_button, active and not snapshot), (self.export_current, active and self._invoice_source is not None),
            (self.reader_batch, active and not opened_file),
            (self.open_file, active), (self.open_sample, active), (self.recent_button, active and bool(self.recent_files)),
            (self.previous_page, reader and self.page_index > 0),
            (self.next_page, reader and self.page_index + 1 < len(pages)),
            (self.copy_text, reader and bool(pages[self.page_index])), (self.save_text, reader and not snapshot),
            (self.export_pages_entry, reader and not snapshot), (self.jump_entry, reader), (self.jump_button, reader),
            (self.search_entry, reader), (self.search_button, reader), (self.clear_search, reader and bool(self.hits)),
            (self.case_toggle, reader),
            (self.try_invoice_sample, active), (self.select_folder, active), (self.select_zip, active),
            (self.recursion_toggle, active and self.source_is_folder),
            (self.duplicate_toggle, active), (self.buyer_entry, active),
            (self.check_batch, active and has_source),
            (self.export_all, batch and bool(self.batch.rows)), (self.export_filtered, batch and bool(self.filtered_rows)),
            (self.show_summary, batch),
            (self.show_filtered_summary, batch),
            (self.filter_combo, batch), (self.month_combo, batch), (self.filter_entry, batch), (self.clear_filters, batch),
            (self.only_read_failures, batch and (can_restore or self.batch.read_failures > 0)),
            (self.previous_batch, batch and self.batch_page > 0),
            (self.next_batch, batch and (self.batch_page + 1) * _BATCH_PAGE_SIZE < len(self.filtered_rows)),
        )
        for widget, enabled in states:
            widget.state(["!disabled" if enabled else "disabled"])
        self.cross_search.sync(active)

    def _close(self) -> None:
        if self.busy:
            self.status.set("当前操作完成后即可关闭窗口。")
        else:
            self.root.destroy()


def _error_text(error: Exception) -> str:
    if isinstance(error, PermissionError):
        return "没有权限读写这个文件。如果它已在 Excel 中打开，请关闭后再试。"
    if isinstance(error, FileNotFoundError):
        return "找不到这个文件或文件夹。请重新选择路径。"
    if isinstance(error, OFDError):
        return f"无法读取这个 OFD 文件。\n\n{error}"
    return str(error) or "操作失败，请检查文件和保存位置后重试。"
