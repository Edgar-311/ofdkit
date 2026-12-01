"""Offline demo and environment checks for ofdkit users."""

from __future__ import annotations

import argparse
import json
import platform
import struct
from importlib import resources, util
from typing import Any

from . import __version__
from .document import OFDDocument
from .errors import OFDError


def sample_resource() -> Any:
    """The bundled, three-page CC0 sample, usable from any installation."""
    return resources.files("ofdkit").joinpath("samples").joinpath("multi-page-sizes.ofd")


def demo_data() -> dict[str, Any]:
    """Read a known ordinary document without needing a network or user files."""
    with OFDDocument(sample_resource().read_bytes()) as document:
        pages = [
            {"page": page.index + 1, "width_mm": page.width, "height_mm": page.height, "text": page.text()}
            for page in document.pages
        ]
    return {"name": "multi-page-sizes.ofd", "pages": pages}


def check_environment(*, check_window: bool = False) -> dict[str, Any]:
    """Report local capabilities without paths, machine names, or account data."""
    tk_installed = False
    window: bool | None = None
    try:
        import tkinter
    except (ImportError, OSError):
        if check_window:
            window = False
    else:
        tk_installed = True
        if check_window:
            try:
                root = tkinter.Tk()
            except tkinter.TclError:
                window = False
            else:
                try:
                    root.withdraw()
                    root.update_idletasks()
                    window = True
                finally:
                    root.destroy()
    try:
        sample = demo_data()
    except (OSError, OFDError):
        sample_ok = False
    else:
        sample_ok = len(sample["pages"]) == 3 and all(page["text"].strip() for page in sample["pages"])
    return {
        "ofdkit_version": __version__,
        "python_version": platform.python_version(),
        "system": platform.system(),
        "python_bits": struct.calcsize("P") * 8,
        "tk_installed": tk_installed,
        "tk_window": window,
        "sample_ok": sample_ok,
        "optional": {name: util.find_spec(name) is not None for name in ("mcp", "markitdown")},
    }


def run_demo(args: argparse.Namespace) -> int:
    if args.gui:
        from .desktop import main

        with resources.as_file(sample_resource()) as path:
            return main(path)
    data = demo_data()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print("内置样例 · 三页普通 OFD 文档\n")
        for page in data["pages"]:
            print(f"第 {page['page']} 页（{page['width_mm']:g} × {page['height_mm']:g} mm）")
            print(page["text"] + "\n")
        print("用 ofdkit demo --gui 可在桌面窗口打开这个样例。")
    return 0


def run_doctor(args: argparse.Namespace) -> int:
    data = check_environment(check_window=args.check_window)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(f"ofdkit {data['ofdkit_version']} · Python {data['python_version']} · {data['system']} {data['python_bits']} 位")
        print("样例读取：" + ("通过" if data["sample_ok"] else "失败，可以尝试重新安装 ofdkit"))
        print("桌面支持：" + ("已找到 Tk" if data["tk_installed"] else "缺少 Tk，仍可使用命令行"))
        if args.check_window:
            print("窗口检查：" + ("通过" if data["tk_window"] else "未能打开，请在支持 Tk 的桌面环境运行"))
        for name, installed in data["optional"].items():
            print(f"{name}：{'已安装' if installed else '未安装（可选）'}")
    return 0 if data["sample_ok"] and data["tk_window"] is not False else 2
