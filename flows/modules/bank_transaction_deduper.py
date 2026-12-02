from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from typing import Any

from flows.modules.bank_transaction_schema import normalize_text_key, stable_transaction_id
from flows.modules.icbc_source_review import ICBC_SOURCE_REVIEW_WARNING, icbc_source_kinds, icbc_source_review


ICBC_UNSPECIFIED_CURRENCIES = frozenset({"其它", "其他", "OTHER", "OTH"})
ICBC_CSV_PRIMARY_FIELDS = (
    "transaction_time", "posting_date", "direction", "amount", "signed_amount", "currency",
    "merchant", "counterparty", "counterparty_account", "summary", "balance", "channel", "transaction_reference",
)


def dedupe_transactions(transactions: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
    duplicate_count = 0
    shared_credit_card_duplicates = 0
    balance_distinct_records_preserved = 0
    for transaction in transactions:
        key = _dedupe_key(transaction)
        bucket = by_key[key]
        match_index = next(
            (
                index
                for index, existing in enumerate(bucket)
                if not _balances_are_distinct(existing, transaction)
            ),
            None,
        )
        if match_index is not None:
            duplicate_count += 1
            if key.startswith("icbc_credit_line|") and (
                bucket[match_index].get("account_tail") != transaction.get("account_tail")
            ):
                shared_credit_card_duplicates += 1
            bucket[match_index] = _merge_transactions(bucket[match_index], transaction)
        else:
            if bucket:
                balance_distinct_records_preserved += 1
            bucket.append(transaction)
    deduped = [transaction for bucket in by_key.values() for transaction in bucket]
    statement_matches = 0
    cross_source_repayments = 0
    while True:
        deduped, round_matches, round_repayments = _merge_cross_source_icbc_statements(deduped)
        statement_matches += round_matches
        cross_source_repayments += round_repayments
        if round_matches == 0:
            break
    duplicate_count += statement_matches
    deduped, _csv_pdf_merge_count = _merge_icbc_csv_pdf_sources(deduped)
    csv_pdf_enriched = sum(
        1
        for transaction in deduped
        if transaction.get("bank_key") == "icbc"
        and icbc_source_kinds(transaction) == {"csv", "pdf"}
    )
    for transaction in deduped:
        review = icbc_source_review(transaction)
        if review:
            transaction.update(review)
            transaction["warnings"] = [
                warning for warning in transaction.get("warnings", []) if warning != ICBC_SOURCE_REVIEW_WARNING
            ]
            if review["source_review_required"]:
                transaction["warnings"].append(ICBC_SOURCE_REVIEW_WARNING)
        transaction["transaction_id"] = stable_transaction_id(transaction)
    deduped.sort(key=lambda item: (item.get("transaction_time", ""), item.get("bank_key", ""), item.get("amount", "")))
    return deduped, {
        "duplicates_merged": duplicate_count,
        "shared_credit_card_duplicates_merged": shared_credit_card_duplicates,
        "balance_distinct_records_preserved": balance_distinct_records_preserved,
        "icbc_statement_transactions_matched": statement_matches,
        "icbc_csv_pdf_enriched": csv_pdf_enriched,
        "icbc_source_review_required": sum(bool(item.get("source_review_required")) for item in deduped),
        "cross_source_credit_card_repayments_merged": cross_source_repayments,
        "dedupe_keys": len(deduped),
    }


def _balances_are_distinct(first: dict[str, Any], second: dict[str, Any]) -> bool:
    first_balance = str(first.get("balance") or "").strip()
    second_balance = str(second.get("balance") or "").strip()
    if not first_balance or not second_balance:
        return False
    try:
        return Decimal(first_balance.replace(",", "")) != Decimal(second_balance.replace(",", ""))
    except InvalidOperation:
        return normalize_text_key(first_balance) != normalize_text_key(second_balance)


def _merge_icbc_csv_pdf_sources(
    transactions: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    groups: dict[tuple[str, ...], dict[str, list[int]]] = defaultdict(lambda: {"csv": [], "pdf": []})
    for index, transaction in enumerate(transactions):
        if transaction.get("bank_key") != "icbc":
            continue
        source_kinds = icbc_source_kinds(transaction)
        if source_kinds == {"csv", "pdf"}:
            continue
        if not source_kinds:
            continue
        key = (
            str(transaction.get("transaction_time") or transaction.get("posting_date") or "")[:10],
            str(transaction.get("direction") or ""),
            _amount_key(transaction.get("amount")),
            str(transaction.get("currency") or "").upper(),
            str(transaction.get("account_tail") or ""),
        )
        if not all(key):
            continue
        groups[key]["csv" if "csv" in source_kinds else "pdf"].append(index)

    removed: set[int] = set()
    replacements: dict[int, dict[str, Any]] = {}
    matched = 0
    for group in groups.values():
        candidates = {
            csv_index: [
                pdf_index for pdf_index in group["pdf"]
                if not _balances_are_distinct(transactions[csv_index], transactions[pdf_index])
            ]
            for csv_index in group["csv"]
        }
        for csv_index, pdf_candidates in candidates.items():
            if len(pdf_candidates) != 1:
                continue
            pdf_index = pdf_candidates[0]
            if sum(pdf_index in values for values in candidates.values()) != 1:
                continue
            replacements[csv_index] = _merge_transactions(transactions[csv_index], transactions[pdf_index])
            removed.add(pdf_index)
            matched += 1
    return [replacements.get(index, item) for index, item in enumerate(transactions) if index not in removed], matched


def _amount_key(value: object) -> str:
    try:
        return format(Decimal(str(value).replace(",", "")).normalize(), "f")
    except (InvalidOperation, AttributeError):
        return ""


def _dedupe_key(transaction: dict[str, Any]) -> str:
    statement_row_key = _authoritative_statement_row_key(transaction)
    if statement_row_key:
        return statement_row_key
    email_statement_row_key = _icbc_email_statement_row_key(transaction)
    if email_statement_row_key:
        return email_statement_row_key
    credit_line_key = _icbc_credit_card_line_key(transaction)
    if credit_line_key:
        return credit_line_key
    reference = transaction.get("transaction_reference")
    if reference:
        return "|".join(["ref", transaction.get("bank_key", ""), transaction.get("account_key", ""), str(reference)])
    transaction_time = str(transaction.get("transaction_time", ""))
    date_key = transaction_time if len(transaction_time) > 10 else transaction_time[:10]
    date_key = date_key or str(transaction.get("posting_date", ""))
    party = normalize_text_key(transaction.get("counterparty") or transaction.get("merchant") or transaction.get("summary", ""))
    return "|".join(
        [
            "fallback",
            transaction.get("bank_key", ""),
            transaction.get("account_key", ""),
            date_key,
            transaction.get("direction", ""),
            transaction.get("amount", ""),
            party[:40],
        ]
    )


def _authoritative_statement_row_key(transaction: dict[str, Any]) -> str:
    """Treat each row in an official CEB Excel statement as one transaction."""
    if transaction.get("bank_key") != "ceb":
        return ""
    for source in transaction.get("source_records", []):
        if source.get("source_type") != "standalone_bank_xls" or not source.get("row"):
            continue
        return "|".join(
            [
                "authoritative_statement_row",
                "ceb",
                str(source.get("source_file", "")),
                str(source.get("sheet", "")),
                str(source.get("row", "")),
            ]
        )
    return ""


def _icbc_email_statement_row_key(transaction: dict[str, Any]) -> str:
    """Preserve the occurrence count of rows in an ICBC monthly statement."""
    if transaction.get("bank_key") != "icbc":
        return ""
    raw_record = transaction.get("raw_record")
    if not isinstance(raw_record, dict) or raw_record.get("parser") != "icbc_credit_card_statement_v1":
        return ""
    for source in transaction.get("source_records", []):
        if source.get("source_type") != "email_body" or not source.get("candidate_index"):
            continue
        return "|".join(
            [
                "icbc_email_statement_row",
                str(source.get("source_file", "")),
                str(source.get("candidate_index", "")),
            ]
        )
    return ""


def _icbc_credit_card_line_key(transaction: dict[str, Any]) -> str:
    if transaction.get("bank_key") != "icbc":
        return ""
    raw_record = transaction.get("raw_record")
    raw_line = str(raw_record.get("line", "")) if isinstance(raw_record, dict) else ""
    tokens = raw_line.split()
    if len(tokens) < 3 or tokens[2] not in {"借", "贷"}:
        return ""
    transaction_date = str(transaction.get("transaction_time") or transaction.get("posting_date") or "")[:10]
    return "|".join(
        [
            "icbc_credit_line",
            transaction_date,
            normalize_text_key(raw_line),
        ]
    )


def _merge_cross_source_icbc_statements(
    transactions: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int, int]:
    removed: set[int] = set()
    matched_candidates: set[int] = set()
    merged_count = 0
    repayment_count = 0
    exact_index: dict[tuple[str, ...], list[int]] = defaultdict(list)
    basic_index: dict[tuple[str, ...], list[int]] = defaultdict(list)
    for index, candidate in enumerate(transactions):
        card_tail = _icbc_credit_line_card_tail(candidate)
        if not card_tail:
            continue
        for date_key in _icbc_statement_dates(candidate):
            for currency_key in _icbc_pdf_currency_keys(candidate):
                exact_index[
                    (*_icbc_statement_event_key(candidate, date_key, currency_key), card_tail)
                ].append(index)
                basic_index[
                    (*_icbc_statement_basic_key(candidate, date_key, currency_key), card_tail)
                ].append(index)
    for anchor_index, anchor in enumerate(transactions):
        transaction_card_tail = _icbc_email_statement_card_tail(anchor)
        if not transaction_card_tail or anchor_index in removed:
            continue
        candidate_indexes = sorted(
            {
                index
                for date_key in _icbc_statement_dates(anchor)
                for currency_key in _icbc_email_currency_keys(anchor)
                for index in exact_index.get(
                    (*_icbc_statement_event_key(anchor, date_key, currency_key), transaction_card_tail),
                    [],
                )
                if index != anchor_index and index not in matched_candidates
            }
        )
        candidates = [(index, transactions[index]) for index in candidate_indexes]
        candidates = _match_icbc_posting_amount(anchor, candidates)
        ordered_statement_match = bool(_icbc_email_statement_row_key(anchor))
        if len(candidates) > 1 and ordered_statement_match:
            candidates = [min(candidates, key=_icbc_candidate_order)]
        if len(candidates) != 1:
            candidate_indexes = sorted(
                {
                    index
                    for date_key in _icbc_statement_dates(anchor)
                    for currency_key in _icbc_email_currency_keys(anchor)
                    for index in basic_index.get(
                        (
                            *_icbc_statement_basic_key(anchor, date_key, currency_key),
                            transaction_card_tail,
                        ),
                        [],
                    )
                    if index != anchor_index and index not in matched_candidates
                }
            )
            candidates = [(index, transactions[index]) for index in candidate_indexes]
            candidates = _match_icbc_posting_amount(anchor, candidates)
            if len(candidates) > 1 and ordered_statement_match:
                candidates = [min(candidates, key=_icbc_candidate_order)]
        if len(candidates) != 1:
            continue
        candidate_index, candidate = candidates[0]
        merged = _merge_transactions(candidate, anchor)
        anchor_raw = anchor.get("raw_record")
        anchor_raw_line = str(anchor_raw.get("raw_line") or "") if isinstance(anchor_raw, dict) else ""
        merged["summary"] = str(anchor.get("summary") or anchor_raw_line)
        is_repayment = "信用卡还款" in merged["summary"]
        merged["cross_source_event"] = (
            "credit_card_repayment" if is_repayment else "icbc_monthly_statement_match"
        )
        merged["card_type"] = "信用卡"
        merged["card_role"] = str(anchor.get("card_role") or "")
        merged["transaction_card_tail"] = transaction_card_tail
        merged["merged_raw_records"] = [candidate.get("raw_record"), anchor.get("raw_record")]
        candidate_date = str(candidate.get("transaction_time") or "")[:10]
        anchor_date = str(anchor.get("transaction_time") or "")[:10]
        anchor_posting_date = str(anchor.get("posting_date") or "")[:10]
        if anchor_date and anchor_date != candidate_date and anchor_posting_date == candidate_date:
            # 打印流水只给出入账日期；月度邮件同时给出实际交易日期和入账日期。
            merged["transaction_time"] = str(anchor.get("transaction_time") or "")
        if anchor_posting_date:
            merged["posting_date"] = anchor_posting_date
        if str(candidate.get("currency") or "").upper() in ICBC_UNSPECIFIED_CURRENCIES:
            merged["currency"] = str(anchor.get("currency") or candidate.get("currency") or "")
        ignored_warnings = {
            # The reviewed printed flow and monthly EML describe the same ICBC
            # transaction from different viewpoints.  PDF line wrapping and
            # EML merchant/channel wording are complementary provenance, not
            # transaction conflicts.
            "conflict_merchant",
            "conflict_counterparty",
            "conflict_transaction_time",
            "conflict_posting_date",
            "conflict_summary",
            "conflict_currency",
            "missing_account_tail",
        }
        merged["warnings"] = [
            warning for warning in merged.get("warnings", []) if warning not in ignored_warnings
        ]
        transactions[candidate_index] = merged
        matched_candidates.add(candidate_index)
        removed.add(anchor_index)
        merged_count += 1
        repayment_count += int(is_repayment)
    return (
        [item for index, item in enumerate(transactions) if index not in removed],
        merged_count,
        repayment_count,
    )


def _match_icbc_posting_amount(
    anchor: dict[str, Any],
    candidates: list[tuple[int, dict[str, Any]]],
) -> list[tuple[int, dict[str, Any]]]:
    anchor_amount = _icbc_posting_amount(anchor)
    if not anchor_amount:
        return candidates
    candidate_amounts = [(_icbc_posting_amount(candidate), index, candidate) for index, candidate in candidates]
    if not any(amount for amount, _, _ in candidate_amounts):
        return candidates
    return [
        (index, candidate)
        for amount, index, candidate in candidate_amounts
        if amount == anchor_amount
    ]


def _icbc_posting_amount(transaction: dict[str, Any]) -> str:
    raw_record = transaction.get("raw_record")
    if not isinstance(raw_record, dict):
        return ""
    for field in ("入账金额", "记账金额"):
        value = str(raw_record.get(field) or "").replace(",", "").strip()
        if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", value):
            return value
    raw_line = str(raw_record.get("raw_line") or transaction.get("summary") or "")
    match = re.search(
        r"([+-]?[\d,]+(?:\.\d{1,2})?)/[A-Z]{3}\((?:支出|存入)\)\s*$",
        raw_line,
        re.IGNORECASE,
    )
    return match.group(1).replace(",", "") if match else ""


def _icbc_candidate_order(candidate: tuple[int, dict[str, Any]]) -> tuple[str, int, int, int]:
    index, transaction = candidate
    sources = transaction.get("source_records", [])
    page = min((int(item.get("page")) for item in sources if item.get("page")), default=0)
    row = min((int(item.get("row")) for item in sources if item.get("row")), default=0)
    return str(transaction.get("transaction_time") or ""), page, row, index


def _icbc_email_statement_card_tail(transaction: dict[str, Any]) -> str:
    if transaction.get("bank_key") != "icbc":
        return ""
    if transaction.get("cross_source_event"):
        return ""
    source_types = {str(item.get("source_type", "")) for item in transaction.get("source_records", [])}
    if "email_body" not in source_types:
        return ""
    tail = re.sub(r"\D", "", str(transaction.get("transaction_card_tail") or ""))
    if len(tail) >= 4:
        return tail[-4:]
    raw_record = transaction.get("raw_record")
    text = " ".join(
        [
            str(transaction.get("summary") or ""),
            str(raw_record.get("raw_line") or "") if isinstance(raw_record, dict) else "",
        ]
    )
    match = re.match(r"\s*(\d{4})(?:\s|$)", text)
    return match.group(1) if match else ""


def _icbc_credit_line_card_tail(transaction: dict[str, Any]) -> str:
    if transaction.get("bank_key") != "icbc":
        return ""
    source_types = {str(item.get("source_type", "")) for item in transaction.get("source_records", [])}
    if not any(source_type.startswith("email_attachment_pdf") for source_type in source_types):
        return ""
    raw_record = transaction.get("raw_record")
    raw_line = str(raw_record.get("line", "")) if isinstance(raw_record, dict) else ""
    tokens = raw_line.split()
    if len(tokens) < 3 or tokens[2] not in {"借", "贷"}:
        return ""
    digits = re.sub(r"\D", "", tokens[1])
    return digits[-4:] if len(digits) >= 4 else ""


def _icbc_statement_dates(transaction: dict[str, Any]) -> list[str]:
    return list(
        dict.fromkeys(
            date
            for date in (
                str(transaction.get("transaction_time") or "")[:10],
                str(transaction.get("posting_date") or "")[:10],
            )
            if date
        )
    )


def _icbc_statement_basic_key(
    transaction: dict[str, Any],
    event_date: str,
    currency_key: str,
) -> tuple[str, str, str, str, str]:
    return (
        str(transaction.get("bank_key") or ""),
        event_date,
        str(transaction.get("direction") or ""),
        str(transaction.get("amount") or ""),
        currency_key,
    )


def _icbc_statement_event_key(
    transaction: dict[str, Any],
    event_date: str,
    currency_key: str,
) -> tuple[str, str, str, str, str, str]:
    return (
        *_icbc_statement_basic_key(transaction, event_date, currency_key),
        _normalized_merchant(transaction),
    )


def _icbc_pdf_currency_keys(transaction: dict[str, Any]) -> list[str]:
    currency = str(transaction.get("currency") or "").upper()
    return ["*"] if currency in ICBC_UNSPECIFIED_CURRENCIES else [currency]


def _icbc_email_currency_keys(transaction: dict[str, Any]) -> list[str]:
    currency = str(transaction.get("currency") or "").upper()
    return list(dict.fromkeys((currency, "*")))


def _normalized_merchant(transaction: dict[str, Any]) -> str:
    return normalize_text_key(transaction.get("merchant") or transaction.get("counterparty") or "")


def _merge_transactions(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    csv_primary = existing.get("bank_key") == incoming.get("bank_key") == "icbc" and (
        ("csv" in icbc_source_kinds(existing) and "pdf" in icbc_source_kinds(incoming))
        or ("csv" in icbc_source_kinds(incoming) and "pdf" in icbc_source_kinds(existing))
    )
    if csv_primary and "csv" not in icbc_source_kinds(existing):
        existing, incoming = incoming, existing
    merged = dict(existing)
    merged["warnings"] = list(existing.get("warnings", []))
    existing_sources = {str(item.get("source_type", "")) for item in existing.get("source_records", [])}
    incoming_sources = {str(item.get("source_type", "")) for item in incoming.get("source_records", [])}
    csv_is_authoritative = (
        "standalone_bank_csv" in incoming_sources
        and any(source_type.startswith("email_attachment_pdf") for source_type in existing_sources)
    )
    if csv_is_authoritative and existing.get("raw_record"):
        merged["merged_raw_records"] = [existing["raw_record"], incoming.get("raw_record", {})]
        if incoming.get("raw_record"):
            merged["raw_record"] = incoming["raw_record"]
    if csv_primary:
        # Preserve the CSV values, including its time precision and empty cells.
        # PDF observations remain available for checking instead of filling CSV cells.
        observations: list[dict[str, Any]] = []
        raw_records: list[Any] = []
        for record in (existing, incoming):
            for observation in record.get("pdf_verification_records", []):
                if observation not in observations:
                    observations.append(observation)
            if "pdf" in icbc_source_kinds(record) and "csv" not in icbc_source_kinds(record):
                observation = {field: record.get(field, "") for field in ICBC_CSV_PRIMARY_FIELDS}
                observation["raw_record"] = record.get("raw_record", {})
                observation["source_records"] = record.get("source_records", [])
                if observation not in observations:
                    observations.append(observation)
            for raw in record.get("merged_raw_records", []) + [record.get("raw_record", {})]:
                if raw and raw not in raw_records:
                    raw_records.append(raw)
        merged["pdf_verification_records"] = observations
        merged["merged_raw_records"] = raw_records
    merged_ids = list(merged.get("merged_transaction_ids", []))
    for record in (existing, incoming):
        source_ids = record.get("merged_transaction_ids", []) or [record.get("transaction_id", "")]
        for source_id in source_ids:
            source_id = str(source_id)
            if source_id and source_id not in merged_ids:
                merged_ids.append(source_id)
    merged["merged_transaction_ids"] = merged_ids
    account_tails = sorted(
        {
            str(value)
            for record in (existing, incoming)
            for value in (record.get("account_tails") or [record.get("account_tail", "")])
            if value
        }
    )
    merged["account_tails"] = account_tails
    if not merged.get("account_tail") and account_tails:
        merged["account_tail"] = account_tails[0]
        merged["account_key"] = f"{merged.get('bank_key', 'unknown')}:{account_tails[0]}"
    account_full_names = list(
        dict.fromkeys(
            str(value)
            for record in (existing, incoming)
            for value in (record.get("account_full_names") or [record.get("account_full_name", "")])
            if value
        )
    )
    merged["account_full_names"] = account_full_names
    if not merged.get("account_full_name") and account_full_names:
        merged["account_full_name"] = account_full_names[0]
    if len(account_tails) > 1 and _icbc_credit_card_line_key(existing):
        merged["account_tail"] = account_tails[0]
        merged["account_key"] = f"{merged.get('bank_key', 'icbc')}:shared:{','.join(account_tails)}"
        merged["shared_credit_account"] = True
    for field in [
        "bank_name",
        "transaction_time",
        "posting_date",
        "merchant",
        "counterparty",
        "counterparty_account",
        "summary",
        "balance",
        "channel",
        "transaction_reference",
    ]:
        if csv_primary and field in ICBC_CSV_PRIMARY_FIELDS:
            continue
        if csv_is_authoritative and field in {"merchant", "counterparty", "counterparty_account", "balance"} and incoming.get(field):
            merged[field] = incoming[field]
        elif not merged.get(field) and incoming.get(field):
            merged[field] = incoming[field]
        elif merged.get(field) and incoming.get(field) and merged[field] != incoming[field]:
            warning = f"conflict_{field}"
            if warning not in merged["warnings"]:
                merged["warnings"].append(warning)
    merged["source_records"] = merged.get("source_records", []) + incoming.get("source_records", [])
    merged["warnings"] = sorted(set(merged.get("warnings", []) + incoming.get("warnings", [])))
    merged["confidence"] = max(float(merged.get("confidence", 0)), float(incoming.get("confidence", 0)))
    return merged
