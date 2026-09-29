from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from flows.modules.bank_transaction_schema import normalize_currency


CREDIT_CARD_TYPE = "信用卡"
POSITIVE_CARD_TYPE = "贷记卡"
PAYMENT_KEYS = {"alipay", "wechat"}


def build_bank_opening_balances(
    transactions: list[dict[str, Any]],
    *,
    cutoff: str = "2016-01-01 10:00:00",
    statement_balances: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """计算每个银行账户在指定时点的余额基准。

    借记账户的余额字段被视为该笔交易完成后的余额。信用卡直接采用
    基准年份一月邮件的“应还款额”结算快照，不用交易流水反推。
    """
    cutoff_time = _parse_required_datetime(cutoff, "余额基准时间")
    statement_balances = statement_balances or []
    credit_accounts_by_bank: dict[str, set[str]] = defaultdict(set)
    for observation in statement_balances:
        bank_key = str(observation.get("bank_key") or "")
        account_tail = str(observation.get("account_tail") or "").strip()
        if bank_key and account_tail:
            credit_accounts_by_bank[bank_key].add(account_tail)
    for transaction in transactions:
        bank_key = str(transaction.get("bank_key") or "")
        account_tail = str(transaction.get("credit_account_tail") or "").strip()
        if bank_key and account_tail:
            credit_accounts_by_bank[bank_key].add(account_tail)

    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    icbc_transaction_currencies: set[str] = set()
    for sequence, transaction in enumerate(transactions):
        if str(transaction.get("bank_key") or "") in PAYMENT_KEYS:
            continue
        if str(transaction.get("bank_key") or "") == "icbc" and _card_type(transaction) == CREDIT_CARD_TYPE:
            icbc_transaction_currencies.add(normalize_currency(transaction.get("currency")))
            continue
        prepared = _prepare_transaction(
            transaction,
            sequence,
            credit_accounts_by_bank=credit_accounts_by_bank,
        )
        if prepared is None:
            continue
        key = (
            prepared["account_identity"],
            prepared["card_type"],
            prepared["currency"],
        )
        groups[key].append(prepared)

    observation_groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for sequence, observation in enumerate(statement_balances):
        prepared = _prepare_statement_balance(observation, sequence)
        if prepared is None:
            continue
        key = (
            prepared["account_identity"],
            prepared["card_type"],
            prepared["currency"],
        )
        observation_groups[key].append(prepared)

    icbc_statement_currencies = {
        item["currency"]
        for observations in observation_groups.values()
        for item in observations
        if item["bank_key"] == "icbc"
        and item["email_date"].year == cutoff_time.year
        and item["email_date"].month == 1
    }
    all_keys = set(groups) | set(observation_groups)
    ignored_icbc_currencies = sorted(
        (
            icbc_transaction_currencies
            | {
                currency
                for account_identity, card_type, currency in all_keys
                if account_identity == "icbc:credit:monthly_statement"
                and card_type == CREDIT_CARD_TYPE
            }
        )
        - icbc_statement_currencies
    )
    accounts = [
        _calculate_account_balance(
            groups.get(key, []),
            cutoff_time,
            statement_observations=observation_groups.get(key, []),
        )
        for key in sorted(all_keys)
        if not (
            key[0] == "icbc:credit:monthly_statement"
            and key[1] == CREDIT_CARD_TYPE
            and key[2] not in icbc_statement_currencies
        )
    ]
    missing_items = [item for item in accounts if item["status"] == "missing"]
    available = [item for item in accounts if item["status"] != "missing"]
    institution_totals = _institution_totals(accounts)
    return {
        "cutoff": cutoff_time.isoformat(sep=" "),
        "sign_convention": {
            CREDIT_CARD_TYPE: "邮件应还款额保存为负债负数；负应还款额另存为可用/溢缴余额，不计作欠款",
            POSITIVE_CARD_TYPE: "余额统一保存为正数",
            "其他卡片": "保留账单计算结果的正负号",
        },
        "methodology": (
            "借记账户采用流水余额锚点。信用卡直接采用基准年份一月邮件的"
            "“应还款额”结算快照，不叠加或扣回交易流水；邮件账单日期"
            "与请求的基准时点分别记录。"
        ),
        "summary": {
            "accounts_total": len(accounts),
            "accounts_available": len(available),
            "accounts_missing": len(missing_items),
            "institutions_total": len({item["bank_key"] for item in accounts}),
        },
        "institution_totals": institution_totals,
        "icbc_credit_statement_currencies": sorted(icbc_statement_currencies),
        "icbc_credit_ignored_currencies": ignored_icbc_currencies,
        "accounts": accounts,
        "missing_items": missing_items,
    }


def _calculate_account_balance(
    rows: list[dict[str, Any]],
    cutoff: datetime,
    *,
    statement_observations: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    statement_observations = statement_observations or []
    ordered = sorted(rows, key=lambda item: (item["timestamp"], item["sequence"], item["id"]))
    ordered_observations = sorted(
        statement_observations,
        key=lambda item: (item["timestamp"], item["sequence"], item["id"]),
    )
    identity = (ordered or ordered_observations)[0]
    if identity["card_type"] == CREDIT_CARD_TYPE:
        observations = ordered_observations
    else:
        observations = [item for item in ordered if item["balance"] is not None]
    if not observations:
        base = _base_result(identity, cutoff)
        if identity["card_type"] == CREDIT_CARD_TYPE:
            return _missing(base, "信用卡没有可用的月度邮件应还款额；PDF 流水余额不作为欠款")
        return _missing(base, "没有可用的账单余额字段")

    if identity["card_type"] == CREDIT_CARD_TYPE:
        january_statements = [
            item
            for item in observations
            if item["email_date"].year == cutoff.year
            and item["email_date"].month == 1
        ]
        if not january_statements:
            return _missing(
                _base_result(identity, cutoff),
                "基准年份一月没有可用的信用卡月度邮件账单",
            )
        anchor = max(january_statements, key=lambda item: (item["email_date"], item["id"]))
        base = _base_result(anchor, cutoff)
        return _available(
            base,
            anchor["balance"],
            "january_email_statement_snapshot",
            "采用一月邮件账单快照；账单日期与基准时点不同，不代表该时点实时余额",
            anchor,
            [],
        )

    base = _base_result(identity, cutoff)
    before = [item for item in observations if item["timestamp"] <= cutoff]
    if before:
        anchor = before[-1]
        interval = [
            item
            for item in ordered
            if _after_anchor(item, anchor) and item["timestamp"] <= cutoff
        ]
        invalid = [item for item in interval if item["signed_amount"] is None]
        if invalid:
            return _missing(base, "余额锚点至基准时点之间存在金额或方向不完整的流水", invalid)
        calculated = anchor["balance"] + sum(
            (item["signed_amount"] for item in interval),
            Decimal("0"),
        )
        if anchor["timestamp"] == cutoff and not interval:
            method = "observed_at_cutoff"
            assumption = "无"
        else:
            method = "calculated_forward_from_latest_balance"
            assumption = "余额锚点之后至基准时点的流水记录完整"
        return _available(base, calculated, method, assumption, anchor, interval)

    anchor = observations[0]
    interval = [
        item
        for item in ordered
        if cutoff < item["timestamp"]
        and (
            item["timestamp"] < anchor["timestamp"]
            or (
                item["timestamp"] == anchor["timestamp"]
                and item["sequence"] <= anchor["sequence"]
            )
        )
    ]
    invalid = [item for item in interval if item["signed_amount"] is None]
    if invalid:
        return _missing(base, "基准时点至最早余额锚点之间存在金额或方向不完整的流水", invalid)
    calculated = anchor["balance"] - sum(
        (item["signed_amount"] for item in interval),
        Decimal("0"),
    )
    return _available(
        base,
        calculated,
        "calculated_backward_from_earliest_balance",
        "基准时点至余额锚点的银行对账单覆盖完整，且区间内没有遗漏流水",
        anchor,
        interval,
    )


def _prepare_transaction(
    transaction: dict[str, Any],
    sequence: int,
    *,
    credit_accounts_by_bank: dict[str, set[str]],
) -> dict[str, Any] | None:
    timestamp = _transaction_datetime(transaction)
    if timestamp is None:
        return None
    bank_key = str(transaction.get("bank_key") or "unknown")
    account_tail = str(transaction.get("account_tail") or "").strip()
    account_key = str(transaction.get("account_key") or "").strip()
    if not account_key:
        account_key = f"{bank_key}:{account_tail or 'unknown'}"
    card_type = _card_type(transaction)
    if card_type == CREDIT_CARD_TYPE:
        credit_tail = str(transaction.get("credit_account_tail") or "").strip()
        known_accounts = credit_accounts_by_bank.get(bank_key, set())
        if not credit_tail and len(known_accounts) == 1:
            credit_tail = next(iter(known_accounts))
        if credit_tail:
            account_tail = credit_tail
        account_key = (
            "icbc:credit:monthly_statement"
            if bank_key == "icbc"
            else f"{bank_key}:credit:{credit_tail or account_tail or 'unknown'}"
        )
    return {
        "id": str(
            transaction.get("flow_hash_sha256")
            or transaction.get("transaction_id")
            or transaction.get("transaction_hash_sha256")
            or _fallback_id(transaction)
        ),
        "sequence": sequence,
        "timestamp": timestamp,
        "bank_key": bank_key,
        "bank_name": str(transaction.get("bank_name") or bank_key),
        "account_identity": account_key,
        "account_tail": account_tail or "—",
        "card_type": card_type,
        "currency": normalize_currency(transaction.get("currency")),
        "balance": _decimal(transaction.get("balance")),
        "signed_amount": _signed_amount(transaction),
        "source_records": transaction.get("source_records", []),
    }


def _prepare_statement_balance(
    observation: dict[str, Any],
    sequence: int,
) -> dict[str, Any] | None:
    statement_date = _date(observation.get("statement_date") or observation.get("period_end"))
    if statement_date is None:
        return None
    email_date = _date(observation.get("email_date")) or statement_date
    try:
        timestamp = datetime.fromisoformat(
            str(observation.get("period_end") or statement_date.isoformat())
        ).replace(hour=23, minute=59, second=59)
    except ValueError:
        return None
    balance = _decimal(observation.get("net_balance"))
    if balance is None:
        return None
    bank_key = str(observation.get("bank_key") or "unknown")
    account_tail = str(observation.get("account_tail") or "").strip() or "—"
    period_start = _date(observation.get("period_start"))
    period_end = _date(observation.get("period_end"))
    if (observation.get("period_start") and period_start is None) or (
        observation.get("period_end") and period_end is None
    ):
        return None
    if (period_start is None) != (period_end is None):
        return None
    if period_start and (period_start > period_end or period_end != timestamp.date()):
        return None
    return {
        "id": str(
            observation.get("statement_balance_sha256")
            or _fallback_id(observation)
        ),
        "sequence": sequence,
        "timestamp": timestamp,
        "statement_date": statement_date,
        "email_date": email_date,
        "bank_key": bank_key,
        "bank_name": str(observation.get("bank_name") or bank_key),
        "account_identity": str(
            observation.get("account_identity")
            or (
                "icbc:credit:monthly_statement"
                if bank_key == "icbc"
                else f"{bank_key}:credit:{account_tail}"
            )
        ),
        "account_tail": account_tail,
        "card_type": CREDIT_CARD_TYPE,
        "currency": normalize_currency(observation.get("currency")),
        "balance": balance,
        "signed_amount": None,
        "source_records": observation.get("source_records", []),
        "anchor_type": "email_statement_amount_due",
        "amount_due": str(observation.get("amount_due") or ""),
        "credit_balance": _decimal(observation.get("credit_balance")) or Decimal("0"),
        "period_start": period_start,
        "period_end": period_end,
    }


def _base_result(identity: dict[str, Any], cutoff: datetime) -> dict[str, Any]:
    return {
        "baseline_record_sha256": "",
        "bank_key": identity["bank_key"],
        "bank_name": identity["bank_name"],
        "account_identity": identity["account_identity"],
        "account_tail": identity["account_tail"],
        "card_type": identity["card_type"],
        "currency": identity["currency"],
        "cutoff": cutoff.isoformat(sep=" "),
        "status": "",
        "balance": None,
        "credit_balance": "0.00",
        "calculated_balance_before_sign_rule": None,
        "method": "",
        "assumption": "",
        "anchor": None,
        "transactions_applied": 0,
        "applied_transaction_ids": [],
        "warnings": [],
    }


def _available(
    base: dict[str, Any],
    calculated: Decimal,
    method: str,
    assumption: str,
    anchor: dict[str, Any],
    interval: list[dict[str, Any]],
) -> dict[str, Any]:
    if base["card_type"] == CREDIT_CARD_TYPE:
        normalized = min(calculated, Decimal("0"))
        credit_balance = max(calculated, Decimal("0"))
        base["balance_observed_at"] = anchor["statement_date"].isoformat()
        base["balance_basis"] = "january_email_statement_snapshot"
    else:
        normalized = _apply_card_sign(calculated, base["card_type"])
        credit_balance = Decimal("0")
    base.update(
        {
            "status": "available",
            "balance": _money(normalized),
            "credit_balance": _money(credit_balance),
            "calculated_balance_before_sign_rule": _money(calculated),
            "method": method,
            "assumption": assumption,
            "anchor": _anchor_evidence(anchor),
            "transactions_applied": len(interval),
            "applied_transaction_ids": [item["id"] for item in interval],
        }
    )
    if method == "calculated_backward_from_earliest_balance":
        base["warnings"].append("该余额为反推值，需确认对账单从基准时点起覆盖完整")
    if method == "january_email_statement_snapshot":
        base["warnings"].append("信用卡余额采用一月邮件账单快照，不是基准时点实时余额")
    base["baseline_record_sha256"] = _baseline_hash(base)
    return base


def _missing(
    base: dict[str, Any],
    reason: str,
    invalid: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    base.update(
        {
            "status": "missing",
            "method": "unavailable",
            "assumption": "不进行猜测或填零",
            "warnings": [reason],
            "invalid_transaction_ids": [item["id"] for item in (invalid or [])],
        }
    )
    base["baseline_record_sha256"] = _baseline_hash(base)
    return base


def _institution_totals(accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for account in accounts:
        grouped[
            (
                account["bank_key"],
                account["bank_name"],
                account["card_type"],
                account["currency"],
            )
        ].append(account)
    totals = []
    for (bank_key, bank_name, card_type, currency), rows in sorted(grouped.items()):
        available = [row for row in rows if row["status"] == "available"]
        value = sum((Decimal(row["balance"]) for row in available), Decimal("0"))
        credit_balance = sum(
            (Decimal(row.get("credit_balance", "0")) for row in available),
            Decimal("0"),
        )
        totals.append(
            {
                "bank_key": bank_key,
                "bank_name": bank_name,
                "card_type": card_type,
                "currency": currency,
                "balance": _money(value) if available else None,
                "credit_balance": _money(credit_balance) if available else None,
                "accounts_total": len(rows),
                "accounts_available": len(available),
                "accounts_missing": len(rows) - len(available),
                "is_complete": len(available) == len(rows),
            }
        )
    return totals


def _anchor_evidence(anchor: dict[str, Any]) -> dict[str, Any]:
    evidence = {
        "transaction_id": anchor["id"],
        "transaction_time": anchor["timestamp"].isoformat(sep=" "),
        "statement_balance": _money(anchor["balance"]),
        "source_locations": [_source_location(item) for item in anchor["source_records"]],
    }
    if anchor.get("anchor_type"):
        evidence.update(
            {
                "anchor_type": anchor["anchor_type"],
                "statement_date": anchor["statement_date"].isoformat(),
                "email_date": anchor["email_date"].isoformat(),
                "amount_due": anchor.get("amount_due", ""),
                "credit_balance": _money(anchor.get("credit_balance", Decimal("0"))),
                "period_start": anchor["period_start"].isoformat() if anchor.get("period_start") else "",
                "period_end": anchor["period_end"].isoformat() if anchor.get("period_end") else "",
            }
        )
    return evidence


def _source_location(source: dict[str, Any]) -> dict[str, Any]:
    return {
        key: source.get(key)
        for key in (
            "source_file",
            "body_text_file",
            "email_source_file",
            "sheet",
            "row",
            "page",
            "page_number",
            "candidate_index",
            "source_file_sha256",
            "source_record_sha256",
        )
        if source.get(key) not in {None, ""}
    }


def _after_anchor(item: dict[str, Any], anchor: dict[str, Any]) -> bool:
    return item["timestamp"] > anchor["timestamp"] or (
        item["timestamp"] == anchor["timestamp"]
        and item["sequence"] > anchor["sequence"]
    )


def _transaction_datetime(transaction: dict[str, Any]) -> datetime | None:
    for field in ("transaction_time", "posting_date"):
        value = str(transaction.get(field) or "").strip()
        if not value:
            continue
        try:
            return datetime.fromisoformat(value[:19])
        except ValueError:
            continue
    return None


def _signed_amount(transaction: dict[str, Any]) -> Decimal | None:
    amount = _decimal(transaction.get("amount"))
    direction = str(transaction.get("direction") or "")
    if amount is None or direction not in {"inflow", "outflow"}:
        return None
    return abs(amount) if direction == "inflow" else -abs(amount)


def _card_type(transaction: dict[str, Any]) -> str:
    explicit = str(transaction.get("card_type") or "").strip()
    if explicit:
        return explicit
    bank_key = str(transaction.get("bank_key") or "")
    if bank_key in {"bocom", "ccb", "ceb"}:
        return "借记卡"
    searchable = json.dumps(
        {
            "account": transaction.get("account_full_name", ""),
            "raw": transaction.get("raw_record", {}),
            "sources": transaction.get("source_records", []),
        },
        ensure_ascii=False,
    )
    for label in (CREDIT_CARD_TYPE, POSITIVE_CARD_TYPE, "借记卡"):
        if label in searchable:
            return label
    if bank_key == "cmb":
        return CREDIT_CARD_TYPE
    return "未识别卡片"


def _apply_card_sign(balance: Decimal, card_type: str) -> Decimal:
    if card_type == CREDIT_CARD_TYPE:
        return -abs(balance)
    if card_type == POSITIVE_CARD_TYPE:
        return abs(balance)
    return balance


def _parse_required_datetime(value: str, label: str) -> datetime:
    try:
        return datetime.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise ValueError(f"{label}必须是 ISO 日期时间") from exc


def _decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    try:
        result = Decimal(text)
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        return None


def _money(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")), "f")


def _fallback_id(transaction: dict[str, Any]) -> str:
    raw = json.dumps(transaction, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _baseline_hash(record: dict[str, Any]) -> str:
    payload = {
        key: value
        for key, value in record.items()
        if key != "baseline_record_sha256"
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
