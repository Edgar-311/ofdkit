"""Export a batch of OFD text as a single ZIP without unpacking source archives."""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from typing import Any

from ._sources import iter_document_inputs, open_document_source
from .batch import find_ofd_files
from .errors import OFDError
from .export_output import atomic_output, output_path
from .markdown import document_markdown


class BundleError(ValueError):
    """The batch cannot be exported with the requested settings."""


def export_text_bundle(
    paths: Iterable[str | Path], destination: str | Path, *, recursive: bool = False,
    markdown: bool = False, max_documents: int = 1000, strict: bool = False,
) -> dict[str, Any]:
    """Save UTF-8 text and a versioned manifest, leaving sources intact.

    Numbered member names avoid collisions and do not use source names as output paths.
    The manifest records source basenames, ZIP member labels and read errors.
    """
    if not 1 <= max_documents <= 10_000:
        raise BundleError("Document limit must be from 1 to 10000.")
    target = Path(destination)
    if target.suffix.lower() != ".zip":
        raise BundleError("请选择以 .zip 结尾的输出文件名。")
    sources, missing = find_ofd_files(paths, recursive)
    if not sources:
        detail = f" 找不到 {missing[0]}。" if missing else ""
        raise BundleError(f"没有找到可导出的 OFD 文件。{detail}")
    # One path may be passed directly and found again under a listed directory.
    unique: dict[Path, Path] = {}
    for source in sources:
        unique.setdefault(source.resolve(), source)
    sources = list(unique.values())
    target = output_path(target, sources)
    extension = "md" if markdown else "txt"
    entries: list[dict[str, Any]] = []
    truncated = False
    written = 0
    with atomic_output(target) as stream, zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for source in sources:
            with closing(iter_document_inputs(source, limit=max_documents - len(entries) + 1)) as inputs:
                for item in inputs:
                    if len(entries) == max_documents:
                        truncated = True
                        break
                    entry: dict[str, Any] = {"file": source.name, "member": item.member, "output": None}
                    entries.append(entry)
                    if item.source is None:
                        entry["error"] = item.error
                        continue
                    try:
                        with open_document_source(item.source) as document:
                            text = document_markdown(document) if markdown else document.text()
                            entry["page_count"] = len(document.pages)
                            entry["warnings"] = list(dict.fromkeys(document.warnings))
                    except (OFDError, OSError) as exc:
                        entry["error"] = str(exc)
                        continue
                    name = f"documents/{len(entries):05d}.{extension}"
                    archive.writestr(name, (text.rstrip("\n") + "\n").encode("utf-8"))
                    entry["output"] = name
                    written += 1
            if truncated:
                break
        errors = len(entries) - written + len(missing)
        warnings = sum(bool(entry.get("warnings")) for entry in entries)
        if strict and (errors or truncated or warnings):
            raise BundleError("有文件、页面读取失败或超过数量上限，未保存结果。去掉 --strict 可保留已读取的文件。")
        if not written:
            raise BundleError("没有成功读出 OFD 文件，未保存结果。")
        manifest = {
            "schema_version": 1,
            "format": "markdown" if markdown else "text",
            "written": written,
            "errors": errors,
            "files_with_warnings": warnings,
            "truncated": truncated,
            "missing": [Path(name).name for name in missing],
            "entries": entries,
        }
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return manifest


def _run(args: argparse.Namespace) -> int:
    try:
        report = export_text_bundle(
            args.paths, args.output, recursive=args.recursive, markdown=args.markdown,
            max_documents=args.max_documents, strict=args.strict,
        )
    except BundleError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    print(f"已保存 {report['written']} 份文档到 {args.output}。索引见 ZIP 中的 manifest.json。", file=sys.stderr)
    if report["errors"] or report["files_with_warnings"]:
        print(f"{report['errors']} 个文件未导出，{report['files_with_warnings']} 个文件有页面提示。", file=sys.stderr)
    if report["truncated"]:
        print("已达到文档数量上限，部分文件没有处理。可调整 --max-documents。", file=sys.stderr)
    return int(bool(report["errors"] or report["truncated"] or report["files_with_warnings"]))


def register_commands(subparsers: Any) -> dict[str, Any]:
    parser = subparsers.add_parser("export-text", help="将多份 OFD 的文字或 Markdown 汇总到一个 ZIP")
    parser.add_argument("paths", nargs="+", metavar="路径", help="OFD 文件、文件夹或 .zip 压缩包")
    parser.add_argument("-o", "--output", required=True, metavar="ZIP", help="输出 ZIP 文件")
    parser.add_argument("-r", "--recursive", action="store_true", help="包含子文件夹")
    parser.add_argument("--markdown", action="store_true", help="每个文档保存为 Markdown")
    parser.add_argument("--max-documents", type=int, default=1000, metavar="数量", help="最多处理的文档数，默认 1000")
    parser.add_argument("--strict", action="store_true", help="有读取错误、页面提示或达到文档上限时中止，不替换旧报表")
    return {"export-text": _run}
