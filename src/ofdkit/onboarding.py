"""Offline demo and environment checks for ofdkit users."""

from __future__ import annotations

import argparse
import json
import platform
import struct
import sys
from importlib import resources, util
from pathlib import Path
from typing import Any

from . import __version__
from .document import OFDDocument
from .errors import OFDError, OFDLimitError
from .export_output import OutputPathError, atomic_output, output_path

DOCUMENT_CHECK_LIMIT = 200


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


def check_document(path: Path) -> dict[str, Any]:
    """Summarize reading outcomes without copying file names, metadata or content."""
    try:
        with OFDDocument(path) as document:
            pages = {"with_text": 0, "without_text": 0, "unreadable": 0}
            unreadable_pages = []
            for page in document.pages[:DOCUMENT_CHECK_LIMIT]:
                try:
                    has_text = bool(page.text().strip()) if page.location is not None else None
                except OFDError:
                    has_text = None
                if has_text is None:
                    pages["unreadable"] += 1
                    unreadable_pages.append(page.index + 1)
                else:
                    pages["with_text" if has_text else "without_text"] += 1
            checked = sum(pages.values())
            return {
                "status": "partial" if unreadable_pages or checked < len(document.pages) else "readable",
                "total_pages": len(document.pages),
                "checked_pages": checked,
                "page_counts": pages,
                "unreadable_pages": unreadable_pages,
                "remaining_pages": len(document.pages) - checked,
                "warning_count": len(document.warnings),
            }
    except FileNotFoundError:
        return {"status": "unreadable", "reason": "not_found"}
    except PermissionError:
        return {"status": "unreadable", "reason": "permission"}
    except OFDLimitError:
        return {"status": "unreadable", "reason": "size_limit"}
    except OFDError:
        return {"status": "unreadable", "reason": "invalid_ofd"}
    except OSError:
        return {"status": "unreadable", "reason": "io_error"}


def _print_document(data: dict[str, Any]) -> None:
    if data["status"] == "unreadable":
        labels = {
            "not_found": "找不到文件",
            "permission": "没有权限读取",
            "size_limit": "文件超过读取上限",
            "invalid_ofd": "未能读成 OFD 文档",
            "io_error": "读取文件时出错",
        }
        print(f"文件检查：{labels[data['reason']]}。")
        return
    pages = data["page_counts"]
    print(f"文件检查：共 {data['total_pages']} 页，已检查 {data['checked_pages']} 页。")
    print(f"有文字 {pages['with_text']} 页，可读但无文字 {pages['without_text']} 页，未读出 {pages['unreadable']} 页。")
    if data["unreadable_pages"]:
        print("未读出页码：" + "、".join(map(str, data["unreadable_pages"])))
    if data["remaining_pages"]:
        print(f"还有 {data['remaining_pages']} 页未检查，本次只检查前 {DOCUMENT_CHECK_LIMIT} 页。")
    if pages["without_text"]:
        print("没有文字的页可能是空白页、图片或扫描件。")


def diagnostic_report(*, source: Path | None = None, check_window: bool = False) -> dict[str, Any]:
    data = check_environment(check_window=check_window)
    if source is not None:
        data["document"] = check_document(source)
    return data


def diagnostic_destination(destination: str | Path, source: Path | None) -> Path:
    target = output_path(destination, [source] if source is not None else [])
    if target.suffix.lower() != ".json":
        raise OutputPathError("诊断文件请使用 .json 后缀。")
    return target


def write_diagnostic_report(data: dict[str, Any], target: Path) -> Path:
    with atomic_output(target) as stream:
        stream.write((json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return target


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
    source = Path(args.file) if args.file else None
    target = diagnostic_destination(args.output, source) if args.output else None
    data = diagnostic_report(source=source, check_window=args.check_window)
    document = data.get("document")
    if target is not None:
        write_diagnostic_report(data, target)
        print(f"已保存诊断结果到 {target}。", file=sys.stderr)
    elif args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(f"ofdkit {data['ofdkit_version']} · Python {data['python_version']} · {data['system']} {data['python_bits']} 位")
        print("样例读取：" + ("通过" if data["sample_ok"] else "失败，可以尝试重新安装 ofdkit"))
        print("桌面支持：" + ("已找到 Tk" if data["tk_installed"] else "缺少 Tk，仍可使用命令行"))
        if args.check_window:
            print("窗口检查：" + ("通过" if data["tk_window"] else "未能打开，请在支持 Tk 的桌面环境运行"))
        for name, installed in data["optional"].items():
            print(f"{name}：{'已安装' if installed else '未安装（可选）'}")
        if document is not None:
            _print_document(document)
    if not data["sample_ok"] or data["tk_window"] is False or (document and document["status"] == "unreadable"):
        return 2
    return int(bool(document and document["status"] == "partial"))
