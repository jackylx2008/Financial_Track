"""Read-only person-to-person ledger view with locally redacted PDF previews."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import fitz


def load_person_funds(
    project_root: Path,
    person: str = "",
    sort_order: str = "desc",
    exclude: str = "",
) -> dict[str, Any]:
    entries = _entries(project_root)
    keyword = person.strip()
    exclude_keyword = exclude.strip()
    exclude_terms = _search_terms(exclude_keyword)
    selected_sort = "asc" if sort_order == "asc" else "desc"
    rows = []
    excluded_rows = []
    for row in entries:
        counterparty, counterparty_account, name_values, account_values = _counterparty_fields(row)
        if row.get("direction") not in {"inflow", "outflow"}:
            continue
        matched_keywords = [term for term in _search_terms(keyword)
                            if _matches_transaction_term(term, name_values, account_values)]
        if keyword and not matched_keywords:
            continue
        searchable_record = json.dumps(row, ensure_ascii=False, default=str).casefold()
        exclusion_matches = [term for term in exclude_terms if term.casefold() in searchable_record]
        if exclusion_matches:
            excluded_rows.append({
                "date": str(row.get("transaction_time") or row.get("posting_date") or ""),
                "person": counterparty,
                "direction": str(row.get("direction") or ""),
                "amount": str(row.get("amount") or ""),
                "currency": str(row.get("currency") or "CNY"),
                "summary": str(row.get("summary") or ""),
                "entry_id": str(row.get("transaction_id") or ""),
                "excluded_by": exclusion_matches,
            })
            continue
        sources = row.get("source_records") if isinstance(row.get("source_records"), list) else []
        source_files = []
        for index, source in enumerate(sources):
            if not isinstance(source, dict):
                continue
            path = _source_file(project_root, source)
            if path is not None:
                source_files.append({
                    "index": index,
                    "page": _page_number(source),
                    "row": source.get("row"),
                    "file_name": path.name,
                    "is_pdf": path.suffix.casefold() == ".pdf",
                })
        bank = str(row.get("bank_name") or row.get("bank_key") or "未知银行")
        account_label = str(row.get("account_full_name") or "").strip()
        account_tail = str(row.get("account_tail") or "").strip()
        our_account = " ".join(value for value in (bank, account_label, account_tail) if value)
        rows.append({
            "entry_id": str(row.get("transaction_id") or ""),
            "date": str(row.get("transaction_time") or row.get("posting_date") or ""),
            "person": counterparty,
            "our_account": our_account,
            "counterparty_account": counterparty_account,
            "matched_keywords": matched_keywords,
            "type": "转出" if row.get("direction") == "outflow" else "转入" if row.get("direction") == "inflow" else "未知",
            "direction": str(row.get("direction") or ""),
            "amount": str(row.get("amount") or ""),
            "currency": str(row.get("currency") or "CNY"),
            "summary": str(row.get("summary") or ""),
            "source_files": source_files,
        })
    rows.sort(key=lambda row: (row["date"], row["entry_id"]), reverse=selected_sort == "desc")
    return {
        "person_keyword": keyword,
        "exclude_keyword": exclude_keyword,
        "excluded_count": len(excluded_rows),
        "excluded_rows": excluded_rows,
        "sort_order": selected_sort,
        "rows": rows,
    }


def render_source_pdf(project_root: Path, entry_id: str, source_index: int, *, screenshot: bool = False) -> bytes:
    row = next((item for item in _entries(project_root)
                if item.get("transaction_id") == entry_id), None)
    if row is None:
        raise FileNotFoundError("账本条目不存在")
    sources = row.get("source_records") if isinstance(row.get("source_records"), list) else []
    if source_index < 0 or source_index >= len(sources):
        raise ValueError("来源索引无效")
    source = sources[source_index]
    pdf_path = _source_file(project_root, source)
    if pdf_path is None or pdf_path.suffix.casefold() != ".pdf":
        raise FileNotFoundError("未找到允许访问的原始 PDF")
    document = fitz.open(pdf_path)
    try:
        page_number = _page_number(source) - 1
        if page_number < 0 or page_number >= document.page_count:
            raise ValueError("PDF 页码超出范围")
        if not screenshot:
            return document.tobytes()
        page = document[page_number]
        tokens = _match_tokens(row)
        blocks = page.get_text("blocks")
        matching = []
        for block in blocks:
            text = str(block[4]).strip()
            if text and any(_contains_token(text, token) for token in tokens):
                matching.append(fitz.Rect(block[:4]))
        for block in blocks:
            rect = fitz.Rect(block[:4])
            if not str(block[4]).strip() or any(rect.intersects(hit) for hit in matching):
                continue
            page.add_redact_annot(rect, fill=(0.12, 0.16, 0.18))
        page.apply_redactions()
        for rect in matching:
            page.draw_rect(rect + (-2, -1, 2, 1), color=(0.04, 0.55, 0.45), width=1.5)
        pixmap = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
        return pixmap.tobytes("png")
    finally:
        document.close()


def read_source_file(project_root: Path, entry_id: str, source_index: int) -> tuple[bytes, str, str]:
    row = next((item for item in _entries(project_root)
                if item.get("transaction_id") == entry_id), None)
    if row is None:
        raise FileNotFoundError("流水条目不存在")
    sources = row.get("source_records") if isinstance(row.get("source_records"), list) else []
    if source_index < 0 or source_index >= len(sources):
        raise ValueError("来源索引无效")
    path = _source_file(project_root, sources[source_index])
    if path is None or path.suffix.casefold() == ".pdf":
        raise FileNotFoundError("未找到允许访问的原始文件")
    import mimetypes

    content_type = "text/csv" if path.suffix.casefold() == ".csv" else mimetypes.guess_type(path.name)[0]
    return path.read_bytes(), content_type or "application/octet-stream", path.name


def _entries(project_root: Path) -> list[dict[str, Any]]:
    path = project_root / "processed_data" / "normalized" / "bank_transactions.jsonl"
    if not path.is_file():
        return []
    result = []
    # JSONL records are delimited by LF; splitlines() also treats Unicode
    # separators inside valid string values as record boundaries.
    for line in path.read_text(encoding="utf-8").split("\n"):
        if line.strip():
            item = json.loads(line)
            if isinstance(item, dict):
                result.append(item)
    return result


def _source_file(project_root: Path, source: dict[str, Any]) -> Path | None:
    for key in ("source_file", "original_attachment_file"):
        value = str(source.get(key) or "").strip()
        if not value:
            continue
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = project_root / path
        try:
            path = path.resolve()
            path.relative_to((project_root / "raw_data").resolve())
        except (OSError, ValueError):
            continue
        if path.is_file():
            return path
    return None


def _search_terms(value: str) -> list[str]:
    return list(dict.fromkeys(term.strip() for term in re.split(r"[;；]+", value) if term.strip()))


def _matches_term(term: str, counterparty: str, counterparty_account: str) -> bool:
    digits = "".join(character for character in term if character.isdigit())
    if len(digits) == 4 and len(term) == 4:
        account_digits = "".join(character for character in counterparty_account if character.isdigit())
        return len(account_digits) >= 4 and account_digits.endswith(digits)
    return term.casefold() in counterparty.casefold()


def _matches_transaction_term(term: str, names: list[str], accounts: list[str]) -> bool:
    digits = "".join(character for character in term if character.isdigit())
    if len(digits) == 4 and len(term) == 4:
        return any(_matches_term(term, "", account) for account in accounts)
    return any(term.casefold() in name.casefold() for name in names)


def _counterparty_fields(row: dict[str, Any]) -> tuple[str, str, list[str], list[str]]:
    """Read normalized fields first, then known raw statement columns as a fallback."""
    raw = row.get("raw_record") if isinstance(row.get("raw_record"), dict) else {}
    name_aliases = (
        "交易对方", "对方户名", "对方名称", "对方姓名", "对手户名", "对手名称",
        "收款方", "收款方户名", "收款方名称", "收款人", "付款方", "付款方户名", "付款方名称", "付款人",
    )
    account_aliases = (
        "对方账号", "对方账户", "对方卡号", "对方账号/卡号", "对方账户号",
        "收款账号", "收款方账号", "收款人账号", "付款账号", "付款方账号", "付款人账号",
    )
    raw_names = _raw_alias_values(raw, name_aliases)
    raw_accounts = _raw_alias_values(raw, account_aliases)
    for alias in ("对方账号与户名", "对方户名与账号"):
        combined = _raw_alias_values(raw, (alias,))
        for value in combined:
            account_match = re.search(r"(?:\d[\d*\s-]{4,}\d|\*{2,}\d{2,})", value)
            if account_match:
                raw_accounts.append(account_match.group(0))
                raw_names.append((value[:account_match.start()] + " " + value[account_match.end():]).strip(" /,，;；"))
            elif value:
                raw_names.append(value)
    line = str(raw.get("line") or "")
    for value in re.findall(r"(?<!\d)(?:\d[\d* -]{8,}\d|\*{2,}\d{4,})(?!\d)", line):
        digits = re.sub(r"\D", "", value)
        if "*" in value or len(digits) >= 10:
            raw_accounts.append(value)

    normalized_name = str(row.get("counterparty") or "").strip()
    normalized_account = str(row.get("counterparty_account") or "").strip()
    names = list(dict.fromkeys(value.strip() for value in (normalized_name, *raw_names) if value.strip()))
    accounts = list(dict.fromkeys(value.strip() for value in (normalized_account, *raw_accounts) if value.strip()))
    return (normalized_name or (names[0] if names else ""), normalized_account or (accounts[0] if accounts else ""),
            names, accounts)


def _raw_alias_values(raw: dict[str, Any], aliases: tuple[str, ...]) -> list[str]:
    normalized = {re.sub(r"\s+", "", str(key)).casefold(): str(value or "").strip()
                  for key, value in raw.items()}
    return [normalized[key.casefold()] for key in aliases if normalized.get(key.casefold())]


def _match_tokens(row: dict[str, Any]) -> list[str]:
    candidates = [str(row.get("amount") or ""), str(row.get("transaction_time") or ""),
                  str(row.get("counterparty") or ""), str(row.get("summary") or "")]
    return [token for value in candidates for token in re.split(r"\s+", value) if len(token) >= 3]


def _page_number(source: dict[str, Any]) -> int:
    value = str(source.get("page") or source.get("page_number") or "1")
    match = re.search(r"\d+", value)
    return int(match.group()) if match else 1


def _contains_token(text: str, token: str) -> bool:
    return token.casefold() in text.casefold()
