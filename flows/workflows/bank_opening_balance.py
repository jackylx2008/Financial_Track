from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from flows.context import AppContext
from flows.modules.bank_opening_balance import build_bank_opening_balances
from flows.modules.financial_email_record_reader import read_email_credit_statement_balances
from flows.modules.transaction_traceability import enrich_source_file_hashes


logger = logging.getLogger(__name__)
BEIJING_TIMEZONE = timezone(timedelta(hours=8), name="北京时间")


def run(
    ctx: AppContext,
    input_path: str | Path = "processed_data/normalized/bank_transactions.jsonl",
    output_dir: str | Path = "processed_data/normalized",
    *,
    cutoff: str | None = None,
    statement_balances_path: str | Path = "processed_data/normalized/bank_credit_statement_balances.json",
    email_records_path: str | Path | None = None,
) -> dict[str, Any]:
    source = ctx.resolve_path(input_path)
    transactions = _read_jsonl(source)
    config = ctx.config.get("bank_opening_balance", {})
    if not isinstance(config, dict):
        raise ValueError("bank_opening_balance 配置必须是 mapping")
    email_source = ctx.resolve_path(
        email_records_path
        or config.get("email_records_path", "raw_data/financial_email/financial_email_records.jsonl")
    )
    if email_source.is_file():
        statement_balances = read_email_credit_statement_balances(email_source)
        enrich_source_file_hashes(statement_balances, ctx.project_root)
        statement_source = email_source
    else:
        statement_source = ctx.resolve_path(statement_balances_path)
        statement_balances = _read_json_list(statement_source)
    return generate(
        ctx,
        transactions,
        output_dir,
        input_path=source,
        cutoff=cutoff,
        statement_balances=statement_balances,
        statement_source=statement_source if statement_balances else None,
    )


def generate(
    ctx: AppContext,
    transactions: list[dict[str, Any]],
    output_dir: str | Path,
    *,
    input_path: Path | None = None,
    cutoff: str | None = None,
    statement_balances: list[dict[str, Any]] | None = None,
    statement_source: Path | None = None,
) -> dict[str, Any]:
    config = ctx.config.get("bank_opening_balance", {})
    if not isinstance(config, dict):
        raise ValueError("bank_opening_balance 配置必须是 mapping")
    effective_cutoff = str(cutoff or config.get("cutoff", "2016-01-01 10:00:00")).strip()
    result = build_bank_opening_balances(
        transactions,
        cutoff=effective_cutoff,
        statement_balances=statement_balances,
    )
    filename = str(config.get("output_filename", "auto")).strip()
    if filename.casefold() == "auto":
        cutoff_time = datetime.fromisoformat(result["cutoff"])
        filename = f"bank_opening_balances_{cutoff_time:%Y-%m-%d_%H%M%S}.json"
    if not filename or Path(filename).name != filename or not filename.casefold().endswith(".json"):
        raise ValueError("bank_opening_balance.output_filename 必须是 auto 或单个 JSON 文件名")
    result["generated_at"] = datetime.now(BEIJING_TIMEZONE).isoformat(sep=" ", timespec="seconds")
    result["input"] = str(input_path) if input_path else "当前归一化结果"
    result["credit_statement_source"] = str(statement_source) if statement_source else "无可用邮件结算锚点"
    output = ctx.resolve_path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    output_path = output / filename
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = {
        **result["summary"],
        "cutoff": result["cutoff"],
        "output": str(output_path),
        "credit_statement_source": result["credit_statement_source"],
        "icbc_credit_statement_currencies": result["icbc_credit_statement_currencies"],
        "icbc_credit_ignored_currencies": result["icbc_credit_ignored_currencies"],
        "available_items": [
            {
                "bank_key": item["bank_key"],
                "bank_name": item["bank_name"],
                "card_type": item["card_type"],
                "account_tail": item["account_tail"],
                "currency": item["currency"],
                "balance": item["balance"],
                "credit_balance": item.get("credit_balance", "0.00"),
                "method": item["method"],
                "anchor": item["anchor"],
                "calculation_details": item.get("calculation_details"),
            }
            for item in result["accounts"]
            if item["status"] == "available"
        ],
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
        "institution_totals": result["institution_totals"],
    }
    _log_human_summary(summary)
    return summary


