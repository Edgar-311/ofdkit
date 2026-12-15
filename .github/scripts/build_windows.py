"""Build, test and archive the x64 Windows desktop application from an installed package."""

from __future__ import annotations

import argparse
import hashlib
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile
from importlib.metadata import distribution, version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = Path(__file__).with_name("windows_launcher.py")
INSTRUCTIONS = """\
ofdkit · Windows 便携版

1. 将 ZIP 完整解压，保留 ofdkit.exe 旁边的 _internal 文件夹。
2. 双击 ofdkit.exe，点“试用发票样例”，程序会在“批量复核”里列出 3 条虚构记录。
3. 点“导出全部…”，选择保存位置。“样例发票汇总.xlsx”的默认价税合计为 265.00 元，含 1 份重复副本。

想对比两种合计？勾选“合计时排除一致的重复发票”，点“检查文件”，再点“导出全部…”。
第二份默认叫“样例发票汇总-排重对照.xlsx”。3 行都保留，第三行副本不计入合计，结果为 159.00 元。
想换成自己的文件？选择文件夹或 ZIP 后，会恢复练习前的购买方和排重设置。确认后再点“检查文件”。
只看一份文档的文字，请在“查看 OFD”里点“打开 OFD…”。

此版本适用于 64 位 x86 Windows，文件在本机处理。打开不需要安装 Python。
项目主页：https://github.com/Edgar-311/ofdkit
说明：https://github.com/Edgar-311/ofdkit/blob/main/docs/desktop.zh-CN.md
"""


def _add_notices(app: Path) -> None:
    licenses = app / "licenses"
    licenses.mkdir()
    shutil.copyfile(ROOT / "LICENSE", licenses / "ofdkit-LICENSE.txt")
    python_root = Path(sys.base_prefix)
    shutil.copyfile(python_root / "LICENSE.txt", licenses / "Python-LICENSE.txt")
    tk_license = next(iter(sorted((python_root / "tcl").glob("tk*/license.terms"))), None)
    if tk_license is None:
        raise RuntimeError("Tk license.terms was not found in this Python installation")
    shutil.copyfile(tk_license, licenses / "Tcl-Tk-license.terms")
    pi = distribution("pyinstaller")
    for file in pi.files or ():
        if file.name.lower() in {"copying.txt", "license.txt"}:
            shutil.copyfile(pi.locate_file(file), licenses / "PyInstaller-LICENSE.txt")
            break
    else:
        raise RuntimeError("The installed PyInstaller license file was not found")


def build(output: Path) -> Path:
    if sys.platform != "win32" or platform.machine().upper() not in {"AMD64", "X86_64"} or sys.maxsize <= 2**32:
        raise RuntimeError("Build with 64-bit x86 Python on Windows")
    release_version = version("ofdkit")
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    name = f"ofdkit-{release_version}-windows-x64"
    target = output / f"{name}.zip"
    with tempfile.TemporaryDirectory(prefix="ofdkit bundle ", dir=output) as stage:
        temp = Path(stage)
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--onedir", "--windowed", "--noupx", "--noconfirm",
            "--copy-metadata", "ofdkit", "--collect-data", "ofdkit", "--name", "ofdkit",
            "--distpath", str(temp / "dist"), "--workpath", str(temp / "work"),
            "--specpath", str(temp), str(LAUNCHER),
        ], check=True, cwd=temp)
        app = temp / "dist" / "ofdkit"
        subprocess.run([str(app / "ofdkit.exe"), "--self-test"], check=True, cwd=temp, timeout=30)
        _add_notices(app)
        (app / "README-Windows.txt").write_text(INSTRUCTIONS, encoding="utf-8-sig")
        staged_zip = temp / target.name
        with zipfile.ZipFile(staged_zip, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(app.rglob("*")):
                if path.is_file():
                    archive.write(path, f"{name}/{path.relative_to(app).as_posix()}")
        staged_zip.replace(target)
    with target.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    (output / f"{name}.sha256").write_text(f"{checksum}  {target.name}\n", encoding="ascii")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    print(build(parser.parse_args().output))
