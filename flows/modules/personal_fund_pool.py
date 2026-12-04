from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from flows.modules.bank_transaction_full_review_html import (
    _mark_credit_card_refund_pairs,
    _review_row,
)


POOL_START_DATE = date(2015, 1, 1)
PAYMENT_ACCOUNT_KEYS = {"alipay", "wechat"}


def build_personal_fund_pool(
    transactions: list[dict[str, Any]],
    *,
    start_date: date = POOL_START_DATE,
    as_of_date: date | None = None,
    credit_card_refund_window_days: int = 31,
    partial_refund_max_difference: Decimal = Decimal("200"),
    partial_refund_max_difference_ratio: Decimal = Decimal("0.05"),
) -> dict[str, Any]:
    """Build the CNY pool from bank records, without attributing flows to sources."""
    transactions = [
        item for item in transactions
        if str(item.get("currency") or "CNY") == "CNY"
        and str(item.get("bank_key", "")) not in PAYMENT_ACCOUNT_KEYS
    ]
    rows = [_review_row(item) for item in transactions]
    _mark_credit_card_refund_pairs(
        rows,
        credit_card_refund_window_days,
        partial_refund_max_difference,
        partial_refund_max_difference_ratio,
    )
    by_id = {str(item.get("transaction_id", "")): item for item in transactions}
    internal_transfer_ids = _matched_internal_transfers(transactions)
    dated_rows = sorted(
        rows,
        key=lambda row: (_transaction_date(row) or date.max, _transaction_datetime(row), row["id"]),
    )

    initial_balances: dict[tuple[str, str], dict[str, Any]] = {}
    account_labels: dict[tuple[str, str], str] = {}
    for position, row in enumerate(dated_rows):
        transaction_date = _transaction_date(row)
        transaction = by_id.get(row["id"], {})
        currency = str(transaction.get("currency") or "CNY")
        account_key = str(transaction.get("account_key") or "unknown")
        account_labels.setdefault(
            (currency, account_key),
            _account_label(row),
        )
        if transaction_date is None or transaction_date < start_date:
            continue
        balance = _decimal(transaction.get("balance"))
        if balance is None:
            continue
        key = (currency, account_key)
        previous = initial_balances.get(key)
        # Keep the last start-day snapshot; otherwise use the first later valid balance.
        if previous is None or transaction_date == start_date:
            initial_balances[key] = {
                "balance": balance,
                "date": transaction_date,
                "position": position,
            }

    balances: dict[str, Decimal] = defaultdict(Decimal)
    accounts_by_currency: dict[str, set[str]] = defaultdict(set)
    for (currency, account_key), item in initial_balances.items():
        balances[currency] += item["balance"]
        accounts_by_currency[currency].add(account_key)

    months: dict[str, dict[str, Any]] = {}
    transactions_out: list[dict[str, Any]] = []
    for position, row in enumerate(dated_rows):
        transaction_date = _transaction_date(row)
        if transaction_date is None or transaction_date < start_date:
            continue
        transaction = by_id.get(row["id"], {})
        currency = str(transaction.get("currency") or "CNY")
        account_key = str(transaction.get("account_key") or "unknown")
        accounts_by_currency[currency].add(account_key)
        amount = _decimal(transaction.get("amount")) or Decimal(0)
        direction = str(transaction.get("direction") or "unknown")
        signed_amount = amount if direction == "inflow" else -amount if direction == "outflow" else Decimal(0)
        excluded_reason = ""
        if transaction_date == start_date:
            excluded_reason = "基准日余额已包含当日流水"
        elif (currency, account_key) in initial_balances and position <= initial_balances[(currency, account_key)]["position"]:
            excluded_reason = "起始余额已包含截至取值记录的流水"
        elif row.get("is_cancelled_refund"):
            excluded_reason = "等额退款对不计资金池流量"
        elif row["id"] in internal_transfer_ids:
            excluded_reason = "本人账户互转不计资金池流量"
        elif direction not in {"inflow", "outflow"}:
            excluded_reason = "收支方向未知"

        included_amount = Decimal(0) if excluded_reason else signed_amount
        month = transaction_date.strftime("%Y-%m")
        month_key = f"{currency}:{month}"
        summary = months.setdefault(
            month_key,
            {
                "month": month,
                "currency": currency,
                "opening_balance": balances[currency],
                "inflow": Decimal(0),
                "outflow": Decimal(0),
                "net_flow": Decimal(0),
                "closing_balance": balances[currency],
                "included_transactions": 0,
                "excluded_transactions": 0,
            },
        )
        if transaction_date > start_date and not excluded_reason:
            if signed_amount > 0:
                summary["inflow"] += signed_amount
            elif signed_amount < 0:
                summary["outflow"] += -signed_amount
            summary["net_flow"] += signed_amount
            balances[currency] += signed_amount
            summary["included_transactions"] += 1
        elif excluded_reason:
            summary["excluded_transactions"] += 1
        if transaction_date > start_date:
            summary["closing_balance"] = balances[currency]

        transactions_out.append(
            {
                "transaction_id": row["id"],
                "transaction_date": transaction_date.isoformat(),
                "month": month,
                "account_key": account_key,
                "account": _account_label(row),
                "summary": row["summary"],
                "currency": currency,
                "direction": direction,
                "amount": amount,
                "signed_amount": signed_amount,
                "pool_amount": included_amount,
                "pool_included": not bool(excluded_reason),
                "excluded_reason": excluded_reason,
                "pool_reason": excluded_reason or "按实际收支方向计入资金池",
                "is_credit_card": row["card_type"] in {"信用卡", "贷记卡"},
                "refund_pair_type": row.get("refund_pair_type", ""),
                "refund_pair_role": row.get("refund_pair_role", ""),
            }
        )

    currency_summaries = []
    report_date = as_of_date or date.today()
    currencies = sorted(set(balances) | set(accounts_by_currency))
    for currency in currencies:
        currency_start_balances = {
            account: item["balance"]
            for (item_currency, account), item in initial_balances.items()
            if item_currency == currency
        }
        currency_months = sorted(
            (item for item in months.values() if item["currency"] == currency),
            key=lambda item: item["month"],
        )
        daily_flows: dict[date, Decimal] = defaultdict(Decimal)
        for item in transactions_out:
            if item["currency"] != currency:
                continue
            transaction_date = date.fromisoformat(item["transaction_date"])
            if start_date < transaction_date <= report_date:
                daily_flows[transaction_date] += item["pool_amount"]
        daily_balances = []
        daily_balance = sum(
            (
                item["balance"]
                for (item_currency, _), item in initial_balances.items()
                if item_currency == currency
            ),
            Decimal(0),
        )
        current_date = start_date
        while current_date <= report_date:
            if current_date > start_date:
                daily_balance += daily_flows[current_date]
            daily_balances.append({"date": current_date.isoformat(), "balance": daily_balance})
            current_date += timedelta(days=1)
        currency_summaries.append(
            {
                "currency": currency,
                "initial_balance": sum(
                    (item["balance"] for (item_currency, _), item in initial_balances.items()
                     if item_currency == currency),
                    Decimal(0),
                ),
                "accounts_with_start_balance": len(
                    {account for item_currency, account in initial_balances if item_currency == currency}
                ),
                "accounts_without_start_balance": len(
                    accounts_by_currency[currency] - set(currency_start_balances)
                ),
                "start_balance_by_account": [
                    {
                        "account_key": account,
                        "account": account_labels.get((currency, account), account),
                        "balance": currency_start_balances.get(account, Decimal(0)),
                        "balance_found_on_start_date": (
                            (currency, account) in initial_balances
                            and initial_balances[(currency, account)]["date"] == start_date
                        ),
                        "balance_record_date": (
                            initial_balances[(currency, account)]["date"].isoformat()
                            if (currency, account) in initial_balances else None
                        ),
                    }
                    for account in sorted(accounts_by_currency[currency])
                ],
                "months": currency_months,
                "daily_balances": daily_balances,
                "as_of_date": report_date.isoformat(),
                "closing_balance": balances[currency],
            }
        )

    return {
        "start_date": start_date.isoformat(),
        "transactions": transactions_out,
        "currencies": currency_summaries,
    }


