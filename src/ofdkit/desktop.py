"""Optional, local desktop window for people who prefer file dialogs to commands."""

from __future__ import annotations

import queue
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .batch import InvoiceFile, check_buyer, find_ofd_files, problems, read_invoice_files, summary
from .document import OFDDocument
from .errors import OFDError
from .export_output import atomic_output, output_path
from .report import summary_text
from .xlsx import write_invoices_xlsx

try:
    import tkinter as tk
    from tkinter import filedialog, font, messagebox, ttk
    from tkinter.scrolledtext import ScrolledText
except ImportError:
    tk = None  # type: ignore[assignment]


@dataclass(frozen=True)
class _Preview:
    source: Path
    pages: tuple[str, ...]
    warning_count: int


@dataclass(frozen=True)
class _Batch:
    sources: list[Path]
    results: list[InvoiceFile]
    exclude_duplicates: bool
    review: str


def _read_preview(source: Path) -> _Preview:
    with OFDDocument(source) as document:
        pages = []
        warning_count = 0
        for page in document.pages:
            try:
                pages.append(page.text())
            except OFDError:
                pages.append("")
                warning_count += 1
        return _Preview(source, tuple(pages), warning_count + len(document.warnings))


def _save_text(preview: _Preview, destination: Path) -> Path:
    path = output_path(destination, [preview.source])
    if path.suffix.lower() != ".txt":
        raise ValueError("请选择以 .txt 结尾的文件名。")
    with atomic_output(path) as stream:
        stream.write("\n\n".join(preview.pages).encode("utf-8"))
    return path


def _scan(source: Path, recursive: bool, buyer: str, exclude_duplicates: bool) -> _Batch:
    files, missing = find_ofd_files([source], recursive)
    if missing:
        raise ValueError(f"找不到 {missing[0]}。请重新选择。")
    if not files:
        hint = "可以勾选“包含子文件夹”后重新检查。" if not recursive else ""
        raise ValueError(f"这个文件夹里没有找到 OFD 文件。{hint}")

    results = read_invoice_files(files)
    if buyer:
        check_buyer(results, [buyer])
    lines = [summary_text(summary(results, exclude_duplicates=exclude_duplicates))]
    directory = source if source.is_dir() else source.parent
    shown = 0
    issue_count = 0
    for result in results:
        issues = problems(result)
        if not issues:
            continue
        issue_count += 1
        if shown < 15:
            path = Path(result.file)
            label = path.relative_to(directory) if path.is_relative_to(directory) else path
            lines.append(f"• {label}　{'；'.join(issues)}")
            shown += 1
    if issue_count:
        lines.insert(1, f"\n{issue_count} 个文件有提示。详细记录见导出的 Excel。")
    if issue_count > shown:
        lines.append(f"……还有 {issue_count - shown} 个文件有提示。")
    return _Batch(files, results, exclude_duplicates, "\n".join(lines))


def _save_workbook(batch: _Batch, destination: Path) -> Path:
    path = output_path(destination, batch.sources)
    if path.suffix.lower() != ".xlsx":
        raise ValueError("请选择以 .xlsx 结尾的文件名。")
    with atomic_output(path) as stream:
        write_invoices_xlsx(batch.results, stream, exclude_duplicates=batch.exclude_duplicates)
    return path


def main() -> int:
    """Launch the desktop window, returning a CLI status if it cannot start."""
    if tk is None:
        print("无法打开窗口。请安装带 Tkinter 的 Python，或继续使用 ofdkit 命令行。", file=sys.stderr)
        return 2
    try:
        root = tk.Tk()
    except tk.TclError:
        print("无法打开窗口。请在桌面环境中运行，并确认 Python 支持 Tkinter。", file=sys.stderr)
        return 2
    _Window(root)
    root.mainloop()
    return 0


