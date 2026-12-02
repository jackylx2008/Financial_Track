# Financial Track 项目进度

更新时间：2026-11-30

## 2026-11-30 个人资金池

- 资金池以 2015-01-01 为起点，各币种分别汇总当前银行流水账户的期初余额和后续月度收支；缺少起点余额的账户按 0，池余额允许为负。
- 起点日的账户余额作为基准快照，逐笔池级现金流从次日累计，避免重复计算基准日流水。
- 信用卡消费按交易发生日进入资金池；金额相同的消费/退款对仍保留交易记录，但不计池级金额；金额不同的退款与原交易分别按实际金额计入。
- 本人账户之间有互相账号证据且唯一匹配的转账不计入资金池金额，仍保留在交易明细中；月度资金池汇总不做单笔收入的资金来源归属。
- 新增 `flows/personal_fund_pool.py` 与 GUI“个人资金池”工作流，生成 JSON、月度 CSV 和逐笔分类 CSV。

## 2026-11-30 HTML 工作台重构

- `main.py` 保留为入口，Tk 控制窗只提供启动和退出；退出时安全取消运行任务并关闭本地服务，关浏览器不影响服务生命周期。
- 全部工作流与全局配置迁移到 HTML 工作台，采用“任务卡片首页 → 工作流详情”导航；共享实时日志、进度、耗时、取消、路径选择和专用审核入口一并迁移。
- Windows 启动 Chrome 独立新窗口并定位主显示器工作区；非 Windows 使用系统默认浏览器。

## 2026-11-30 本地 AI 配置入口

- 本机 AI 服务地址、模型标识和令牌统一从根目录被 Git 忽略的 `AI.env` 读取；进程环境变量优先，`common.env` 仅作后备，`config.yaml` 可覆盖客户端默认值。
- 工作台只显示 `AI.env` 配置入口及按需连接说明，不显示连接地址、令牌、模型标识或本机模型路径。
- AI 自检只输出服务和模型是否可用的状态；客户端错误和日志不再输出服务地址或模型路径。

## 当前定位

Financial Track 是个人消费与银行流水的本地化采集、整理和账本构建工具。项目坚持本地优先：真实账单、订单截图、邮箱授权码、附件密码、浏览器登录态和模型路径都留在本机，不进入版本库。

自 2026-09-14 起，流水数据策略统一为：安卓 App 截图及其结构化结果是流水主来源；邮件正文、邮件附件和网站 PDF 只作为校验、对账与凭证材料，不直接作为新增权威流水来源。

## 已完成能力

- 京东订单页通过 Playwright 导出 PDF，保留浏览器登录态复用能力。
- 淘宝订单页通过 `pyautogui` 半自动打印 PDF，适合人工可控的批量归档。
- macOS/Windows 可通过统一 ADB 能力采集多个安卓 App 的交易流水截图，支持连接检查、单张、固定页数滚动和自动滚动到底。
- App 名称、输出目录、参考分辨率和滑动参数由本机 `common.env` 配置，新增 App 不需要新增入口脚本。
- 本机安卓采集列表已增加光大银行账单页面。
- 拼多多、美团截图可调用外部项目提供的 OpenAI 兼容视觉模型识别为订单 JSON。
- 邮件/PDF 可通过 IMAP 或本地 `.eml` 导入，保存为安卓流水的校验对账材料。
- 邮件附件支持密码清单准备、按密码规则解密/解压，以及可选 GPU 破解阶段。
- 银行流水、支付宝/微信记录和购物/服务订单分别以原有记录结构输出到 `normalized_data/` 三份 JSONL，供后续业务读取。
- `processed_data/normalization/` 保存归一化过程产物，包括 `financial_transactions` 财务事实层、订单/付款关联、审核页和质量报告。
- 已实现最终账本 `ledger` 构建，账本以银行/支付流水为主，订单只补充消费明细。
- 已实现按月份拆分的人工校核 Excel：`processed_data/review/ledger_review.xlsx`。

## 主要入口

```text
flows/financial_email_bot.py         # 邮件/PDF 校验材料采集与历史兼容整理
flows/android_transaction_capture.py # 安卓 USB 实体机交易流水截图采集
flows/order_image_ai.py              # 订单截图 AI 识别
flows/normalize_transactions.py      # 统一 normalized 中间层
flows/ledger_build.py                 # 最终账本构建
flows/ledger_review_export.py         # 人工校核 Excel 导出
```

## 推荐运行顺序

```powershell
python flows/financial_email_bot.py --stage all --skip-crack
python flows/order_image_ai.py pdd --all --max-tokens 1024
python flows/order_image_ai.py meituan --all --max-tokens 1024
python flows/normalize_transactions.py
python flows/ledger_build.py
python flows/ledger_review_export.py
```

需要破解账单附件密码时，先确认 `config.yaml` 中的 hashcat/john 路径，再运行：

```powershell
python flows/financial_email_bot.py --stage crack
python flows/financial_email_bot.py --stage prepare
python flows/financial_email_bot.py --stage extract
python flows/financial_email_bot.py --stage normalize
```

## 当前数据产物

```text
raw_data/financial_email/financial_email_records.jsonl
raw_data/financial_email/attachment_inventory.json
raw_data/financial_email/extracted_attachments/attachment_extract_manifest.json
raw_data/order_json/pdd/
raw_data/order_json/meituan/
normalized_data/bank_transactions.jsonl
normalized_data/payment_transactions.jsonl
normalized_data/service_transactions.jsonl
processed_data/normalization/financial_transactions.jsonl
processed_data/normalization/financial_transaction_links.jsonl
processed_data/ledger/ledger_entries.jsonl
processed_data/ledger/ledger_entries.json
processed_data/ledger/ledger_quality_report.md
processed_data/review/ledger_review.xlsx
```

## 已知限制

- 银行 App 截图目前只完成通用采集，尚未实现银行流水图像 schema、结构化识别和跨截图去重。
- 邮件/PDF 与安卓截图流水之间的逐笔差异核验尚未实现；现有邮件归一化代码仅作历史兼容。
- 京东、淘宝目前以 PDF 归档为主，尚未完成订单级结构化解析。
- 视觉模型识别订单截图时仍可能漏读金额、订单号或截断内容，需要抽样复核。
- 银行邮件正文候选交易通常字段不完整，附件解析结果比正文正则候选更可靠。
- 最终账本分类仍以规则为主，复杂场景需要人工校核或后续补充规则。
- 人工校核 Excel 已能导出，但人工修正回读为 `manual_overrides.json` 的闭环仍未完成。
- 统计报表 `flows/ledger_report_export.py` 尚未实现。

## 下一步

1. 定义银行 App 截图流水 schema，并实现光大银行截图结构化识别。
2. 实现跨截图流水去重，形成安卓截图权威流水中间层。
3. 为邮件/PDF 产物增加 `reconciliation` 来源标记和逐笔差异核验报告。
4. 实现 `ledger_review_import.py`，读取人工校核 Excel 并生成 `processed_data/ledger/manual_overrides.json`。
5. 实现统计报表，并持续完善分类与目标人识别规则。

## Git 同步注意

提交前必须确认不会包含以下本地隐私数据：

```text
common.env
AI.env
financial_attachment_passwords.env
raw_data/
processed_data/
logs/
vendor/
浏览器 profile、订单截图、账单 PDF、邮箱附件、授权码和密码
```

本次文档同步目标是让 README 和项目进度文件反映当前代码实际能力，便于后续继续实现人工校核回读和统计报表。
