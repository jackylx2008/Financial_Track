"""Read-only bank account balances at the end of a selected local date."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from flows.modules.bank_transaction_schema import normalize_currency


def load_bank_balance_snapshot(
    path: Path, selected_date: str, account_rules: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Select the last entry per bank/account/currency, retaining missing balances."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", selected_date):
        raise ValueError("请输入有效日期，格式为 YYYY-MM-DD")
    try:
        day = date.fromisoformat(selected_date)
    except ValueError as exc:
        raise ValueError("请输入有效日期，格式为 YYYY-MM-DD") from exc
    rules = _validate_rules(account_rules)
    latest: dict[tuple[str, str, str], tuple[datetime, dict[str, Any]]] = {}
    invalid_dates = 0
    with path.open(encoding="utf-8-sig") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError as exc:
                raise ValueError(f"银行归一化数据第 {line_number} 行不是有效 JSON") from exc
            if not isinstance(entry, dict):
                raise ValueError(f"银行归一化数据第 {line_number} 行不是对象")
            bank = str(entry.get("bank_key") or entry.get("bank_name") or "未知银行")
            if bank in {"alipay", "wechat"}:
                continue
            value = str(entry.get("transaction_time") or entry.get("posting_date") or "")
            try:
                timestamp = datetime.fromisoformat(value)
                if timestamp.tzinfo is not None:
                    timestamp = timestamp.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)
            except ValueError:
                invalid_dates += 1
                continue
            if timestamp.date() > day:
                continue
            account = str(entry.get("account_key") or entry.get("account_tail") or "未知账户")
            currency = normalize_currency(entry.get("currency") or "CNY")
            key = (bank, account, currency)
            if key not in latest or timestamp >= latest[key][0]:
                latest[key] = (timestamp, entry)
    rows = []
    totals: dict[str, Decimal] = defaultdict(Decimal)
    missing: dict[str, int] = defaultdict(int)
    for (bank, account, currency), (timestamp, entry) in sorted(latest.items()):
        tail = str(entry.get("account_tail") or account.rsplit(":", 1)[-1]).strip()
        if any(
            rule["bank_key"] == bank and rule["account_tail"] == tail
            and (rule.get("include_in_total") is False
                 or ("currencies" in rule and currency not in rule["currencies"]))
            for rule in rules
        ):
            continue
        try:
            balance = Decimal(str(entry.get("balance", "")).replace(",", "").strip())
            if not balance.is_finite():
                balance = None
        except InvalidOperation:
            balance = None
        totals[currency] += balance if balance is not None else Decimal(0)
        missing[currency] += int(balance is None)
        rows.append({
            "bank": str(entry.get("bank_name") or bank),
            "account": account,
            "account_tail": str(entry.get("account_tail") or ""),
            "currency": currency,
            "date": timestamp.isoformat(sep=" "),
            "balance": format(balance, "f") if balance is not None else None,
            "summary": str(entry.get("summary") or ""),
            "amount": str(entry.get("amount") or ""),
            "transaction_id": str(entry.get("transaction_id") or ""),
        })
    return {
        "date": day.isoformat(),
        "rows": rows,
        "invalid_date_count": invalid_dates,
        "totals": [{"currency": currency, "balance": format(total, "f"),
                    "missing_count": missing[currency]} for currency, total in sorted(totals.items())],
    }


def _validate_rules(value: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("余额账户规则 account_rules 必须是列表")
    rules = []
    for item in value:
        if not isinstance(item, dict) or not item.get("bank_key") or not item.get("account_tail"):
            raise ValueError("余额账户规则必须包含 bank_key 和 account_tail")
        if "include_in_total" in item and not isinstance(item["include_in_total"], bool):
            raise ValueError("余额账户规则 include_in_total 必须是布尔值")
        rule = {**item, "bank_key": str(item["bank_key"]), "account_tail": str(item["account_tail"])}
        if "currencies" in rule:
            if not isinstance(rule["currencies"], list) or not all(isinstance(c, str) and c.strip() for c in rule["currencies"]):
                raise ValueError("余额账户规则 currencies 必须是币种列表")
            rule["currencies"] = [normalize_currency(c) for c in rule["currencies"]]
        rules.append(rule)
    return rules