class _Window:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.preview: _Preview | None = None
        self.page_index = 0
        self.batch: _Batch | None = None
        self.source: Path | None = None
        self.source_is_folder = False
        self.busy = False
        self.result_queue: queue.Queue[tuple[Callable[[Any], None], Any, Exception | None]] = queue.Queue()

        root.title("ofdkit · OFD 文件工具")
        root.geometry("860x620")
        root.minsize(650, 505)
        root.protocol("WM_DELETE_WINDOW", self._close)
        self.heading_font = font.nametofont("TkDefaultFont").copy()
        self.heading_font.configure(size=19, weight="bold")

        layout = ttk.Frame(root, padding=(20, 15, 20, 12))
        layout.pack(fill="both", expand=True)
        ttk.Label(layout, text="ofdkit  OFD 文件工具", font=self.heading_font).pack(anchor="w")
        ttk.Label(layout, text="在本机提取 OFD 文字，或将多份发票汇总到 Excel。").pack(anchor="w", pady=(3, 12))

        tabs = ttk.Notebook(layout)
        tabs.pack(fill="both", expand=True)
        self._add_preview_tab(tabs)
        self._add_batch_tab(tabs)

        footer = ttk.Frame(layout)
        footer.pack(fill="x", pady=(10, 0))
        self.status = tk.StringVar(value="请选择文件开始。")
        ttk.Label(footer, textvariable=self.status, wraplength=540).pack(side="left", fill="x", expand=True)
        self.progress = ttk.Progressbar(footer, mode="indeterminate", length=86)
        self.progress.pack(side="right", padx=(10, 0))
        self._sync_controls()

    def _add_preview_tab(self, tabs: ttk.Notebook) -> None:
        tab = ttk.Frame(tabs, padding=12)
        tabs.add(tab, text="查看 OFD")
        controls = ttk.Frame(tab)
        controls.pack(fill="x", pady=(0, 8))
        self.open_file = self._button(controls, "打开 OFD…", self._choose_document)
        self.copy_text = self._button(controls, "复制本页", self._copy_page)
        self.save_text = self._button(controls, "保存全文…", self._choose_text_destination)

        self.document_name = tk.StringVar(value="打开一个 OFD 文件来查看提取的文字。")
        ttk.Label(tab, textvariable=self.document_name, wraplength=570).pack(fill="x", pady=(0, 8))
        self.preview_text = self._text_area(tab)
        self._display(self.preview_text, "提取结果会按页显示在这里。")

        pages = ttk.Frame(tab)
        pages.pack(fill="x", pady=(9, 0))
        self.previous_page = self._button(pages, "上一页", lambda: self._change_page(-1))
        self.next_page = self._button(pages, "下一页", lambda: self._change_page(1))
        self.page_label = tk.StringVar()
        ttk.Label(pages, textvariable=self.page_label).pack(side="left", padx=(4, 0))

    def _add_batch_tab(self, tabs: ttk.Notebook) -> None:
        tab = ttk.Frame(tabs, padding=12)
        tabs.add(tab, text="批量导出 Excel")
        selectors = ttk.Frame(tab)
        selectors.pack(fill="x", pady=(0, 6))
        self.select_folder = self._button(selectors, "选择文件夹…", lambda: self._choose_source(is_folder=True))
        self.select_zip = self._button(selectors, "选择 ZIP…", lambda: self._choose_source(is_folder=False))
        self.batch_source = tk.StringVar(value="请先选择包含 OFD 文件的文件夹或 ZIP 压缩包。")
        ttk.Label(tab, textvariable=self.batch_source, wraplength=570).pack(fill="x", pady=(0, 7))

        options = ttk.Frame(tab)
        options.pack(fill="x", pady=(0, 6))
        self.recursive = tk.BooleanVar(value=False)
        self.recursion_toggle = ttk.Checkbutton(options, text="包含子文件夹", variable=self.recursive)
        self.recursion_toggle.pack(side="left", padx=(0, 15))
        self.exclude_duplicates = tk.BooleanVar(value=False)
        self.duplicate_toggle = ttk.Checkbutton(options, text="合计时排除重复发票", variable=self.exclude_duplicates)
        self.duplicate_toggle.pack(side="left")

        buyer_row = ttk.Frame(tab)
        buyer_row.pack(fill="x", pady=(0, 8))
        ttk.Label(buyer_row, text="核对购买方（选填）").pack(side="left", padx=(0, 6))
        self.buyer = tk.StringVar()
        self.buyer_entry = ttk.Entry(buyer_row, textvariable=self.buyer, width=25)
        self.buyer_entry.pack(side="left", fill="x", expand=True)
        ttk.Label(buyer_row, text="公司全名或税号").pack(side="left", padx=(7, 0))

        actions = ttk.Frame(tab)
        actions.pack(fill="x", pady=(0, 8))
        self.check_batch = self._button(actions, "检查文件", self._start_scan)
        self.save_workbook = self._button(actions, "保存 Excel…", self._choose_workbook_destination)
        self.review_text = self._text_area(tab)
        self._display(self.review_text, "先检查文件，再查看识别结果和提示。")
        for option in (self.recursive, self.buyer, self.exclude_duplicates):
            option.trace_add("write", self._clear_batch)

    @staticmethod
    def _button(parent: ttk.Frame, text: str, command: Callable[[], None]) -> ttk.Button:
        button = ttk.Button(parent, text=text, command=command)
        button.pack(side="left", padx=(0, 7))
        return button

    @staticmethod
    def _text_area(parent: ttk.Frame) -> ScrolledText:
        area = ScrolledText(parent, height=6, wrap="word", padx=12, pady=9, font="TkTextFont")
        area.pack(fill="both", expand=True)
        return area

    @staticmethod
    def _display(area: ScrolledText, text: str) -> None:
        area.configure(state="normal")
        area.delete("1.0", "end")
        area.insert("1.0", text)
        area.configure(state="disabled")

    def _choose_document(self) -> None:
        name = filedialog.askopenfilename(
            parent=self.root, title="打开 OFD", filetypes=[("OFD 文件", ("*.ofd", "*.OFD")), ("所有文件", "*")],
        )
        if name:
            source = Path(name)
            self._start("正在提取文字…", lambda: _read_preview(source), self._preview_ready)

    def _preview_ready(self, preview: _Preview) -> None:
        self.preview = preview
        self.page_index = 0
        self.document_name.set(preview.source.name)
        self._render_page()
        notice = f"，发现 {preview.warning_count} 处读取提示" if preview.warning_count else ""
        self.status.set(f"已读取 {len(preview.pages)} 页{notice}。")

    def _render_page(self) -> None:
        assert self.preview is not None
        pages = self.preview.pages
        if not pages:
            self._display(self.preview_text, "这个 OFD 文件没有可读取的页面。")
            self.page_label.set("0 页")
        else:
            content = pages[self.page_index]
            shown = content[:250_000]
            if len(shown) < len(content):
                shown += "\n\n……本页文字较长，使用“保存全文”可保留全部内容。"
            empty = "本页没有可提取的文字，可能是扫描页，也可能未能读取。"
            self._display(self.preview_text, shown or empty)
            self.page_label.set(f"第 {self.page_index + 1} / {len(pages)} 页")
        self._sync_controls()

    def _change_page(self, change: int) -> None:
        if self.preview and 0 <= self.page_index + change < len(self.preview.pages):
            self.page_index += change
            self._render_page()

    def _copy_page(self) -> None:
        if self.preview and self.preview.pages:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.preview.pages[self.page_index])
            self.status.set("已复制本页文字。")

    def _choose_text_destination(self) -> None:
        preview = self.preview
        if preview is None:
            return
        name = filedialog.asksaveasfilename(
            parent=self.root, title="保存全文", defaultextension=".txt", filetypes=[("文本文件", "*.txt")],
            initialfile=f"{preview.source.stem}.txt",
        )
        if name:
            self._start("正在保存文字…", lambda: _save_text(preview, Path(name)), self._saved)

    def _choose_source(self, *, is_folder: bool) -> None:
        if is_folder:
            name = filedialog.askdirectory(parent=self.root, title="选择 OFD 文件夹", mustexist=True)
        else:
            name = filedialog.askopenfilename(
                parent=self.root, title="选择 ZIP", filetypes=[("ZIP 压缩包", ("*.zip", "*.ZIP"))],
            )
        if name:
            self.source = Path(name)
            self.source_is_folder = is_folder
            self.batch_source.set(str(self.source))
            self._clear_batch()

    def _clear_batch(self, *_: str) -> None:
        self.batch = None
        self._display(self.review_text, "点击“检查文件”，查看这次识别的结果和提示。")
        self._sync_controls()

    def _start_scan(self) -> None:
        source = self.source
        if source is None:
            return
        recursive = self.source_is_folder and self.recursive.get()
        buyer = self.buyer.get().strip()
        exclude_duplicates = self.exclude_duplicates.get()
        self._clear_batch()
        self._start("正在检查文件…", lambda: _scan(source, recursive, buyer, exclude_duplicates), self._batch_ready)

    def _batch_ready(self, batch: _Batch) -> None:
        self.batch = batch
        self._display(self.review_text, batch.review)
        self.status.set("检查完成，可以保存 Excel。")

    def _choose_workbook_destination(self) -> None:
        batch = self.batch
        if batch is None:
            return
        name = filedialog.asksaveasfilename(
            parent=self.root, title="保存 Excel", defaultextension=".xlsx", initialfile="发票汇总.xlsx",
            filetypes=[("Excel 工作簿", "*.xlsx")],
        )
        if name:
            self._start("正在保存 Excel…", lambda: _save_workbook(batch, Path(name)), self._saved)

    def _saved(self, path: Path) -> None:
        self.status.set(f"已保存到 {path}")

    def _start(self, status: str, job: Callable[[], Any], receive: Callable[[Any], None]) -> None:
        self.busy = True
        self.status.set(status)
        self.progress.start(12)
        self._sync_controls()

        def run() -> None:
            try:
                result = job()
            except Exception as exc:
                self.result_queue.put((receive, None, exc))
            else:
                self.result_queue.put((receive, result, None))

        threading.Thread(target=run, daemon=True).start()
        self.root.after(50, self._receive)

    def _receive(self) -> None:
        try:
            receive, result, error = self.result_queue.get_nowait()
        except queue.Empty:
            self.root.after(50, self._receive)
            return
        self.busy = False
        self.progress.stop()
        if error is None:
            receive(result)
        else:
            self.status.set("操作未完成。")
            messagebox.showerror("ofdkit", _error_text(error), parent=self.root)
        self._sync_controls()

    def _sync_controls(self) -> None:
        pages = self.preview.pages if self.preview else ()
        active = not self.busy
        states = (
            (self.open_file, active),
            (self.previous_page, active and self.page_index > 0),
            (self.next_page, active and self.page_index + 1 < len(pages)),
            (self.copy_text, active and bool(pages and pages[self.page_index])),
            (self.save_text, active and any(pages)),
            (self.select_folder, active),
            (self.select_zip, active),
            (self.recursion_toggle, active and self.source_is_folder),
            (self.duplicate_toggle, active),
            (self.buyer_entry, active),
            (self.check_batch, active and self.source is not None),
            (self.save_workbook, active and self.batch is not None),
        )
        for widget, enabled in states:
            widget.state(["!disabled" if enabled else "disabled"])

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