def format_human_summary(summary: dict[str, Any]) -> str:
    lines = [
        "银行期初余额基准统计完成",
        f"基准时间：{summary['cutoff']}",
        f"信用卡结算依据：{summary.get('credit_statement_source', '当前归一化结果中的月度邮件')}",
        (
            "工商银行信用卡邮件币种："
            + "、".join(summary.get("icbc_credit_statement_currencies", []))
            if summary.get("icbc_credit_statement_currencies")
            else "工商银行信用卡邮件币种：无"
        ),
        (
            "工商银行信用卡未在该期邮件显示、未统计的币种："
            + "、".join(summary.get("icbc_credit_ignored_currencies", []))
            if summary.get("icbc_credit_ignored_currencies")
            else "工商银行信用卡未在该期邮件显示、未统计的币种：无"
        ),
        (
            f"账户数量：共 {summary['accounts_total']} 项，"
            f"统计到 {summary['accounts_available']} 项，"
            f"未统计到 {summary['accounts_missing']} 项"
        ),
        "",
        f"已统计到的银行及卡片（{summary['accounts_available']} 项）：",
    ]
    available = summary.get("available_items", [])
    if available:
        for item in available:
            lines.append(
                "- "
                f"{item['bank_name']}｜{item['card_type']}｜账户尾号 {item['account_tail']}｜"
                f"{item['currency']}｜最终余额 {item['balance']}｜"
                f"可用/溢缴余额 {item.get('credit_balance', '0.00')}｜"
                f"{_method_label(item['method'])}"
            )
            if item.get("bank_key") == "icbc" and item["card_type"] == "信用卡":
                lines.extend(_format_icbc_credit_calculation(item))
    else:
        lines.append("- 无")

    lines.extend(["", f"未统计到的银行及卡片（{summary['accounts_missing']} 项）："])
    missing = summary.get("missing_items", [])
    if missing:
        for item in missing:
            lines.append(
                "- "
                f"{item['bank_name']}｜{item['card_type']}｜账户尾号 {item['account_tail']}｜"
                f"{item['currency']}｜原因：{item['reason']}"
            )
    else:
        lines.append("- 无")

    lines.extend(["", "按银行、卡片类型及币种汇总："])
    totals = summary.get("institution_totals", [])
    if totals:
        for item in totals:
            balance = item["balance"] if item["balance"] is not None else "未取得"
            credit_balance = (
                item.get("credit_balance")
                if item.get("credit_balance") is not None
                else "未取得"
            )
            completeness = "完整" if item["is_complete"] else "不完整"
            lines.append(
                "- "
                f"{item['bank_name']}｜{item['card_type']}｜{item['currency']}｜"
                f"最终余额 {balance}｜可用/溢缴余额 {credit_balance}｜"
                f"{completeness}（统计到 {item['accounts_available']}/"
                f"{item['accounts_total']} 个账户）"
            )
    else:
        lines.append("- 无")
    lines.extend(["", f"结果文件：{summary['output']}"])
    return "\n".join(lines)


def _log_human_summary(summary: dict[str, Any]) -> None:
    missing_section = False
    for line in format_human_summary(summary).splitlines():
        if line.startswith("未统计到的银行及卡片"):
            missing_section = True
            logger.info(line)
            continue
        if line.startswith("按银行、卡片类型及币种汇总"):
            missing_section = False
        if missing_section and line.startswith("- ") and line != "- 无":
            logger.warning(line)
        else:
            logger.info(line)


def _format_icbc_credit_calculation(item: dict[str, Any]) -> list[str]:
    anchor = item.get("anchor") or {}
    details = item.get("calculation_details") or {}
    if not details:
        return []
    lines = [
        (
            f"  邮件账单周期：{anchor.get('period_start', '—')} 至 "
            f"{anchor.get('period_end', '—')}；邮件应还款额 "
            f"{details['anchor_amount_due']} {item['currency']}；"
            f"邮件结算净余额 {details['anchor_net_balance']} {item['currency']}"
        ),
        f"  反推区间流水：{len(details['transactions'])} 笔",
    ]
    for transaction in details["transactions"]:
        lines.append(
            f"  流水 {transaction['transaction_time']}｜{transaction['direction']}金额 "
            f"{transaction['amount']} {item['currency']}｜"
            f"流水标识 {transaction['transaction_id']}"
        )
    lines.append(
        f"  区间收入金额 {details['interval_inflow']} {item['currency']}；"
        f"区间支出金额 {details['interval_outflow']} {item['currency']}；"
        f"区间净变动金额 {details['interval_net_change']} {item['currency']}"
    )
    operation = "-" if details["operation"] == "subtract" else "+"
    lines.append(
        f"  计算式：期初净余额 {details['final_net_balance']} {item['currency']} = "
        f"邮件结算净余额 {details['anchor_net_balance']} {item['currency']} "
        f"{operation} 区间净变动金额 {details['interval_net_change']} {item['currency']}"
    )
    return lines


def _method_label(method: str) -> str:
    return {
        "observed_at_cutoff": "基准时点直接余额",
        "calculated_forward_from_latest_balance": "由此前余额向前计算",
        "calculated_backward_from_earliest_balance": "由后续余额反向计算",
        "calculated_forward_from_email_statement": "由月度邮件应还款额向前计算",
        "calculated_backward_from_email_statement": "由月度邮件应还款额反向计算",
    }.get(method, method or "未知计算方式")


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"银行归一化流水不存在：{path}")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _read_json_list(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError(f"信用卡邮件结算锚点必须是 JSON 数组：{path}")
    return [item for item in payload if isinstance(item, dict)]
