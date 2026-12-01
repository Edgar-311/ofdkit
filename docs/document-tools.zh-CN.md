# 搜索 OFD 与逐页导出

搜索和逐页提取都在本机完成。以下命令中的路径可替换为你自己的文件。Windows 也可以用 `py -m ofdkit` 代替 `ofdkit`。

## 在多个文件中找文字

```text
ofdkit search "会议纪要" "D:\资料" -r
ofdkit search "A+B" "D:\打包下载.zip" --case-sensitive
ofdkit search "项目名称" "D:\资料" -r --format json -o 搜索结果.json
```

结果显示文件、原页码、提取文字中的行号及上下文。文件夹默认只查当前层，加 `-r` 可查子文件夹。ZIP 中的 OFD 直接读取，无需解压到磁盘。默认不区分大小写，`+` 等符号按原字符匹配。如果原文是扫描图片，或关键词在提取后跨行，搜索可能找不到。

默认最多返回 100 处匹配，检查 1,000 个 OFD 文档或 ZIP 成员、2,000 页。使用 `--max-hits`、`--max-documents`、`--max-pages` 调整。触达上限时会提示结果可能不完整。无法读取的页或文件会单独列出，仍可查看其余结果。

对程序使用 `--format json` 或 `--format ndjson`。NDJSON 每行是一个 JSON 对象，`kind` 区分 `match`、`error`、`warning` 和最后一行的 `summary`。搜索位置的页、行、列从 1 开始；列号按字符计数。没有匹配时返回码是 1，没有找到可检查的文件时是 2。

## 导出页码、尺寸和文字

```text
ofdkit pages 文件.ofd --pages 1,3-5 -o 页面.json
ofdkit pages 文件.ofd --pages 2 --runs --format ndjson -o 页面坐标.jsonl
ofdkit pages 文件.ofd --pages 5-8 --format markdown -o 摘录.md
```

`--pages` 支持逗号分隔的页码和范围。结果按文件中的顺序，每页只导出一次。不传 `--pages` 时默认导出整份文档，单次最多 1,000 页，可以用 `--max-pages` 调整。JSON 里的 `box_mm` 按 `[左, 上, 宽, 高]` 列出页面边界，单位为毫米。破损或缺失的页保留原页号，并在 `error` 中说明原因。

`--runs` 可在 JSON 中额外查看文字片段、位置、大小及估计宽度。片段来自原文排版，`baseline_y_mm` 是基线位置。需要连续阅读时使用每页的 `text`，程序已按阅读顺序整理。结构结果和普通文字导出都含实际内容，分享前请检查是否含有不宜公开的信息。
