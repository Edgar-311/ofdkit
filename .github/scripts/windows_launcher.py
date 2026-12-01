"""Entry point of the portable Windows GUI."""

import sys


def main() -> int:
    if sys.argv[1:] == ["--self-test"]:
        import tkinter

        from ofdkit.desktop import _Window
        from ofdkit.desktop_data import sample_preview

        root = tkinter.Tk()
        try:
            root.withdraw()
            window = _Window(root)
            sample = sample_preview()
            window._preview_ready(sample)
            root.update_idletasks()
            return 0 if len(sample.pages) == 3 and all(sample.pages) else 2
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