def _transaction_date(row: dict[str, Any]) -> date | None:
    value = str(row.get("transaction_time") or row.get("posting_date") or "")
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _account_label(row: dict[str, Any]) -> str:
    institution = str(row.get("institution") or row.get("bank_name") or "银行账户")
    account_tail = str(row.get("account_tail") or "—")
    if account_tail != "—":
        return f"{institution} · {account_tail}"
    return institution


def _transaction_datetime(row: dict[str, Any]) -> datetime:
    for field in ("transaction_time", "posting_date"):
        value = str(row.get(field) or "")
        try:
            return datetime.fromisoformat(value[:19])
        except ValueError:
            continue
    return datetime.min


def _decimal(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        result = Decimal(str(value).replace(",", ""))
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


def _matched_internal_transfers(transactions: list[dict[str, Any]]) -> set[str]:
    """Remove uniquely paired reciprocal transfers between known accounts."""
    outgoing = [item for item in transactions if item.get("direction") == "outflow"]
    incoming = [item for item in transactions if item.get("direction") == "inflow"]
    candidates: dict[str, list[str]] = defaultdict(list)
    reverse_candidates: dict[str, list[str]] = defaultdict(list)
    for debit in outgoing:
        debit_id = str(debit.get("transaction_id", ""))
        debit_account = str(debit.get("account_tail", ""))
        debit_counterparty = str(debit.get("counterparty_account", ""))
        debit_date = _record_date(debit)
        for credit in incoming:
            credit_id = str(credit.get("transaction_id", ""))
            if not debit_id or not credit_id or debit.get("account_key") == credit.get("account_key"):
                continue
            if debit.get("currency", "CNY") != credit.get("currency", "CNY"):
                continue
            credit_date = _record_date(credit)
            if debit_date is None or credit_date is None or abs((credit_date - debit_date).days) > 7:
                continue
            credit_tail = str(credit.get("account_tail", ""))
            credit_counterparty = str(credit.get("counterparty_account", ""))
            if not (_account_tokens_match(debit_counterparty, credit_tail)
                    and _account_tokens_match(credit_counterparty, debit_account)):
                continue
            candidates[debit_id].append(credit_id)
            reverse_candidates[credit_id].append(debit_id)
    paired: set[str] = set()
    for debit_id, credit_ids in candidates.items():
        if len(credit_ids) == 1 and len(reverse_candidates[credit_ids[0]]) == 1:
            paired.update((debit_id, credit_ids[0]))
    return paired


def _record_date(transaction: dict[str, Any]) -> date | None:
    value = str(transaction.get("transaction_time") or transaction.get("posting_date") or "")
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _account_tokens_match(left: str, right: str) -> bool:
    left_digits = "".join(character for character in left if character.isdigit())
    right_digits = "".join(character for character in right if character.isdigit())
    if len(left_digits) < 4 or len(right_digits) < 4:
        return False
    return left_digits[-4:] == right_digits[-4:]
