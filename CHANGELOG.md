# Changelog

所有重要的变化都记录在这里。格式参考 [Keep a Changelog](https://keepachangelog.com/)，版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。
Notable changes are recorded here, following [Keep a Changelog](https://keepachangelog.com/) and [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.12.8] - 2026-12-16

### Fixed

- 内置发票练习开启排重后，建议文件名增加“排重对照”，方便把两份表保存在一起比较。
  切回本机文件时，如果购买方或排重设置与练习时不同，窗口底部会提示核对。
- The desktop suggests a distinct filename for the duplicate-exclusion exercise,
  so both sample workbooks can be compared in the same folder. When you switch
  back to local files, the status bar flags any change to the buyer or duplicate
  settings as it restores your original options.

- 桌面导出的 Excel 和 CSV 不再带上本机上级目录。保留子目录及 ZIP 内位置；
  同一压缩包内位置相同的记录另标原始序号。含路径的错误详情留在本机。
- Desktop Excel and CSV exports use relative source labels, not the computer's
  parent directories. Subfolders and ZIP member paths remain visible. Identical
  ZIP labels retain their entry numbers. Path-bearing diagnostics stay local.

## [0.12.7] - 2026-12-14

### Fixed

- 同一批有读取失败且本次会导出发票时，保存前明确提示失败条数不计入金额；
  按月份或关键词筛选隐藏失败项时也会提醒。只导出问题清单不拦截。
- Before exporting invoices from a batch with read failures, the desktop reports
  the batch-wide failure count, even if filters hide failures. Failure-only
  exports stay available without an extra prompt.

## [0.12.6] - 2026-12-13

### Fixed

- 取消整批或筛选导出后，状态栏会明确提示未导出，不再保留上一次保存成功的路径。
- Cancelling a batch export, including a filtered save via Ctrl+S or
  Command+S, now clears the previous success message. The previous file and
  the current filter stay unchanged.

## [0.12.5] - 2026-12-13

### Added

- 桌面首页可直接试用发票样例并导出 Excel。已有批次时，入口只返回原批次，不重置筛选。
  普通文档样例改名为“文字样例”，便携包内附首次导出步骤。

- Start the built-in invoice-to-Excel exercise directly from the desktop
  reader. With a batch already selected the shortcut returns to that batch
  without replacing its filters. The separate text sample is now labelled
  “文字样例”, and the Windows ZIP includes the first export steps.

## [0.12.4] - 2026-12-13

### Added

- Return to the previous batch filters after checking read failures, including
  after a rescan of the same source. A new source or a manual filter edit
  discards the saved filters.

## [0.12.3] - 2026-12-13

### Fixed

- In desktop batch review, the filtered total and exported Excel workbook warn
  when the filter leaves out read failures. Their contents and dates are
  unknown; do not assume they fall outside the reporting period or count as
  zero. No excluded paths, records, or amounts are included.

## [0.12.2] - 2026-12-12

### Fixed

- Keep the desktop warning about uninspected inner ZIPs next to the totals
  in exported Excel workbooks, even when only filtered records are exported.
  No archive paths, additional records, or amounts are included in the notice.
  CSV, CLI and public Python exports are unchanged.

## [0.12.1] - 2026-12-12

### Fixed

- Desktop batch review now flags inner ZIPs that were not inspected, whether
  the outer ZIP was selected directly or found in a folder. The notice stays
  visible when filtering, checking totals and saving. Inner ZIPs do not count
  as documents or read failures. Nothing is extracted; OFD attachments and
  the Excel and CSV formats are unchanged.

## [0.12.0] - 2026-12-12

### Added

- Preview totals for all matching pages in desktop batch review without
  saving a workbook. The preview uses the same rows and duplicate decisions
  as the filtered Excel export. The whole-batch summary remains available.

### Fixed

- Desktop totals now distinguish a column with no usable numbers from a
  genuine zero. They count records rather than outer files and preserve
  fractions smaller than a cent when present in the export.

## [0.11.0] - 2026-12-12

### Added

- Desktop batch review can now filter by invoice issue month, separately
  from the keyword and status filters. Only valid invoice dates determine
  a month. Missing or invalid invoice dates have a separate option.
  Rechecking the same source keeps the selection even if it now matches
  nothing. Export All and the Excel and CSV formats are unchanged.

## [0.10.0] - 2026-12-12

### Added

- Desktop batch review can preview an OFD inside a ZIP found during a
  folder scan. Return to the same filtered list, page and selection without
  reopening the ZIP as a separate batch. The read-only preview checks the
  original archive and the exact entry, including names that occur twice.
  It reads the selected entry in memory, never extracts it to disk, and
  asks for a rescan if the source changed. Export formats are unchanged.

## [0.9.10] - 2026-12-12

### Fixed

- Desktop folder scans now include a single OFD saved with a `.zip` suffix,
  just like selecting that file directly. A root `OFD.xml` takes precedence
  over attached `.ofd` files. If the root document cannot be read, the scan
  reports a failure with blank amounts instead of silently skipping it.
  Ordinary ZIP bundles and CLI/library folder discovery are unchanged.

## [0.9.9] - 2026-12-12

### Fixed

- Desktop Excel exports now say when the workbook contains only part
  of the scanned batch. The note sits next to the total and does not
  disclose the filter or omitted records. Exports that include every
  record, totals, formulas and CSV output are unchanged.

## [0.9.8] - 2026-12-12

### Fixed

- Switching to another folder or ZIP in desktop batch review clears the
  previous status and keyword filters. A new batch no longer opens or
  exports a subset based on an earlier search. Rechecking the same source
  keeps the current filters. Buyer, recursion and duplicate settings are
  unchanged.

## [0.9.7] - 2026-12-12

### Fixed

- Desktop, Excel and terminal totals no longer treat matching invoice totals
  as proof of a copy when the line allocations differ. Groups with differing
  or incomplete lines stay in the totals for review, even after filtering.
  Machine summaries and CSV output are unchanged.

## [0.9.6] - 2026-12-12

### Added

- Desktop batch review can copy the selected record's original OFD or outer
  ZIP path, including failed downloads. The button copies the scan-time path
  only on request, without opening files or changing export labels.

## [0.9.5] - 2026-12-12

### Fixed

- Desktop folder scans now flag a ZIP whose directory cannot be read or exceeds
  the entry limit. Each such archive appears once in the failure list and
  exports, with no invoice or amount inferred. Readable ZIPs with no OFD files
  are still ignored. CLI and library discovery are unchanged.

## [0.9.4] - 2026-12-12

### Fixed

- In desktop batch review, Ctrl+S (Command+S on macOS) now exports all matching
  records when a status or keyword filter is active, rather than the entire batch.
  An empty match does not open a save dialog. The explicit export-all button
  and the reader's save shortcut are unchanged.

## [0.9.3] - 2026-12-12

### Fixed

- Filtered desktop Excel exports retain the full batch's warning for a conflicting
  or incomplete same-number group. Hiding the differing record no longer turns
  the remaining rows into confirmed copies or removes their amounts. Only exported
  rows contribute to the totals; unrelated confirmed copies are handled as before.

## [0.9.2] - 2026-12-12

### Fixed

- The three invoice totals in Excel now stay blank when their column has no numeric
  amounts to include. A real zero or offsetting positive and negative amounts still
  show 0.00. Standard subtotals continue to follow worksheet filters and edits;
  totals with confirmed duplicate copies excluded remain fixed for the export.

## [0.9.1] - 2026-12-11

### Changed

- Long desktop batch checks now show how many records have been processed, including
  ordinary documents and read failures. While the results are being summarized, the
  status says so. Short scans go straight to the final count; no extra scan or estimated
  percentage is used.

## [0.9.0] - 2026-12-11

### Added

- In desktop batch review, selecting a local ZIP now lets you open the selected OFD
  entry in the read-only text viewer without extracting it. The entry number identifies
  even identically named members. Changed sources must be checked again. ZIPs found
  through a folder scan and bundled practice files still show their location only.

## [0.8.0] - 2026-12-11

### Added

- Desktop batch review can open the selected standalone OFD from the scanned folder
  in a read-only text preview. Sorting, filters and selection are kept when returning.
  ZIP members and practice files remain location-only; no files are extracted.

## [0.7.1] - 2026-12-11

### Fixed

- Default Excel, desktop and terminal batch reports no longer show a first-file
  duplicate reference total when same-number records disagree or have incomplete
  amounts. They flag groups for manual review; the original total and rows stay intact.
  The existing programmatic summary and opt-in exclusion rules are unchanged.

## [0.7.0] - 2026-12-10

### Added

- In the desktop reader, **导出发票数据…** exports invoice fields from only the
  currently opened local OFD to Excel or CSV. It does not scan neighboring files
  or use an old batch's filters or records. If no invoice data is found, or the
  file cannot be read, the reader explains why no table was exported.

## [0.6.1] - 2026-12-10

### Fixed

- Desktop batch review now shows read failures for the whole scan, even when a
  failed record is outside the visible page or filter. **只看读取失败** clears the
  keyword and selects the existing failure filter. Readable ordinary documents,
  missing fields and duplicate numbers are not counted as read failures.

## [0.6.0] - 2026-12-10

### Added

- In the desktop **批量复核** tab, choose **试用发票样例** to check three fictional
  practice files offline and export them to Excel. The workbook totals 265.00 by
  default, or 159.00 when the identical duplicate is excluded from the total;
  both exports retain all three records. No personal invoice files are needed.

## [0.5.1] - 2026-12-10

### Fixed

- Searching an explicitly supplied ZIP with no OFD members still reports the empty
  archive, but no longer counts it as a checked document. With `--max-documents 1`,
  a following OFD can now be searched rather than silently skipped. The MCP search
  tool reports zero documents checked for an empty archive as well.

## [0.5.0] - 2026-12-02

### Fixed

- `text`, `describe` and `batch` could overwrite their own input when `-o` pointed at
  the document or ZIP being read. They now reject that output before writing,
  including different names that are hard links to the same file. Exports also refuse
  `.ofd` destinations, so a text or spreadsheet export cannot replace another OFD.
- File exports are staged beside the destination and replace the previous report only
  when the new file is complete. A write failure leaves the existing report intact.

### Added

- Desktop search across OFD files, folders and ZIP archives, with match snippets,
  page references and an original-page jump for standalone OFD files.
- `ofdkit review-diff` compares saved JSON review reports and flags newly observed,
  persistent, resolved and unconfirmed findings. Incomplete comparisons do not mark
  issues as resolved.
- `ofdkit doctor --file` and the desktop diagnostic button check page readability and
  text availability. The JSON report omits source paths, document contents, metadata
  and raw error details.
- Windows x64 portable desktop ZIP with a bundled Python and Tk, a launch self-test,
  and a SHA-256 checksum. CI builds the ZIP and releases attach it automatically.
- The offline `demo` reads a bundled three-page sample. `doctor` reports the package,
  local GUI support, optional integrations and a sample read check.
- `ofdkit gui` opens a Chinese desktop window for reading OFD text page by page and
  exporting invoice folders or ZIP archives. The text panel supports search, page jumps,
  and selected TXT/Markdown exports. The batch panel supports sorting, filtering,
  per-row review and export of all or visible rows to Excel or CSV.
- `ofdkit search` finds text across OFD files, folders and ZIP members, with original
  page/line references, snippets, work limits and error reporting.
- `ofdkit pages` exports original page numbers, page boxes, text and optional positioned
  text runs in JSON or NDJSON, with text and Markdown formats for reading.
- `ofdkit export-text` packages a batch of TXT or Markdown files into a ZIP with a
  manifest, source labels, warnings and read errors. Strict mode keeps the previous
  output when the batch cannot be completed.
- `ofdkit review` checks extracted invoice fields for internal inconsistencies, filters
  by date, parties or findings, and exports structured JSON, CSV or a four-sheet Excel
  workbook with a separate issue queue.
- MCP tools for structured pages, text search and review. They use the same root folder
  guard and return explicit limits or truncation indicators. Batch totals accept the
  optional duplicate exclusion setting.
- `ofdkit text --pages 1,3-5` extracts selected pages in document order. Markdown keeps
  the original page numbers and exports the selected text without whole-document metadata.
- `ofdkit batch --exclude-duplicates` and the desktop batch option count matching invoice
  copies once in the monetary totals and keep all rows. Groups with conflicting data or
  incomplete amounts are kept in the totals and identified for review.
- A Windows beginner guide with a synthetic sample, Python module commands that work
  without an `ofdkit` PATH entry, output-location help and common error explanations.
- CI retains readable logs and structured test results for 14 days, and shows pass,
  failure, error and skip counts in each job's summary. Required Windows directory
  junction checks must actually pass; missing or skipped checks fail the job.

## [0.4.0] - 2026-10-28

### Fixed

- `ofdkit rename --apply` renamed files first and wrote the log for `--undo` last, so
  a log that could not be written left renamed files and no way back. Now the log is
  created before anything is renamed (if it cannot be, nothing is renamed), each
  rename is written to it and flushed to disk before it happens, and renaming stops if
  a line cannot be written. An OFD file and its PDF or XML copies are renamed together:
  if one fails, the others go back to their old names. `--undo` can be run more than
  once and skips files that already have their old names.
- Amounts that are not numbers were summed as 0 without a word: an invoice whose
  价税合计 read "无法识别" gave `total_amount_sum` "0" with no warning. Now such a value
  is kept as found and noted in the invoice's `warnings`; sums add only plain decimal
  numbers (a real `0.00` still counts); the summary's new `not_summed` counts, for each
  amount, the invoices where it is missing or not a number; and the command line, the
  Excel workbook (an orange row, a note under the totals, the value kept as text) and
  the MCP tool all use this same rule. `NaN`, `Infinity` and `1e5` are not amounts.
- MCP `--root`: `list_ofd_invoices` read OFD files behind links inside the allowed
  folder, such as a symbolic link to a file elsewhere or, on Windows, a directory
  junction followed by a recursive listing. Every file is now checked by its real
  location right before it is opened (for single files, folder listings and ZIP
  archives alike), links to folders outside are not entered, and listings report how
  many entries they skipped in `skipped_outside_root`.
- `ofdkit describe` no longer copies entry names, locations (`FileLoc`, `DocRoot`,
  `BaseLoc` ...) and ASCII attribute values as they are. A name such as
  `Doc_0/Attachs/TEST_COMPANY_12345678901234567890.pdf` used to appear unchanged; now
  only the OFD layout's own names (`Doc_0`, `Pages`, `Content.xml` ...) are kept, other
  path parts are masked the same way wherever they appear so references can still be
  followed, attribute values other than numbers and format keywords are masked, and any
  run of seven or more digits is masked. The help text no longer says that everything is
  masked: masking is a best effort, and the output should be checked before sharing.

## [0.3.1] - 2026-10-28

### Added

- Listed in the official MCP Registry as `io.github.Edgar-311/ofdkit`, so MCP clients
  and directories that read the registry can find and install the server. `server.json`
  describes it, and the release workflow publishes every new version there.

## [0.3.0] - 2026-10-28

### Added

- `ofdkit rename`: renames invoice files after their contents, by default as
  `{开票日期}_{销售方}_{价税合计}_{发票号码}.ofd`. It only previews until `--apply` is
  given, renames PDF and XML copies with the same name along with the OFD file, never
  overwrites a file (a clashing name gets ` (2)`), leaves files that already have their
  new name alone, and writes a log that `ofdkit rename --undo LOG` uses to restore the
  old names. `--pattern` sets the format from 13 fields, in Chinese or English.
- `--buyer NAME_OR_TAX_ID` for `show` and `batch`: flags invoices made out to another
  buyer (发票抬头), in the summary, the CSV `warnings` and in orange in Excel. The MCP
  tool `list_ofd_invoices` and `ofdkit.read_invoices()` take `buyer` too.
- `py.typed`, so type checkers use ofdkit's annotations.

## [0.2.0] - 2026-10-27

### Added

- Excel output: `ofdkit batch FOLDER -o 发票汇总.xlsx` writes a workbook, still with only
  the standard library. Invoice numbers, codes and tax IDs stay text (in a CSV, Excel
  turns a 20-digit 数电票 number into 2.4E+19), amounts are numbers and dates are
  dates. A totals row follows filters; duplicates and unreadable files are coloured
  and explained; a second sheet lists every line item.
- ZIP archives: `batch`, `show` and the MCP tool `list_ofd_invoices` read the `.ofd`
  files inside `.zip` archives, such as a batch download from the tax service.
- `ofdkit show`, and the shortcut `ofdkit PATH`: an invoice as aligned Chinese text,
  another document's text, or a table of the invoices in folders and archives with
  totals.
- `ofdkit.read_invoices()` reads files, folders and archives into `InvoiceFile`
  results.
- Totals without duplicates, and sums of amounts and tax, in the `batch` summary and
  `list_ofd_invoices`; an `item_names` column in the CSV.
- `ofdkit describe`: the file's structure as JSON with all text masked (Chinese
  characters become 字, digits 0, letters x/X), so problems can be reported without
  sharing an invoice. GitHub issue forms ask for it instead of the file.
- `invoice_type`: the invoice type as printed in its title, such as
  电子发票（增值税专用发票） or 上海增值税电子普通发票, in the JSON, the CSV from
  `batch` and the Markdown table.

### Changed

- Better reading order. Vertical labels written one character per line, such as
  购买方信息 and 备注 on e-invoices, are read as words instead of being scattered over
  the lines beside them. Pages with columns of prose are read column by column; tables
  are still read row by row.
- The CSV from `batch` has new `invoice_type` and `item_names` columns.
- Command-line help and messages are in Chinese. `text` and `show` say when a file has
  no text at all, which usually means a scan.

### Fixed

- Older invoices that share a number but have different invoice codes are no longer
  flagged as duplicates.
- Output piped into a program that stops reading early, such as `head`, no longer ends
  with an error.
- The MCP tool `read_ofd_text` with a page range no longer fails when one page in the
  range is damaged; that page is marked and the others are returned.

## [0.1.0] - 2026-10-26

First release.

### Added

- Read OFD documents (GB/T 33190) with only the Python standard library: pages,
  templates, page blocks and composite graphic units, tolerant of common producer bugs
  (absolute or wrongly cased paths, GBK names and encodings, broken XML prefixes).
- Text extraction in reading order, as plain text or Markdown.
- Invoice fields from e-invoices (数电票 and 增值税电子发票), from XML attachments,
  custom tags and OFD.xml metadata, with amounts and dates normalised and a warning when
  totals do not add up.
- Command line: `ofdkit info`, `text`, `invoice`, `batch` (CSV for Excel, duplicate
  invoice numbers flagged) and `mcp`.
- MCP server for AI tools (`pip install "ofdkit[mcp]"`), read-only, with an optional
  folder restriction.
- MarkItDown plugin (`pip install "ofdkit[markitdown]"`).
- The `ofd-reader` Agent Skill.

[Unreleased]: https://github.com/Edgar-311/ofdkit/compare/v0.12.4...HEAD
[0.12.4]: https://github.com/Edgar-311/ofdkit/compare/v0.12.3...v0.12.4
[0.12.3]: https://github.com/Edgar-311/ofdkit/compare/v0.12.2...v0.12.3
[0.12.2]: https://github.com/Edgar-311/ofdkit/compare/v0.12.1...v0.12.2
[0.12.1]: https://github.com/Edgar-311/ofdkit/compare/v0.12.0...v0.12.1
[0.12.0]: https://github.com/Edgar-311/ofdkit/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/Edgar-311/ofdkit/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/Edgar-311/ofdkit/compare/v0.9.10...v0.10.0
[0.9.10]: https://github.com/Edgar-311/ofdkit/compare/v0.9.9...v0.9.10
[0.9.9]: https://github.com/Edgar-311/ofdkit/compare/v0.9.8...v0.9.9
[0.9.8]: https://github.com/Edgar-311/ofdkit/compare/v0.9.7...v0.9.8
[0.9.7]: https://github.com/Edgar-311/ofdkit/compare/v0.9.6...v0.9.7
[0.9.6]: https://github.com/Edgar-311/ofdkit/compare/v0.9.5...v0.9.6
[0.9.5]: https://github.com/Edgar-311/ofdkit/compare/v0.9.4...v0.9.5
[0.9.4]: https://github.com/Edgar-311/ofdkit/compare/v0.9.3...v0.9.4
[0.9.3]: https://github.com/Edgar-311/ofdkit/compare/v0.9.2...v0.9.3
[0.9.2]: https://github.com/Edgar-311/ofdkit/compare/v0.9.1...v0.9.2
[0.9.1]: https://github.com/Edgar-311/ofdkit/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/Edgar-311/ofdkit/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/Edgar-311/ofdkit/compare/v0.7.1...v0.8.0
[0.7.1]: https://github.com/Edgar-311/ofdkit/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/Edgar-311/ofdkit/compare/v0.6.1...v0.7.0
[0.6.1]: https://github.com/Edgar-311/ofdkit/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/Edgar-311/ofdkit/compare/v0.5.1...v0.6.0
[0.5.1]: https://github.com/Edgar-311/ofdkit/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/Edgar-311/ofdkit/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/Edgar-311/ofdkit/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/Edgar-311/ofdkit/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/Edgar-311/ofdkit/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/Edgar-311/ofdkit/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/Edgar-311/ofdkit/releases/tag/v0.1.0
