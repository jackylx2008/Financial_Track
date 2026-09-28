from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from flows.context import AppContext
from flows.modules.bank_opening_balance import build_bank_opening_balances


logger = logging.getLogger(__name__)
BEIJING_TIMEZONE = timezone(timedelta(hours=8), name="北京时间")


def run(
    ctx: AppContext,
    input_path: str | Path = "processed_data/normalized/bank_transactions.jsonl",
    output_dir: str | Path = "processed_data/normalized",
) -> dict[str, Any]:
    source = ctx.resolve_path(input_path)
    transactions = _read_jsonl(source)
    return generate(ctx, transactions, output_dir, input_path=source)


def generate(
    ctx: AppContext,
    transactions: list[dict[str, Any]],
    output_dir: str | Path,
    *,
    input_path: Path | None = None,
) -> dict[str, Any]:
    config = ctx.config.get("bank_opening_balance", {})
    if not isinstance(config, dict):
        raise ValueError("bank_opening_balance 配置必须是 mapping")
    cutoff = str(config.get("cutoff", "2015-01-01 10:00:00"))
    filename = str(
        config.get(
            "output_filename",
            "bank_opening_balances_2015-01-01_100000.json",
        )
    ).strip()
    if not filename or Path(filename).name != filename or not filename.casefold().endswith(".json"):
        raise ValueError("bank_opening_balance.output_filename 必须是单个 JSON 文件名")

    result = build_bank_opening_balances(transactions, cutoff=cutoff)
    result["generated_at"] = datetime.now(BEIJING_TIMEZONE).isoformat(sep=" ", timespec="seconds")
    result["input"] = str(input_path) if input_path else "当前归一化结果"
    output = ctx.resolve_path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    output_path = output / filename
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = {
        **result["summary"],
        "cutoff": result["cutoff"],
        "output": str(output_path),
        "missing_items": [
            {
                "bank_name": item["bank_name"],
                "card_type": item["card_type"],
                "account_tail": item["account_tail"],
                "currency": item["currency"],
                "reason": "；".join(item["warnings"]),
            }
            for item in result["missing_items"]
        ],
    }
    if summary["missing_items"]:
        logger.warning("Bank opening balance has missing items: %s", summary["missing_items"])
    logger.info("Finished bank opening balance calculation: %s", summary)
    return summary


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"银行归一化流水不存在：{path}")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
