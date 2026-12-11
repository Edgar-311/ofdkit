"""Entry point of the portable Windows GUI."""

import sys


def main() -> int:
    if sys.argv[1:] == ["--self-test"]:
        import time
        import tkinter
        from dataclasses import replace
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from zipfile import ZipFile

        from ofdkit.batch import InvoiceFile
        from ofdkit.desktop import _Window
        from ofdkit.desktop_data import sample_preview, save_batch, scan_batch, scan_invoice_sample
        from ofdkit.onboarding import sample_resource
        from ofdkit.xlsx import write_invoices_xlsx

        root = tkinter.Tk()
        try:
            root.withdraw()
            window = _Window(root)
            sample = sample_preview()
            window._preview_ready(sample)
            root.update_idletasks()
            if len(sample.pages) != 3 or not all(sample.pages):
                return 2
            batch = scan_invoice_sample("", True)
            if len(batch.rows) != 3 or sum(row.result.duplicate for row in batch.rows) != 2:
                return 2
            with TemporaryDirectory() as directory:
                folder = Path(directory)
                (folder / "普通样例.ofd").write_bytes(sample_resource().read_bytes())
                window.tabs.select(window.batch_tab)
                window._batch_ready(scan_batch(folder, False, "", False))
                window.batch_table.selection_set("0")
                root.update()
                window.open_selected.invoke()
                end = time.monotonic() + 5
                while window.busy and time.monotonic() < end:
                    root.update()
                    time.sleep(0.01)
                if (window.tabs.select() != str(window.reader_tab) or not window.preview
                        or window.preview.batch_label != "普通样例.ofd" or window.preview.pages != sample.pages):
                    return 2
                report = save_batch(batch, folder / "样例.xlsx")
                with ZipFile(report) as workbook:
                    if workbook.testzip() is not None or "xl/workbook.xml" not in workbook.namelist():
                        return 2
                # Exercise the default conflict report inside the frozen exe, using only synthetic fields.
                original = batch.results[0]
                if original.invoice is None:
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
