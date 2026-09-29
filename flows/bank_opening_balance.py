# -*- coding: utf-8 -*-
"""计算借记账户时点余额，并读取同年一月邮件作为信用卡余额基准。

本入口读取现有归一化 JSONL 和月度邮件，不扫描 PDF，也不调用 AI/OCR。

示例：
  python flows/bank_opening_balance.py
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from flows.entrypoints import bootstrap_context
from flows.workflows.bank_opening_balance import run
from logging_config import configure_utf8_stdio


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument(
        "--input",
        default="processed_data/normalized/bank_transactions.jsonl",
        help="归一化银行流水 JSONL",
    )
    parser.add_argument("--output-dir", default="processed_data/normalized")
    parser.add_argument(
        "--statement-balances",
        default="processed_data/normalized/bank_credit_statement_balances.json",
        help="原始邮件记录不可用时读取的信用卡结算锚点 JSON",
    )
    parser.add_argument(
        "--email-records",
        default=None,
        help="信用卡月度邮件记录 JSONL；留空时使用 config.yaml",
    )
    parser.add_argument(
        "--cutoff",
        default=None,
        help="余额基准日期时间；留空时使用 config.yaml，例如 2016-01-01 10:00:00",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    configure_utf8_stdio()
    ctx = bootstrap_context(__file__, args.config)
    run(
        ctx,
        args.input,
        args.output_dir,
        cutoff=args.cutoff,
        statement_balances_path=args.statement_balances,
        email_records_path=args.email_records,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
