from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from flows.modules.bank_email_parsers import (
    BANK_NAMES,
    SUPPORTED_BANKS,
    parse_bank_email,
    parse_icbc_credit_statement_balances,
)
from flows.modules.bank_transaction_schema import make_transaction
from flows.modules.financial_document_ai import FinancialDocumentAiFallback
from flows.modules.flow_hashes import sha256_json


def read_email_candidate_transactions(
    path: Path,
    ai_fallback: FinancialDocumentAiFallback | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not path.exists():
        return [], {"records_read": 0, "candidates_seen": 0, "parse_failures": [f"missing file: {path}"]}

    transactions: list[dict[str, Any]] = []
    records_read = 0
    candidates_seen = 0
    deterministic_transactions = 0
    legacy_transactions = 0
    ai_transactions = 0
    parse_failures: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        records_read += 1
        bank_key, _bank_name = _effective_bank(record)
        parsed = _read_bank_email(record) if bank_key in SUPPORTED_BANKS else []
        if parsed:
            transactions.extend(parsed)
            deterministic_transactions += len(parsed)
            continue

        if bank_key in SUPPORTED_BANKS and ai_fallback is not None:
            try:
                ai_parsed = _read_email_with_ai(record, ai_fallback)
            except Exception as exc:
                parse_failures.append(f"email uid={record.get('message_uid', '')}: {type(exc).__name__}: {exc}")
                ai_parsed = []
            if ai_parsed:
                transactions.extend(ai_parsed)
                ai_transactions += len(ai_parsed)
        if bank_key in SUPPORTED_BANKS:
            continue

        candidates_seen += len(record.get("candidate_transactions", []))
    return transactions, {
        "records_read": records_read,
        "candidates_seen": candidates_seen,
        "transactions": len(transactions),
        "deterministic_transactions": deterministic_transactions,
        "legacy_transactions": legacy_transactions,
        "ai_transactions": ai_transactions,
        "parse_failures": parse_failures,
    }


def read_email_credit_statement_balances(path: Path) -> list[dict[str, Any]]:
    """读取信用卡月度邮件结算锚点；当前只接受工行“需还款明细”的确定性版式。"""
    if not path.exists():
        return []
    observations: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        body_path = Path(str(record.get("body_text_file", "")))
        if not body_path.is_file():
            continue
        body_text = body_path.read_text(encoding="utf-8", errors="replace")
        bank_key, _bank_name = _effective_bank(record, body_text)
        if bank_key != "icbc":
            continue
        parsed = parse_icbc_credit_statement_balances(
            body_text,
            str(record.get("sent_at", "")),
        )
        for index, observation in enumerate(parsed, start=1):
            observation["email_date"] = str(record.get("sent_at") or "")[:10]
            observation["source_records"] = [
                {
                    **_email_source_record(record, index),
                    "source_type": "email_statement_summary",
                }
            ]
            observation["statement_balance_sha256"] = sha256_json(
                {
                    key: value
                    for key, value in observation.items()
                    if key not in {"raw_line", "source_records", "statement_balance_sha256"}
                }
            )
            observations.append(observation)
    observations.sort(
        key=lambda item: (
            str(item.get("statement_date", "")),
            str(item.get("bank_key", "")),
            str(item.get("account_tail", "")),
            str(item.get("currency", "")),
        )
    )
    return observations


def _read_bank_email(record: dict[str, Any]) -> list[dict[str, Any]]:
    body_path = Path(str(record.get("body_text_file", "")))
    if not body_path.is_file():
        return []
    body_text = body_path.read_text(encoding="utf-8", errors="replace")
    bank_key, bank_name = _effective_bank(record, body_text)
    candidates = parse_bank_email(bank_key, body_text, str(record.get("sent_at", "")))
    statement_balances = (
        parse_icbc_credit_statement_balances(body_text, str(record.get("sent_at", "")))
        if bank_key == "icbc"
        else []
    )
    credit_account_tails = {
        str(item.get("account_tail", "")) for item in statement_balances if item.get("account_tail")
    }
    if len(credit_account_tails) == 1:
        credit_account_tail = next(iter(credit_account_tails))
        for candidate in candidates:
            if candidate.get("card_type") == "信用卡":
                candidate["credit_account_tail"] = credit_account_tail
    return [
        _structured_candidate_to_transaction(record, candidate, index, bank_key, bank_name)
        for index, candidate in enumerate(candidates, start=1)
    ]


def _structured_candidate_to_transaction(
    record: dict[str, Any],
    candidate: dict[str, Any],
    index: int,
    bank_key: str,
    bank_name: str,
) -> dict[str, Any]:
    transaction = make_transaction(
        bank_key=bank_key,
        bank_name=bank_name,
        account_full_name=str(candidate.get("account_full_name", "")),
        account_tail=str(candidate.get("account_tail", "")),
        transaction_time=str(candidate.get("transaction_time", "")),
        posting_date=str(candidate.get("posting_date", "")),
        direction=str(candidate.get("direction", "unknown")),
        amount=str(candidate.get("amount", "")),
        currency=str(candidate.get("currency", "CNY")),
        merchant=str(candidate.get("merchant", "")),
        counterparty=str(candidate.get("counterparty", "")),
        summary=str(candidate.get("summary", "")),
        transaction_reference=str(candidate.get("transaction_reference", "")),
        source_records=[_email_source_record(record, index)],
        confidence=float(candidate.get("confidence", 0.75)),
        raw_record=candidate,
    )
    for field in ("card_type", "card_role", "transaction_card_tail", "credit_account_tail"):
        if candidate.get(field):
            transaction[field] = candidate[field]
    return transaction


def _effective_bank(record: dict[str, Any], body_text: str = "") -> tuple[str, str]:
    if not body_text:
        body_path = Path(str(record.get("body_text_file", "")))
        if body_path.is_file():
            body_text = body_path.read_text(encoding="utf-8", errors="replace")
    identity = f"{record.get('subject', '')}\n{body_text[:2000]}".lower()
    signatures = (
        ("icbc", "工商银行", ("工商银行", "icbc", "工银")),
        ("cmb", "招商银行", ("招商银行", "cmbchina")),
        ("ccb", "建设银行", ("建设银行", "建行")),
    )
    for bank_key, bank_name, aliases in signatures:
        if any(alias.lower() in identity for alias in aliases):
            return bank_key, bank_name
    bank_key = str(record.get("bank_key", ""))
    return bank_key, str(record.get("bank_name", "")) or BANK_NAMES.get(bank_key, "")


def _read_email_with_ai(
    record: dict[str, Any], ai_fallback: FinancialDocumentAiFallback
) -> list[dict[str, Any]]:
    body_path = Path(str(record.get("body_text_file", "")))
    if not body_path.is_file():
        return []
    body_text = body_path.read_text(encoding="utf-8", errors="replace")
    bank_key, bank_name = _effective_bank(record, body_text)
    return ai_fallback.parse(
        text=body_text,
        bank_key=bank_key or "unknown",
        bank_name=bank_name,
        source_record=_email_source_record(record, 0),
        source_label="email_body",
    )


def _email_source_record(record: dict[str, Any], index: int) -> dict[str, Any]:
    return {
        "source_type": "email_body",
        "source_file": record.get("source_file", ""),
        "body_text_file": record.get("body_text_file", ""),
        "message_uid": record.get("message_uid", ""),
        "message_id": record.get("message_id", ""),
        "candidate_index": index,
    }
