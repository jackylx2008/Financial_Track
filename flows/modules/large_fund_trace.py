"""基于期初余额、余额校验和本人账户互转的双方案资金链。"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from typing import Any

from flows.modules.bank_transaction_schema import normalize_currency
from flows.modules.fund_trace_chains import build_chains
from flows.modules.fund_trace_ledger import build_scenario
from flows.modules.fund_trace_money import cents, digest, money
from flows.modules.fund_transfer_matcher import account_digits, match_transfers


DEFAULT_EXCLUDED_ACCOUNT_TYPES = {"信用卡", "贷记卡", "支付账户"}


def build_large_fund_trace(
    transactions: list[dict[str, Any]],
    *,
    threshold: int | float | str = 50000,
    lookback_days: int | str | None = None,
    allocation_method: str = "proportional",
    currencies: list[str] | None = None,
    excluded_account_types: list[str] | None = None,
    opening_balances: dict[str, Any] | None = None,
    cutoff: str | None = None,
    account_review: dict[str, Any] | None = None,
    transfer_window_days: int = 3,
    transfer_fee_limit: int | float | str = 100,
    balance_tolerance: int | float | str = "0.01",
    chain_min_share: int | float | str = "0.50",
) -> dict[str, Any]:
    minimum = _amount_setting(threshold, "大额阈值", positive=True)
    fee_limit = _amount_setting(transfer_fee_limit, "转账手续费上限")
    tolerance = _amount_setting(balance_tolerance, "余额核对容差")
    if int(transfer_window_days) < 0:
        raise ValueError("转账匹配天数不能小于零")
    method = str(allocation_method).strip().lower()
    if method not in {"proportional", "lifo", "fifo"}:
        raise ValueError("资金分配方式只能是 proportional、lifo 或 fifo")
    baseline = opening_balances or {}
    if cutoff and baseline.get("cutoff") and _datetime(cutoff) != _datetime(baseline["cutoff"]):
        raise ValueError("期初余额文件与请求的基准时间不一致")
    start = _datetime(cutoff or baseline.get("cutoff"))
    if (cutoff or baseline.get("cutoff")) and start is None:
        raise ValueError("无效的资金追溯基准时间")
    review = account_review or {}
    excluded = set(DEFAULT_EXCLUDED_ACCOUNT_TYPES if excluded_account_types is None else excluded_account_types)
    allowed = {normalize_currency(value) for value in currencies or []}
    rows, skipped, issues = [], defaultdict(int), []
    aliases: dict[str, set[str]] = defaultdict(set)
    seen = {}
    for sequence, transaction in enumerate(transactions):
        row, reason = _prepare(transaction, sequence, review.get("accounts", []), excluded, allowed)
        if row is None:
            skipped[reason] += 1
            continue
        aliases[row["original_account_identity"]].add(row["account_identity"])
        if row["id"] in seen:
            if digest(transaction) != seen[row["id"]]:
                raise ValueError("同一流水哈希对应多份不同内容，请先完成归一化去重")
            skipped["重复流水哈希"] += 1
            continue
        seen[row["id"]] = digest(transaction)
        if start and row["date_precision"] == "day" and row["timestamp"].date() == start.date() and start.time().isoformat() != "00:00:00":
            skipped["基准日缺少时分秒，无法确定先后"] += 1
            issues.append({"transaction_id": row["id"], "reason": "基准日流水只有日期，需人工确定是否已包含在期初余额中"})
            continue
        if start and row["timestamp"] <= start:
            skipped["已包含在基准余额的时段"] += 1
            continue
        rows.append(row)
    rows.sort(key=lambda item: (item["timestamp"], item["sequence"], item["id"]))
    opening, excluded_baselines = _opening_accounts(baseline, aliases, review.get("accounts", []), excluded, allowed, issues)
    transfers, pending, ordered = match_transfers(
        rows, window_days=int(transfer_window_days), fee_limit=fee_limit, review=review,
    )
    scenarios = {}
    for choice in dict.fromkeys(("proportional", "lifo", method)):
        scenarios[choice] = build_scenario(
            ordered, opening, transfers, pending, method=choice,
            cutoff=start.isoformat(sep=" ") if start else "未提供基准时间", tolerance=tolerance,
        )
    nodes = {}
    for scenario in scenarios.values():
        nodes.update(scenario.pop("nodes"))
    events = [nodes[row["id"]] for row in rows if row["amount_cents"] >= minimum]
    events.sort(key=lambda item: (-cents(item["amount"]), item["datetime"], item["id"]))
    chains, display_links = build_chains(nodes, events, scenarios["lifo"], pending, chain_min_share)
    for row in rows:
        nodes[row["id"]]["scenario_analysis"] = {
            choice: scenario["analysis"][row["id"]] for choice, scenario in scenarios.items()
        }
    return {
        "schema_version": 2,
        "methodology": "从基准余额连续记账；本人互转连接双方流水，账户内分别按比例和最近入账优先分配。所有小额支出均参与，资金来源没有年限截断。",
        "settings": {
            "threshold": money(minimum), "cutoff": start.isoformat(sep=" ") if start else None,
            "allocation_method": method, "methods": list(scenarios),
            "chain_min_share": str(chain_min_share),
            "transfer_window_days": int(transfer_window_days), "transfer_fee_limit": money(fee_limit),
            "balance_tolerance": money(tolerance), "currencies": sorted(allowed),
            "excluded_account_types": sorted(excluded), "legacy_lookback_ignored": lookback_days is not None,
        },
        "summary": {
            "input_transactions": len(transactions), "eligible_transactions": len(rows),
            "large_events": len(events), "allocation_edges": len(scenarios[method]["edges"]),
            "chains": len(chains), "display_candidate_links": len(display_links),
            "confirmed_transfers": len(transfers), "pending_transfers": len(pending),
            "accounts_missing_baseline": sum(a["opening_status"] == "missing" for a in scenarios[method]["accounts"]),
            "balance_mismatches": scenarios[method]["summary"]["balance_mismatches"],
            "skipped": dict(sorted(skipped.items())),
        },
        "nodes": nodes, "events": events, "scenarios": scenarios,
        "chains": chains, "display_candidate_links": display_links,
        "transfers": transfers, "pending_transfers": pending, "issues": issues,
        "excluded_baselines": excluded_baselines,
    }


def _prepare(transaction: dict[str, Any], sequence: int, profiles: list[dict], excluded: set, allowed: set) -> tuple[dict | None, str]:
    direction = str(transaction.get("direction") or "")
    if direction not in {"inflow", "outflow"}:
        return None, "方向未知"
    amount = cents(transaction.get("amount"))
    if amount is None or amount <= 0:
        return None, "金额无效"
    date_text = str(transaction.get("transaction_time") or transaction.get("posting_date") or "")
    timestamp = _datetime(date_text)
    if timestamp is None:
        return None, "日期无效"
    currency = normalize_currency(transaction.get("currency"))
    if allowed and currency not in allowed:
        return None, "币种不在范围"
    account_type = _account_type(transaction)
    if account_type in excluded:
        return None, f"排除{account_type}"
    bank = str(transaction.get("bank_key") or "unknown")
    if bank in {"alipay", "wechat"}:
        return None, "排除支付账户"
    tail = str(transaction.get("account_tail") or "").strip()
    original = str(transaction.get("account_key") or f"{bank}:{tail or 'unknown'}")
    identity, profile = _resolve_account(original, transaction, profiles)
    warnings = list(transaction.get("warnings", []))
    if original.endswith(":unknown") and not profile:
        warnings.append("本方账号未登记：按来源文件分组，跨文件合并需人工指定")
    numbers = set(profile.get("account_numbers", []))
    numbers.update(re.findall(r"(?<!\d)\d{12,22}(?!\d)", str(transaction.get("account_full_name") or "")))
    if account_digits(transaction.get("account_number")):
        numbers.add(account_digits(transaction["account_number"]))
    tx_id = str(transaction.get("flow_hash_sha256") or transaction.get("transaction_id") or transaction.get("transaction_hash_sha256") or digest(transaction))
    return {
        "id": tx_id, "sequence": sequence, "timestamp": timestamp, "datetime": timestamp.isoformat(sep=" "),
        "date_precision": "day" if len(date_text.strip()) <= 10 else "second", "direction": direction,
        "amount_cents": amount, "currency": currency, "bank_key": bank,
        "account_identity": identity, "original_account_identity": original, "account_tail": tail or "—",
        "account_type": account_type, "institution": str(transaction.get("bank_name") or bank),
        "party": str(transaction.get("counterparty") or transaction.get("merchant") or "—"),
        "summary": str(transaction.get("summary") or "—"), "balance": str(transaction.get("balance") if transaction.get("balance") is not None else ""),
        "channel": str(transaction.get("channel") or ""), "warnings": list(dict.fromkeys(warnings)),
        "counterparty_account": str(transaction.get("counterparty_account") or ""),
        "transaction_reference": str(transaction.get("transaction_reference") or ""),
        "own_numbers": sorted(numbers), "holder_names": profile.get("holder_names", []),
        "source_records": transaction.get("source_records", []),
        "flow_hash_sha256": str(transaction.get("flow_hash_sha256") or ""),
        "record_fingerprint_sha256": str(transaction.get("record_fingerprint_sha256") or ""),
    }, ""


def _resolve_account(original: str, transaction: dict, profiles: list[dict]) -> tuple[str, dict]:
    sources = transaction.get("source_records", [])
    source_names = {str(source.get("source_file") or "").replace("\\", "/") for source in sources}
    matched = [
        profile for profile in profiles
        if original in profile.get("aliases", [])
        or original == profile.get("account_id")
        or any(str(path).replace("\\", "/") in source_names for path in profile.get("source_files", []))
    ]
    if len(matched) > 1:
        raise ValueError("账户登记规则冲突：同一来源对应多个本人账户")
    if matched:
        if not matched[0].get("account_id"):
            raise ValueError("账户登记缺少 account_id")
        return str(matched[0]["account_id"]), matched[0]
    if original.endswith(":unknown"):
        tokens = sorted({str(source.get("source_file_sha256") or source.get("source_file") or "") for source in sources} - {""})
        return f"{original}:source:{digest(tokens or transaction.get('transaction_id') or transaction)}", {}
    return original, {}


def _opening_accounts(baseline: dict, aliases: dict, profiles: list, excluded: set, allowed: set, issues: list) -> tuple[dict, list]:
    opening, excluded_items = {}, []
    for item in baseline.get("accounts", []):
        currency = normalize_currency(item.get("currency"))
        if item.get("card_type") in excluded or (allowed and currency not in allowed):
            excluded_items.append(item)
            continue
        if item.get("balance_basis") == "january_email_statement_snapshot":
            excluded_items.append(item)
            continue
        original = str(item.get("account_identity") or "")
        choices = aliases.get(original, set())
        if len(choices) > 1:
            issues.append({"account_identity": original, "reason": "基准余额对应多个来源账户，不能自动分配"})
            continue
        if choices:
            identity = next(iter(choices))
        else:
            profile = next((profile for profile in profiles if original in profile.get("aliases", [])), None)
            identity = str(profile["account_id"]) if profile else original
        key = (identity, currency)
        if key in opening:
            raise ValueError("同一账户币种存在多个基准余额，请先核对账户登记")
        opening[key] = item
    return opening, excluded_items


def _datetime(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).strip()[:19])
    except (ValueError, TypeError):
        return None


def _account_type(transaction: dict[str, Any]) -> str:
    if transaction.get("card_type"):
        return str(transaction["card_type"])
    bank = transaction.get("bank_key")
    if bank in {"bocom", "ccb", "ceb"}:
        return "借记卡"
    if bank in {"alipay", "wechat"}:
        return "支付账户"
    searchable = str(transaction.get("account_full_name", "")) + str(transaction.get("raw_record", {})) + str(transaction.get("source_records", []))
    for label in ("贷记卡", "信用卡", "借记卡"):
        if label in searchable:
            return label
    digits = "".join(ch for ch in str(transaction.get("account_full_name") or "") if ch.isdigit())
    if len(digits) in {15, 16} or bank == "cmb":
        return "信用卡"
    return "借记卡" if len(digits) >= 18 else "未识别账户"


def _amount_setting(value: Any, label: str, *, positive: bool = False) -> int:
    amount = cents(value)
    if amount is None or amount < 0 or (positive and amount == 0):
        raise ValueError(f"{label}必须是有效的{'正数' if positive else '非负数'}，最多两位小数")
    return amount
