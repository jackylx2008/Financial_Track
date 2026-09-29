# 归一化数据保留与清理说明

本说明针对 `processed_data/normalized/`。该目录被 Git 忽略；Git 推送**不会**备份其中的个人财务数据。清理前应先制作独立备份，并确认 `raw_data/`、人工审核成果及本机配置仍完整。本文只说明文件用途，不授权自动删除。

## 必须优先保留的版本链

| 文件 | 原因 |
| --- | --- |
| `bank_transactions_history.jsonl` | 银行流水被新版本替代时，保存旧记录及前后指纹关联。 |
| `orders_history.jsonl` | 订单旧版本的修正历史。 |
| `financial_transactions_history.jsonl` | 综合财务流水旧版本的修正历史。 |

这三个历史文件由归一化流程追加写入，不能仅用**当前**原始文件重建已经发生过的修改过程。若需要缩减占用，可以先离线备份或压缩副本；继续运行归一化前，原路径下仍应保留完整历史。不要把历史文件当作可随时再生成的缓存。

## 当前工作快照

| 文件 | 当前代码中的用途 |
| --- | --- |
| `bank_transactions.jsonl` | 银行流水基准、资金追溯、期初余额、财务合并及人工审核的数据源；下次归一化会与它比较版本。 |
| `orders.jsonl` | 订单合并及人工审核的数据源；下次归一化会与它比较版本。 |
| `financial_transactions.jsonl` | 综合流水和账本的数据源；下次归一化会与它比较版本。 |
| `financial_transaction_links.jsonl` | 订单与付款关联的审核、账本数据源。 |

前三个文件理论上可从原始资料重新生成，但删除后再运行会失去“上一版当前记录”这一比较依据，影响新旧版本关联；日常使用应留在原路径。关联文件可通过合并流程重建，但在使用审核导出或账本前必须存在。

## 可重新生成的输出

- `bank_transactions.json`、`orders.json`、`financial_transactions.json`：与同名 `.jsonl` 一起生成的便于阅读的 JSON 副本；仓库内的后续 Python 流程读取对应 JSONL，不依赖这些副本。清理前仍应确认仓库外程序没有使用它们。
- `financial_transaction_links.json`、`payment_chain_links.json/jsonl`：可由银行、订单及支付流水重新关联生成；若正在人工核对链路，应先保留当次快照。
- `large_fund_trace.json`、`normalized_summary.json`、`email_normalization_unresolved.json`：可由相应流程重建。未解决文件清单也供 GUI 当前页面读取，删除后页面在重新归一化前可能无法显示原清单。
- HTML、质量报告及带日期的银行期初余额 JSON 是生成结果；若需保存某次人工核对或某一时间口径的结果，应先单独归档，不应把“可重建”理解为“历史结果完全相同”。

`backups/` 中存放修正前的快照，属于独立备份，不按普通生成副本处理。`processed_data/pdf_html_review/` **不在本目录内**，其中的 PDF OCR 缓存及人工审核通过标记应另外保留；删除它们可能导致已审核 PDF 重新识别。原始邮件、附件和人工选择文件也应单独备份。

## 2026-09-29 只读盘点

当时 `processed_data/normalized/` 顶层有 16 个 JSON/JSONL，合计约 3.23 GiB。最大的是 `financial_transactions_history.jsonl` 与 `bank_transactions_history.jsonl`，它们承载历史版本，不应为节省空间直接删除。五个与 JSONL 成对生成的 `.json` 副本合计约 475 MiB；这只是潜在清理空间，**本次没有删除任何文件**。

盘点时目录内没有 `bank_credit_statement_balances.json` 或 `bank_opening_balances_*.json`。文件清单会随运行变化，清理时以当时实际文件及调用关系再次核对。
