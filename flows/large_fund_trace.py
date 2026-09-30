# -*- coding: utf-8 -*-
"""读取基准余额和已归一化银行流水，生成两种分配口径的完整资金链 HTML。

配置：config.yaml 指定基准时间、转账配对窗口、阈值和本地账户登记文件。
可选：--cutoff 覆盖基准时间；--opening-balances 指定已保存的期初余额 JSON。
默认基准文件缺失时先从已保存流水/邮件生成，不执行 PDF OCR。
输出：output-dir 下的 large_fund_trace.json 和 large_fund_trace_review.html。

示例：
  python flows/large_fund_trace.py
  python flows/large_fund_trace.py --input processed_data/normalized/bank_transactions.jsonl
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from flows.entrypoints import bootstrap_context, print_json
from flows.workflows.large_fund_trace import run


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument(
        "--input",
        default="processed_data/normalized/bank_transactions.jsonl",
        help="归一化银行流水 JSONL",
    )
    parser.add_argument("--output-dir", default="processed_data/normalized")
    parser.add_argument("--opening-balances", help="已保存的期初余额 JSON，默认自动匹配基准日期")
    parser.add_argument("--cutoff", help="基准日期时间，默认读取 config.yaml")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    ctx = bootstrap_context(__file__, args.config)
    print_json(run(ctx, args.input, args.output_dir, opening_balance_path=args.opening_balances, cutoff=args.cutoff))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
