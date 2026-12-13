# 第一次使用 ofdkit

本指南以 Windows 为例，目标是先读懂一份文件，再把一个文件夹汇总成 Excel。文件在本机处理，核心功能不需要账号或 AI 服务。

## 便携版，解压后双击运行

使用 64 位 x86 Windows 时，可以在 [GitHub 的发布页](https://github.com/Edgar-311/ofdkit/releases/latest) 下载 `ofdkit-*-windows-x64.zip`。将 ZIP 完整解压，再双击文件夹里的 `ofdkit.exe`。保留同一目录下的 `_internal` 文件夹。点击“文字样例”可以先看一份三页的普通文档。

想先导出 Excel？点“试用发票样例”（旧版请先打开“批量复核”），看到 3 条虚构记录后点“导出全部…”，选择保存位置。[查看练习结果](desktop.zh-CN.md)或[反馈问题（公开，仅文字）](https://github.com/Edgar-311/ofdkit/issues/new?template=bug_report.yml)。便携版不需要安装 Python。

便携版适合用鼠标查看文字和导出报表。命令行、Python 库和 AI 接入按下面的方式安装。便携 ZIP 提供 `.sha256` 校验文件，Windows 可用 `Get-FileHash .\下载的文件.zip -Algorithm SHA256` 对照结果。

## 安装并确认能运行

从 [Python 官网](https://www.python.org/downloads/) 安装 Python 3.10 或更新版本。Windows 官方安装和命令说明见 [Python 文档](https://docs.python.org/3/using/windows.html)。安装后重新打开“终端”或 PowerShell。

先输入：

```powershell
py --version
```

能看到版本号后，逐行运行：

```powershell
py -m pip install --upgrade ofdkit
py -m ofdkit --version
```

看到 `ofdkit` 和版本号，就说明安装成功。这里始终通过同一个 Python 安装和运行，可以避开“装好了，却找不到 ofdkit 命令”的常见问题。

如果你的电脑能运行 `python`，但不能运行 `py`，把本指南每条命令开头的 `py` 换成 `python`。macOS / Linux 通常使用 `python3`；若系统要求使用虚拟环境，请按 [Python 虚拟环境说明](https://docs.python.org/3/library/venv.html) 创建后再安装。

## 用桌面窗口查看和导出

安装后在终端运行 `py -m ofdkit gui`。窗口打开后可以用鼠标操作。

1. 在“查看 OFD”中选择一份文件，逐页查看、搜索、跳页、复制或保存选定页。
2. 在“批量复核”中选择文件夹或 ZIP，按需勾选子文件夹，点击“检查文件”查看结果。可按问题或文字筛选，再把全部或当前结果导出。
3. 如果同一张发票有多份，可以选择合计时排除一致的重复记录。Excel 仍保留每一行，信息不一致或金额不全的同号记录需要人工核对。

如果桌面窗口启动失败，运行 `py -m ofdkit doctor --check-window`，可以一起查看窗口支持、可选功能和内置文件能否正常读取。也可以继续使用下面的命令行方法。更多操作见[桌面指南](desktop.zh-CN.md)。

在“跨文件搜索”中可以选择一份 OFD、文件夹或 ZIP，输入关键词，查看命中的页码、行号和文字片段。

## 先读一个普通样例

运行 `py -m ofdkit demo` 可直接读取随安装包提供的三页样例，加 `--gui` 可在窗口打开。这个步骤可以离线完成。

没有合适的测试文件时，可以下载公开的 [hello.ofd 普通文档样例](https://github.com/Edgar-311/ofd-samples/raw/refs/heads/main/samples/hello.ofd)。它是合成测试文档，不是真实发票。

输入 `py -m ofdkit `，再将文件拖进终端窗口，按回车。或者手动写完整路径，例如：

```powershell
py -m ofdkit "C:\报销\hello.ofd"
```

请把示例路径换成你实际保存文件的位置。程序会显示样例文字；如果读取的是带发票数据的 OFD，则显示号码、购销方和金额。

长文档可以用 `py -m ofdkit text "C:\报销\文件.ofd" --pages 1,3-5 -o "摘录.txt"` 提取第 1 页和第 3 至 5 页。加 `--markdown` 可保留原页码标题，建议将输出文件名改为 `摘录.md`。

## 把文件夹或 ZIP 汇总到 Excel

将需要处理的文件放进一个文件夹。下面的路径也要替换成你自己的：

```powershell
py -m ofdkit "C:\报销\发票"
py -m ofdkit batch "C:\报销\发票" -o "发票汇总.xlsx"
```

第一条先查看结果，第二条导出。税务平台下载的 ZIP 可以直接作为输入：

```powershell
py -m ofdkit batch "C:\报销\下载.zip" -o "发票汇总.xlsx"
```

`发票汇总.xlsx` 会保存在终端当前所在文件夹。终端通常会在提示符里显示这个位置；也可以给 `-o` 写一个完整输出路径。输出文件夹需要已经存在。

输出文件应使用一个不同于原文件的名字，保留原 OFD 和 ZIP。保存成功后会替换同名旧报表；需要保留旧结果时，请换一个输出名字。

Excel 有“发票”和“明细”两张表。先看“提醒”一栏：重复、无法读取、抬头不符、金额缺失或不是数字都会有说明。合计只包含能识别为数字的金额，存在未计入的金额时会提示；请核对后再使用结果。

默认只查当前文件夹。要包含子文件夹，加上 `-r`：

```powershell
py -m ofdkit batch "C:\报销\发票" -r -o "发票汇总.xlsx"
```

如果要让内容一致的重复发票在合计里只算一次，加 `--exclude-duplicates`。全部记录仍会导出。同号但关键信息不一致或金额不全的记录仍计入合计，请查看提醒并核对。这时 Excel 显示整表合计，筛选时合计数不变。

要专门看哪些文件需要人工核对，用 `py -m ofdkit review "C:\报销\发票" --only-issues -o "复核.xlsx"`。请参考[发票复核指南](invoice-review.zh-CN.md)。

## 常见问题

| 看到的情况 | 下一步 |
| --- | --- |
| `py` 或 `python` 找不到 | 确认 Python 已安装，重新打开终端；参考上面的官方 Windows 安装说明 |
| 找不到 `ofdkit` 命令 | 使用本指南的 `py -m ofdkit`；安装时也使用同一个 `py -m pip` |
| `No module named ofdkit` | 在同一终端运行 `py -m pip install --upgrade ofdkit` 后再试 |
| 找不到文件 | 核对完整路径，给含空格的路径加英文双引号；可直接拖入文件填写路径 |
| 没有权限保存 Excel | 关闭正在打开同名文件的 Excel，并选择可写的输出位置 |
| 没找到发票 | 确认文件是 OFD；文件只放在子文件夹时加 `-r`。PDF、图片和独立 XML 暂不支持 |
| 文件能打开，但没有文字 | 文字可能是图片或图形；ofdkit 当前没有图片文字识别功能 |

仍有问题时，可[用文字反馈](https://github.com/Edgar-311/ofdkit/issues/new?template=bug_report.yml)。写版本、操作步骤或命令，以及实际结果。便携版可填下载的官方 ZIP 包名或“不清楚”。反馈公开，请略去真实姓名、公司名、文件路径、票号、证件号、税号和金额，不传文件或截图。

如果能打开桌面窗口，先选择要检查的 OFD，再点右上角「保存诊断…」。命令行也可运行 `py -m ofdkit doctor --file "C:\报销\文件.ofd" -o "诊断.json"`。诊断区分「有文字」「可读但无文字」和「没读出」的页，最多检查前 200 页。JSON 仅记录页数、出错页码和安装信息，省略输入路径、文件名、正文和原始错误详情。诊断仅供本地排查，反馈时不用上传。

## 后续再尝试改名和 AI 接入

先完成上述查看和 Excel 导出，再按 [README](../README.md) 使用抬头检查、改名预览和 AI 接口。首次改名可以先在副本文件夹操作；不加 `--apply` 只会预览。
