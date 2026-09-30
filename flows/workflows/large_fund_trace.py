from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from flows.context import AppContext
from flows.modules.large_fund_trace import build_large_fund_trace
from flows.modules.large_fund_trace_html import write_large_fund_trace_html
from flows.workflows.bank_opening_balance import run as run_opening_balance


logger = logging.getLogger(__name__)


def run(
    ctx: AppContext,
    input_path: str | Path = "processed_data/normalized/bank_transactions.jsonl",
    output_dir: str | Path = "processed_data/normalized",
    *,
    opening_balance_path: str | Path | None = None,
    cutoff: str | None = None,
) -> dict[str, Any]:
    source = ctx.resolve_path(input_path)
    transactions = _read_jsonl(source)
    return generate(ctx, transactions, output_dir, input_path=source, opening_balance_path=opening_balance_path, cutoff=cutoff)


def generate(
    ctx: AppContext,
    transactions: list[dict[str, Any]],
    output_dir: str | Path,
    *,
    input_path: Path | None = None,
    opening_balance_path: str | Path | None = None,
    cutoff: str | None = None,
) -> dict[str, Any]:
    output = ctx.resolve_path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    config = ctx.config.get("large_fund_trace", {})
    if not isinstance(config, dict):
        raise ValueError("large_fund_trace 配置必须是 mapping")
    effective_cutoff = str(cutoff or ctx.config.get("bank_opening_balance", {}).get("cutoff", "2016-01-01 10:00:00"))
    baseline_choice = str(opening_balance_path or config.get("opening_balance_file", "auto"))
    if baseline_choice.casefold() == "auto":
        filename = str(ctx.config.get("bank_opening_balance", {}).get("output_filename", "auto"))
        if filename.casefold() == "auto":
            filename = f"bank_opening_balances_{datetime.fromisoformat(effective_cutoff):%Y-%m-%d_%H%M%S}.json"
        baseline_path = output / filename
        if not baseline_path.is_file():
            if input_path is None:
                raise FileNotFoundError("请先生成基准余额，或提供银行流水输入文件")
            baseline_summary = run_opening_balance(ctx, input_path, output, cutoff=effective_cutoff)
            baseline_path = Path(baseline_summary["output"])
    else:
        baseline_path = ctx.resolve_path(baseline_choice)
    baseline = _read_mapping(baseline_path)
    if not baseline.get("cutoff") or not isinstance(baseline.get("accounts"), list):
        raise ValueError("基准余额文件缺少 cutoff 或 accounts，请先重新生成基准余额")
    review_path = ctx.resolve_path(config.get("account_review_file", "raw_data/large_fund_trace_review.local.json"))
    review = _read_mapping(review_path) if review_path.is_file() else {}
    logger.info("正在计算连续余额和两种资金分配路径，流水数量：%s", len(transactions))
    trace = build_large_fund_trace(
        transactions,
        threshold=config.get("threshold", 50000),
        allocation_method=config.get("allocation_method", "proportional"),
        opening_balances=baseline,
        cutoff=effective_cutoff,
        account_review=review,
        transfer_window_days=config.get("transfer_window_days", 3),
        transfer_fee_limit=config.get("transfer_fee_limit", 100),
        balance_tolerance=config.get("balance_tolerance", "0.01"),
        chain_min_share=config.get("chain_min_share", "0.50"),
        currencies=_string_list(config.get("currencies", ["CNY"])),
        excluded_account_types=_string_list(
            config.get("excluded_account_types", ["信用卡", "贷记卡", "支付账户"])
        ),
    )
    trace["opening_balance_source"] = str(baseline_path)
    trace["opening_balance_generated_at"] = baseline.get("generated_at", "")
    trace["account_review_source"] = str(review_path)
    json_path = output / "large_fund_trace.json"
    html_path = output / "large_fund_trace_review.html"
    json_path.write_text(json.dumps(trace, ensure_ascii=False, indent=2), encoding="utf-8")
    html_result = write_large_fund_trace_html(trace, html_path)
    summary = {
        **trace["summary"],
        "input": str(input_path) if input_path else "当前归一化结果",
        "json": str(json_path),
        "html": html_result,
        "opening_balance_source": str(baseline_path),
    }
    logger.info("Finished large fund trace generation: %s", summary)
    return summary


def _read_mapping(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"资金追溯配置或基准文件必须是 JSON 对象：{path.name}")
    return value


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"银行归一化流水不存在：{path}")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    raise ValueError("列表配置必须是字符串或数组")
