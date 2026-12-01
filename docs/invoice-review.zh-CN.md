# 批量核对 OFD 发票

`ofdkit review` 从 OFD 文件、文件夹和 ZIP 读取发票数据，生成需要人工看的清单。适合在汇总报销或复核资料之前找出需核对的记录。检查在本机完成，原始文件无需改名或解压。

## 先看一批文件

```powershell
py -m ofdkit review "D:\本月资料" -r
py -m ofdkit review "D:\下载\一批资料.zip" -o "核对清单.xlsx"
```

第一条显示总数、问题统计和前 25 条有提醒的记录。第二条保存完整工作簿，包含「概览」「核对清单」「文件」「明细」四张表。按序号可在四张表之间找到同一条记录。发票号码和税号在 Excel 中保留为文本，日期和可识别的金额可以排序。

## 缩小核对范围

```powershell
py -m ofdkit review "D:\本月资料" -r --from 2026-04-01 --to 2026-04-30 --only-issues -o "四月提醒.xlsx"
py -m ofdkit review "D:\本月资料" --expect-buyer "示例公司" --issue buyer_mismatch -o "抬头清单.xlsx"
py -m ofdkit review "D:\本月资料" --seller "服务单位" --issue total_mismatch --issue duplicate_conflict --format json
```

- `--from` 和 `--to` 包含当天。筛选日期时，缺失或无效日期的记录不会出现在结果中。要专查这类记录，改用 `--issue date_missing --issue date_invalid`。
- `--buyer`、`--seller` 按名称或税号关键词筛选。`--expect-buyer` 用于检查应有的购买方，可重复写完整公司名和税号。
- `--only-issues` 仅保留有提醒的记录，包含未读到发票数据和文件无法读取。可多次传 `--issue`，保留匹配任一问题代码的记录。日期、购买方和销售方筛选会同时生效。
- 发票代码与号码相同的记录会跨文件检查。如果发票有号码但没有代码，就按号码检查。同号比较先于筛选，所以即使另一份副本被日期或名称筛选掉，本条仍会显示同号提醒。

## 理解提醒

| 情况 | 常用代码 | 如何处理 |
| --- | --- | --- |
| 票面不含税金额加税额，和价税合计差异超过 0.01 元 | `total_mismatch` | 核对原文件中的三个金额 |
| 明细金额或税额和票面相应合计差异超过 0.01 元 | `line_amount_mismatch`、`line_tax_mismatch` | 查看明细，包括折扣和负数行 |
| 缺少或无法读取数字 | `amount_missing`、`amount_invalid`、`line_amount_incomplete`、`line_tax_incomplete` | 明细有空缺时不会用不完整的和与票面比较 |
| 同号记录金额、购销方、日期或明细有差异 | `duplicate_conflict` | 逐条核对，暂缓把副本合并计数 |
| 同号记录有不完整的数据或关键信息一致 | `duplicate_incomplete`、`duplicate_match` | 查看对应副本，确认是否重复归档 |
| 购买方和指定值不同 | `buyer_mismatch` | 核对购买方名称及税号 |
| 发票号缺失，或开票日期缺失或无效 | `number_missing`、`date_missing`、`date_invalid` | 查看票面以及实际可提取的数据 |
| 未发现发票数据或不能读取 OFD | `not_invoice`、`unreadable` | 打开原文件核对。扫描件可能没有可读文字 |

这是对文件可读字段的一致性检查，不做发票真伪核验或电子签名验证。即使没有提醒，也请按单位要求核对原文件。

## 给程序读取

`-o 核对清单.json` 保存带筛选条件、计数、原值和问题代码的 JSON。`-o 核对清单.csv` 保存带 UTF-8 BOM 的逐文件表格，`issue_codes` 用 `|` 分隔，`issue_details` 是 JSON 列表。为避免表格软件将文本误当作公式，CSV 对部分公式样式的文本加单引号。需要程序读取原值时选 JSON。

## 比较两次核对

先保存完整报告，过一段时间对同一批路径用相同选项再跑一次。把上次的报告放在命令前面，把本次的报告放在后面。

```powershell
# 第一次核对
py -m ofdkit review "D:\本月资料" -r -o "上次.json"

# 下次核对时运行这两条
py -m ofdkit review "D:\本月资料" -r -o "本次.json"
py -m ofdkit review-diff "上次.json" "本次.json"
```

对比会列出本次新出现、仍出现、已消失和未能确认消失的提醒。已消失表示两份报告都包含完整扫描记录、双方能用唯一文件标签和发票标识对应，本次也有足够的数据通过同一项检查。移走文件、换了一张发票、缺少金额导致无法再核对，都会保留上次的提醒，标为未能确认。筛选后或扫描不完整的报告也可用来对照已看到的提醒。要确认哪些提醒消失，请使用完整报告。

保持相同的输入路径写法和购买方设置。比较使用完整路径或 ZIP 成员标签，不会按文件名或发票号码猜测改名、移动或归档后的文件去向。结果只反映读取和核对情况，不能用于判断发票真伪。

加 `-o "变化.json"` 可以保存全部结果和前后证据。每份输入报告最多 64 MiB、50,000 条记录。报告可能含原始文件路径及识别值，请按所在单位的资料保管要求存放。
