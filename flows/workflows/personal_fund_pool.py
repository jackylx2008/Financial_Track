from __future__ import annotations

import csv
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from flows.context import AppContext
from flows.modules.personal_fund_pool import build_personal_fund_pool


def run(
    ctx: AppContext,
    normalized_dir: str | Path,
    output_dir: str | Path,
) -> dict[str, Any]:
    normalized_path = ctx.resolve_path(normalized_dir)
    output_path = ctx.resolve_path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    records = _read_jsonl(normalized_path / "bank_transactions.jsonl")
    records.extend(_read_jsonl(normalized_path / "payment_transactions.jsonl"))
    review_config = ctx.config.get("bank_transaction_review", {})
    if not isinstance(review_config, dict):
        raise ValueError("bank_transaction_review 配置必须是 mapping")
    result = build_personal_fund_pool(
        records,
        credit_card_refund_window_days=int(review_config.get("credit_card_refund_window_days", 31)),
        partial_refund_max_difference=Decimal(str(review_config.get("partial_refund_max_difference", 200))),
        partial_refund_max_difference_ratio=Decimal(
            str(review_config.get("partial_refund_max_difference_ratio", 0.05))
        ),
    )
    json_path = output_path / "personal_fund_pool.json"
    monthly_csv_path = output_path / "personal_fund_pool_monthly.csv"
    transaction_csv_path = output_path / "personal_fund_pool_transactions.csv"
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=_json_default), encoding="utf-8")
    _write_csv(monthly_csv_path, [month for currency in result["currencies"] for month in currency["months"]])
    _write_csv(transaction_csv_path, result["transactions"])
    summary = {
        "normalized_dir": str(normalized_path),
        "output_dir": str(output_path),
        "input_transactions": len(records),
        "currencies": len(result["currencies"]),
        "monthly_records": sum(len(item["months"]) for item in result["currencies"]),
        "json": str(json_path),
        "monthly_csv": str(monthly_csv_path),
        "transactions_csv": str(transaction_csv_path),
    }
    return summary


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        if not fields:
            return
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows({key: _json_default(value) if isinstance(value, Decimal) else value for key, value in row.items()}
                         for row in rows)


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value.quantize(Decimal("0.01")), "f")
    raise TypeError(f"Unsupported JSON value: {type(value).__name__}")
