from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ROOT_PATH = str(PROJECT_ROOT)
if ROOT_PATH not in sys.path:
    sys.path.insert(0, ROOT_PATH)

from flows.entrypoints import bootstrap_context, print_json
from flows.workflows.personal_fund_pool import run as run_personal_fund_pool


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="生成个人资金池月度余额与流水汇总")
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml.")
    parser.add_argument("--normalized-dir", default="processed_data/normalized")
    parser.add_argument("--output-dir", default="processed_data/fund_pool")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    ctx = bootstrap_context(__file__, args.config)
    summary = run_personal_fund_pool(
        ctx=ctx,
        normalized_dir=args.normalized_dir,
        output_dir=args.output_dir,
    )
    print_json(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
