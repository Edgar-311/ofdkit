"""Entry point of the portable Windows GUI."""

import sys


def main() -> int:
    if sys.argv[1:] == ["--self-test"]:
        import tkinter
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from zipfile import ZipFile

        from ofdkit.desktop import _Window
        from ofdkit.desktop_data import sample_preview, save_batch, scan_invoice_sample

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
                report = save_batch(batch, Path(directory) / "样例.xlsx")
                with ZipFile(report) as workbook:
                    return 0 if workbook.testzip() is None and "xl/workbook.xml" in workbook.namelist() else 2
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
