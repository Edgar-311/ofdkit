"""Entry point of the portable Windows GUI."""

import sys


def main() -> int:
    if sys.argv[1:] == ["--self-test"]:
        import time
        import tkinter
        import warnings
        import xml.etree.ElementTree as ET
        from dataclasses import replace
        from importlib import resources
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from tkinter import filedialog, messagebox
        from zipfile import ZipFile

        from ofdkit.batch import InvoiceFile
        from ofdkit.desktop import _Window
        from ofdkit.desktop_data import sample_preview, save_batch, scan_invoice_sample
        from ofdkit.onboarding import sample_resource
        from ofdkit.xlsx import write_invoices_xlsx

        root = tkinter.Tk()
        try:
            root.withdraw()
            # Exercise the packaged button without touching the system clipboard.
            copied = []
            root.clipboard_clear = copied.clear
            root.clipboard_append = copied.append
            window = _Window(root)
            sample = sample_preview()
            root.update_idletasks()
            if len(sample.pages) != 3 or not all(sample.pages):
                return 2
            batch = scan_invoice_sample("", True)
            if len(batch.rows) != 3 or sum(row.result.duplicate for row in batch.rows) != 2:
                return 2
            with TemporaryDirectory() as directory:
                folder = Path(directory)
                standalone = folder / "普通样例.ofd"
                standalone.write_bytes(sample_resource().read_bytes())
                (folder / "样例下载.ZIP").write_bytes(sample_resource().read_bytes())
                archive = folder / "另批" / "手选.zip"
                archive.parent.mkdir()
                # A long member label is never a path to create on disk.
                member = "批量检查资料/" * 40 + "同名.ofd"
                with ZipFile(archive, "w") as z, warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    z.writestr("说明.txt", b"synthetic note")
                    z.writestr(member, sample_resource().read_bytes())
                    z.writestr(member, b"not an OFD")  # Name-only lookup would choose this one.
                def wait_for_job():
                    end = time.monotonic() + 5
                    while window.busy and time.monotonic() < end:
                        root.update()
                        time.sleep(0.01)
                    return not window.busy

                # First run: reach the invoice exercise directly from the initial reader.
                if window.tabs.select() != str(window.reader_tab) or not window.reader_batch.winfo_manager():
                    return 2
                window.reader_batch.invoke()
                if (not wait_for_job() or window.tabs.select() != str(window.batch_tab)
                        or len(window.filtered_rows) != 3):
                    return 2
                dialog = filedialog.asksaveasfilename

                def export_exercise(target):
                    def choose(**options):
                        name = options["initialfile"] + options["defaultextension"]
                        return str(target) if name == target.name and not target.exists() else ""

                    try:
                        filedialog.asksaveasfilename = choose
                        window.export_all.invoke()
                    finally:
                        filedialog.asksaveasfilename = dialog
                    return wait_for_job() and target.is_file()

                first = folder / "样例发票汇总.xlsx"
                if not export_exercise(first):
                    return 2
                with ZipFile(first) as workbook:
                    sheet = ET.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
                    if (sheet.findtext('.//{*}c[@r="M5"]/{*}v') != "265.00"
                            or sheet.findtext('.//{*}c[@r="M6"]/{*}v') != "159.00"):
                        return 2
                first_batch = window.batch
                # Cancelling a filtered save must not leave the full workbook's success visible.
                original = first.read_bytes()
                window.filter_status.set("无提醒")
                try:
                    filedialog.asksaveasfilename = lambda **kw: ""
                    window._shortcut_save(None)
                finally:
                    filedialog.asksaveasfilename = dialog
                if (window.status.get() != "已取消保存，未导出。" or first.read_bytes() != original
                        or [row.total for row in window.filtered_rows] != ["53.00"]):
                    return 2
                window.tabs.select(window.reader_tab)
                window.open_sample.invoke()
                if (not wait_for_job() or not window.preview or window.preview.pages != sample.pages
                        or window.reader_batch.cget("text") != "返回批量复核"):
                    return 2
                window.reader_batch.invoke()
                if window.tabs.select() != str(window.batch_tab) or window.batch is not first_batch:
                    return 2
                # Re-run the printed exercise without suggesting the original file for replacement.
                window.clear_filters.invoke()
                window.duplicate_toggle.invoke()
                window.check_batch.invoke()
                if not wait_for_job() or window.batch is None or not window.batch.exclude_duplicates:
                    return 2
                comparison = folder / "样例发票汇总-排重对照.xlsx"
                if not export_exercise(comparison) or first.read_bytes() != original:
                    return 2
                with ZipFile(comparison) as workbook:
                    sheet = ET.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
                    if (sheet.findtext('.//{*}c[@r="M4"]/{*}v') != "106.00"
                            or sheet.findtext('.//{*}c[@r="M5"]/{*}v') != "159.00"):
                        return 2
                window.recursive.set(True)
                for source, expected_path, expected in (
                    (folder, standalone, standalone.name),
                    (folder, archive, "包内第 2 项"),
                    (archive, archive, "包内第 2 项"),
                ):
                    if source == archive:
                        # A new ZIP must not inherit the previous folder's export scope.
                        window.filter_status.set("普通文档")
                        window.filter_query.set("普通样例")
                    window.open_path(source)
                    window.check_batch.invoke()
                    if not wait_for_job() or window.batch is None:
                        return 2
                    if window.filter_status.get() != "全部记录" or window.filter_query.get():
                        return 2
                    if len(window.filtered_rows) != len(window.batch.rows):
                        return 2
                    if source == folder and sum(row.file == "样例下载.ZIP" and "普通文档" in row.statuses
                                                for row in window.filtered_rows) != 1:
                        return 2
                    index = next(i for i, row in enumerate(window.filtered_rows)
                                 if row.source_path == expected_path.absolute() and row.local_source is not None)
                    window.batch_table.selection_set(str(index))
                    root.update()
                    window.copy_source.invoke()
                    if copied != [str(expected_path.absolute())]:
                        return 2
                    window.open_selected.invoke()
                    if (not wait_for_job() or window.tabs.select() != str(window.reader_tab) or not window.preview
                            or expected not in (window.preview.batch_label or "") or window.preview.pages != sample.pages):
                        return 2
                    window.tabs.select(window.batch_tab)
                    if window._selected_batch_row() is not window.filtered_rows[index]:
                        return 2
                # A partial download must stay visible in the frozen app's failure list.
                partial = folder / "未完成.zip"
                partial.write_bytes(archive.read_bytes()[:16])
                window.open_path(folder)
                window.check_batch.invoke()
                if not wait_for_job() or window.batch is None or window.batch.unchecked_zips != 1:
                    return 2
                window.only_read_failures.invoke()
                if [row.file for row in window.filtered_rows].count(partial.name) != 1:
                    return 2
                window.batch_table.selection_set(str(next(i for i, row in enumerate(window.filtered_rows)
                                                          if row.file == partial.name)))
                root.update()
                window.copy_source.invoke()
                if copied != [str(partial.absolute())]:
                    return 2
                subset = folder / "失败记录.xlsx"
                confirm = messagebox.askyesno
                try:
                    # A failure-only export must never wait for an unattended confirmation.
                    messagebox.askyesno = lambda *args, **kw: False
                    filedialog.asksaveasfilename = lambda **kw: str(subset)
                    window.export_filtered.invoke()
                finally:
                    messagebox.askyesno = confirm
                    filedialog.asksaveasfilename = dialog
                if not wait_for_job() or not subset.exists():
                    return 2
                with ZipFile(subset) as workbook:
                    strings = workbook.read("xl/sharedStrings.xml").decode("utf-8")
                    labels = {t.text for t in ET.fromstring(strings).iterfind(".//{*}t")}
                    if "仅含筛选结果，非整批" not in strings or partial.name not in labels:
                        return 2
                # Mix the bundled invoices with the undated documents and failures above.
                practice = resources.files("ofdkit").joinpath("samples").joinpath("invoice-practice.zip")
                (folder / "练习.zip").write_bytes(practice.read_bytes())
                window.clear_filters.invoke()
                window.check_batch.invoke()
                if not wait_for_job() or window.batch is None:
                    return 2
                window.month_combo.current(1)
                monthly = folder / "按月.xlsx"
                prompts = []

                def accept_warning(title, text, **kwargs):
                    prompts.append((title, text, kwargs.get("default")))
                    return len(prompts) == 2  # First decline, then confirm the same scope.

                try:
                    filedialog.asksaveasfilename = lambda **kw: str(monthly) if kw["title"] == "导出筛选结果" else ""
                    messagebox.askyesno = accept_warning
                    window._shortcut_save(None)  # Save before the filter timer fires.
                    if monthly.exists() or window.busy or "已取消，未导出" not in window.status.get():
                        return 2
                    window._shortcut_save(None)
                finally:
                    messagebox.askyesno = confirm
                    filedialog.asksaveasfilename = dialog
                if (len(prompts) != 2 or prompts[0] != prompts[1] or prompts[0][0] != "部分文件未读到"
                        or "失败记录不计入金额" not in prompts[0][1] or prompts[0][2] != "no"):
                    return 2
                if (not wait_for_job() or not monthly.exists() or window.filter_month.get() != "2026-01"
                        or len(window.filtered_rows) != 3):
                    return 2
                with ZipFile(monthly) as workbook:
                    strings = workbook.read("xl/sharedStrings.xml").decode("utf-8")
                    labels = {t.text for t in ET.fromstring(strings).iterfind(".//{*}t")}
                    if ("仅含筛选结果，非整批" not in strings or "未完成.zip" in strings
                            or str(Path("练习.zip") / "01_练习甲.ofd") not in labels
                            or b"<v>265.00</v>" not in workbook.read("xl/worksheets/sheet1.xml")):
                        return 2
                # Read the two real dialogs in the frozen app, not just the data helpers.
                def dialog_text(widget):
                    if isinstance(widget, tkinter.Text):
                        return widget.get("1.0", "end-1c")
                    return "".join(dialog_text(child) for child in widget.winfo_children())

                window.try_invoice_sample.invoke()
                if not wait_for_job() or window.batch is None:
                    return 2
                window.filter_status.set("无提醒")
                for button, title, count, amount in (
                    (window.show_filtered_summary, "筛选结果合计", 1, "53.00"),
                    (window.show_summary, "整批合计", 3, "265.00"),
                ):
                    button.invoke()
                    root.update_idletasks()
                    dialogs = [child for child in root.winfo_children()
                               if isinstance(child, tkinter.Toplevel) and child.title() == title]
                    if len(dialogs) != 1:
                        return 2
                    text = dialog_text(dialogs[0])
                    dialogs[0].destroy()
                    if f"共 {count} 条记录" not in text or f"价税合计 {amount} 元" not in text:
                        return 2
                    if count == 1 and ("265.00" in text or "159.00" in text):
                        return 2
                # An inner ZIP is outside the checked scope, not an extra invoice or read failure.
                delivery = folder / "交接"
                delivery.mkdir()
                outer = delivery / "外层.zip"
                with ZipFile(outer, "w") as z:
                    z.writestr("原包.ZIP", practice.read_bytes())
                window.open_path(outer)
                window.check_batch.invoke()
                if (not wait_for_job() or window.batch is None or window.batch.rows or window.batch.read_failures
                        or "内层 ZIP 未展开" not in window.status.get() or not window.export_all.instate(["disabled"])):
                    return 2
                with practice.open("rb") as stream, ZipFile(stream) as bundled, ZipFile(outer, "a") as z:
                    z.writestr("可读.ofd", bundled.read("01_练习甲.ofd"))
                for source in (outer, delivery):
                    window.open_path(source)
                    window.check_batch.invoke()
                    if (not wait_for_job() or "内层 ZIP 未展开" not in window.status.get()
                            or len(window.filtered_rows) != 1 or window.batch.read_failures):
                        return 2
                window.month_combo.current(1)
                scoped = folder / "已查.xlsx"
                try:
                    filedialog.asksaveasfilename = lambda **kw: str(scoped) if "不含内层 ZIP" in kw["title"] else ""
                    window._shortcut_save(None)
                finally:
                    filedialog.asksaveasfilename = dialog
                if not wait_for_job() or not scoped.exists() or "不含内层 ZIP" not in window.status.get():
                    return 2
                with ZipFile(scoped) as workbook:
                    if ("原包.ZIP" in workbook.read("xl/sharedStrings.xml").decode("utf-8")
                            or b"<v>106.00</v>" not in workbook.read("xl/worksheets/sheet1.xml")):
                        return 2
                report = save_batch(batch, folder / "样例.xlsx")
                with ZipFile(report) as workbook:
                    if workbook.testzip() is not None or "xl/workbook.xml" not in workbook.namelist():
                        return 2
                # Exercise the default conflict report inside the frozen exe, using only synthetic fields.
                original = batch.results[0]
                if original.invoice is None or not original.invoice.items:
                    return 2
                # Equal invoice totals do not confirm copies with different line allocations.
                item = original.invoice.items[0]
                def split(amount, tax, rest, rest_tax):
                    lines = [replace(item, amount=amount, tax_amount=tax),
                             replace(item, amount=rest, tax_amount=rest_tax)]
                    return replace(original, invoice=replace(original.invoice, items=lines))

                write_invoices_xlsx([split("60", "3.6", "40", "2.4"), split("70", "4.2", "30", "1.8")],
                                    report, exclude_duplicates=True)
                with ZipFile(report) as workbook:
                    if "1 组同号文件需核对" not in workbook.read("xl/sharedStrings.xml").decode("utf-8"):
                        return 2
                partial = InvoiceFile("incomplete.ofd", invoice=replace(original.invoice, total_amount=None))
                write_invoices_xlsx([original, partial], report)
                with ZipFile(report) as workbook:
                    strings = workbook.read("xl/sharedStrings.xml").decode("utf-8")
                    return 0 if "1 组同号记录" in strings and "不提供排重参考合计" in strings else 2
        finally:
            root.destroy()

    from tkinter import messagebox

    from ofdkit.desktop import main as open_desktop

    # A windowed executable has no console. Show unexpected startup errors in a
    # dialog so the user has something to report.
    try:
        return open_desktop(sys.argv[1] if len(sys.argv) > 1 else None)
    except Exception as exc:
        messagebox.showerror("ofdkit", f"无法启动桌面窗口。请先完整解压 ZIP，再打开 ofdkit.exe。\n\n{exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
