"""Read-only diagnostic for comparing an ICBC PDF row with normalized bank data.

Run from the project root, for example:
    python tests/diagnose_icbc_transfer.py

Supply the search terms explicitly on the command line. Account values in the
report are masked; this script never writes to source or normalized data.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import fitz


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from logging_config import configure_utf8_stdio, setup_logger


DEFAULT_NORMALIZED = PROJECT_ROOT / "processed_data" / "normalized" / "bank_transactions.jsonl"
DEFAULT_PDF_ROOT = PROJECT_ROOT / "raw_data" / "bank" / "工商银行"
NAME_FIELDS = {"counterparty", "merchant", "对方户名", "对方名称", "交易对方", "收款方", "付款方"}
ACCOUNT_FIELDS = {
    "counterparty_account", "对方账号", "对方账户", "对方卡号", "收款账号", "收款方账号", "付款账号",
}


def main() -> int:
    parser = argparse.ArgumentParser(description="对照工商银行原始 PDF 和归一化流水，定位疑似漏行。")
    parser.add_argument("--normalized", type=Path, default=DEFAULT_NORMALIZED)
    parser.add_argument("--pdf-root", type=Path, default=DEFAULT_PDF_ROOT)
    parser.add_argument("--name", required=True, help="待检索的对方姓名")
    parser.add_argument("--suffix", required=True, help="对方账号末四位")
    parser.add_argument("--datetime", required=True, help="精确交易时间，例如 2020-01-01 12:00:00")
    args = parser.parse_args()
    if len(args.suffix) != 4 or not args.suffix.isdigit():
        parser.error("--suffix 必须是四位数字")
    if not args.normalized.is_file():
        parser.error(f"找不到归一化文件：{args.normalized}")

    configure_utf8_stdio()
    logger = setup_logger(entry_name="diagnose_icbc_transfer")
    logger.info("========== 工商银行流水对照诊断开始 ==========")
    logger.info("日志文件：%s", PROJECT_ROOT / "logs" / "diagnose_icbc_transfer.log")
    logger.info("归一化数据：%s", args.normalized)
    logger.info("原始 PDF 目录：%s", args.pdf_root)
    logger.info("检索条件：姓名包含 %r；账号末四位 %s；精确时间 %s", args.name, args.suffix, args.datetime)

    normalized_report = scan_normalized(args.normalized, args.name, args.suffix, args.datetime)
    pdf_report = scan_pdfs(args.pdf_root, args.name, args.suffix, args.datetime)
    report = {
        "normalized_path": str(args.normalized),
        "normalized": normalized_report,
        "pdf_root": str(args.pdf_root),
        "pdf": pdf_report,
        "comparison": {
            "source_has_target_datetime": bool(pdf_report["exact_datetime_matches"]),
            "normalized_has_target_datetime": bool(normalized_report["exact_datetime_matches"]),
            "likely_not_normalized": bool(pdf_report["exact_datetime_matches"])
            and not bool(normalized_report["exact_datetime_matches"]),
        },
    }
    _log_report(logger, report)
    logger.info("========== 工商银行流水对照诊断结束 ==========")
    return 0


def _log_report(logger: logging.Logger, report: dict[str, Any]) -> None:
    normalized = report["normalized"]
    pdf = report["pdf"]
    comparison = report["comparison"]

    logger.info("【归一化文件统计】非空行=%s，有效 JSON=%s，无效 JSON=%s",
                normalized["lines"], normalized["valid_json"], normalized["invalid_json"])
    logger.info("【文本编码检查】替换字符 U+FFFD=%s，私用区字符=%s",
                normalized["utf8_replacement_characters"], normalized["private_use_characters"])
    logger.info("【工商银行数据】bank 标记行=%s", normalized["icbc_lines_by_bank_marker"])
    for source in normalized["icbc_normalized_source_files"]:
        logger.info("  归一化来源：%s（%s 条）", source["file"], source["records"])

    logger.info("【精确时间匹配】%s 条", len(normalized["exact_datetime_matches"]))
    for row in normalized["exact_datetime_matches"]:
        _log_normalized_row(logger, "精确时间", row)

    logger.info("【工商银行姓名或账号后四位匹配】%s 条",
                normalized["name_or_account_match_count"])
    for row in normalized["name_or_account_matches"]:
        _log_normalized_row(logger, "姓名/账号", row)

    logger.info("【同日期归一化流水】共 %s 条；明细最多列出 %s 条",
                normalized["same_date_match_count"], len(normalized["same_date_matches"]))
    for row in normalized["same_date_matches"]:
        _log_normalized_row(logger, "同日期", row)

    logger.info("【原始 PDF 扫描】扫描文件=%s，精确时间所在页=%s",
                pdf["pdf_files_scanned"], len(pdf["exact_datetime_matches"]))
    for match in pdf["exact_datetime_matches"]:
        logger.info("  PDF 命中：%s，第 %s 页；页面含姓名=%s；页面含账号后四位=%s",
                    match["file"], match["page"], match["name_on_page"],
                    match["account_suffix_on_page"])
        for snippet in match["snippets"]:
            logger.info("    PDF 上下文：%s", snippet)

    if comparison["likely_not_normalized"]:
        logger.warning(
            "【诊断结论】原始 PDF 找到目标精确时间，但归一化数据没有该时间记录；"
            "问题更可能在 PDF 抽取、字段识别或归一化写入链路。"
        )
    elif comparison["source_has_target_datetime"] and comparison["normalized_has_target_datetime"]:
        logger.info("【诊断结论】原始 PDF 与归一化文件都找到目标精确时间，请对照上述明细检查字段。")
    elif not comparison["source_has_target_datetime"]:
        logger.warning("【诊断结论】指定 PDF 目录下没有找到包含目标日期和时间的页面。")


def _log_normalized_row(logger: logging.Logger, category: str, row: dict[str, Any]) -> None:
    reasons = []
    if row["name_match"]:
        reasons.append("姓名命中")
    if row["account_suffix_match"]:
        reasons.append("账号后四位命中")
    source_text = "; ".join(
        f"{source['file']} 行={source['row']} 页={source['page']}"
        for source in row["sources"]
    ) or "无来源定位"
    logger.info(
        "  [%s] JSONL 行=%s 时间=%s 银行=%s 类型=%s 金额=%s 对方=%s 匹配=%s 来源=%s",
        category, row["line"], row["transaction_time"], row["bank_name"] or row["bank_key"],
        row["direction"], row["amount"], row["counterparty"], "/".join(reasons) or "时间命中",
        source_text,
    )
    if row["raw_record"]:
        logger.info("    原始字段：%s", json.dumps(row["raw_record"], ensure_ascii=False))


def scan_normalized(path: Path, name: str, suffix: str, timestamp: str) -> dict[str, Any]:
    data = path.read_bytes()
    text = data.decode("utf-8", errors="replace")
    counts = {"lines": 0, "valid_json": 0, "invalid_json": 0}
    icbc_sources: Counter[str] = Counter()
    exact_datetime: list[dict[str, Any]] = []
    same_date: list[dict[str, Any]] = []
    name_or_account: list[dict[str, Any]] = []
    for line_number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        counts["lines"] += 1
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            counts["invalid_json"] += 1
            continue
        if not isinstance(row, dict):
            counts["invalid_json"] += 1
            continue
        counts["valid_json"] += 1
        if row.get("bank_key") == "icbc" or "工商银行" in str(row.get("bank_name") or ""):
            for source in row.get("source_records", []):
                if isinstance(source, dict) and source.get("source_file"):
                    icbc_sources[Path(str(source["source_file"])).name] += 1
        entry = _summarize_row(row, line_number, name, suffix)
        row_time = str(row.get("transaction_time") or "")
        if timestamp == row_time:
            exact_datetime.append(entry)
        if timestamp[:10] == row_time[:10]:
            same_date.append(entry)
        if (row.get("bank_key") == "icbc" or "工商银行" in str(row.get("bank_name") or "")) and (
            entry["name_match"] or entry["account_suffix_match"]
        ):
            name_or_account.append(entry)

    icbc_count = sum(
        1 for line in text.split("\n")
        if '"bank_key":"icbc"' in line or '"bank_name":"工商银行"' in line
        or '"bank_key": "icbc"' in line or '"bank_name": "工商银行"' in line
    )
    return {
        **counts,
        "utf8_replacement_characters": text.count("\ufffd"),
        "private_use_characters": sum("\ue000" <= char <= "\uf8ff" for char in text),
        "icbc_lines_by_bank_marker": icbc_count,
        "icbc_normalized_source_files": [
            {"file": filename, "records": count}
            for filename, count in icbc_sources.most_common()
        ],
        "exact_datetime_matches": exact_datetime,
        "same_date_matches": same_date[:20],
        "same_date_match_count": len(same_date),
        "name_or_account_matches": name_or_account[:100],
        "name_or_account_match_count": len(name_or_account),
    }


def _summarize_row(row: dict[str, Any], line_number: int, name: str, suffix: str) -> dict[str, Any]:
    raw = row.get("raw_record") if isinstance(row.get("raw_record"), dict) else {}
    names = [str(row.get("counterparty") or ""), str(row.get("merchant") or "")]
    accounts = [str(row.get("counterparty_account") or "")]
    for key, value in raw.items():
        compact_key = re.sub(r"\s+", "", str(key))
        if compact_key in NAME_FIELDS:
            names.append(str(value or ""))
        if compact_key in ACCOUNT_FIELDS:
            accounts.append(str(value or ""))
    name_match = any(name.casefold() in value.casefold() for value in names)
    account_match = any(_digits(value).endswith(suffix) for value in accounts if len(_digits(value)) >= 4)
    sources = row.get("source_records") if isinstance(row.get("source_records"), list) else []
    return {
        "line": line_number,
        "transaction_id": row.get("transaction_id"),
        "bank_key": row.get("bank_key"),
        "bank_name": row.get("bank_name"),
        "transaction_time": row.get("transaction_time"),
        "direction": row.get("direction"),
        "amount": row.get("amount"),
        "counterparty": row.get("counterparty"),
        "counterparty_account_masked": _mask_account(row.get("counterparty_account")),
        "name_match": name_match,
        "account_suffix_match": account_match,
        "raw_record": _safe_raw_record(raw),
        "sources": [
            {
                "file": Path(str(source.get("source_file") or "")).name,
                "row": source.get("row"),
                "page": source.get("page"),
            }
            for source in sources if isinstance(source, dict)
        ],
    }


def _safe_raw_record(raw: dict[str, Any]) -> dict[str, Any]:
    result = {}
    for key, value in raw.items():
        if any(token in str(key) for token in ("对方", "户名", "姓名", "账号", "卡号", "line", "raw_line")):
            result[str(key)] = _mask_account(value) if any(token in str(key) for token in ("账号", "卡号")) else value
    return result


def scan_pdfs(root: Path, name: str, suffix: str, timestamp: str) -> dict[str, Any]:
    matches = []
    scanned = 0
    date, time = timestamp.split(" ", 1) if " " in timestamp else (timestamp, "")
    for path in sorted(root.rglob("*.pdf")) if root.exists() else []:
        scanned += 1
        try:
            document = fitz.open(path)
        except (OSError, RuntimeError):
            continue
        with document:
            for page_index, page in enumerate(document):
                page_text = page.get_text("text")
                if date not in page_text or (time and time not in page_text):
                    continue
                lines = page_text.splitlines()
                snippets = []
                for index, line in enumerate(lines):
                    if date in line or (time and time in line):
                        context = lines[max(0, index - 3):min(len(lines), index + 16)]
                        snippets.append(" | ".join(_mask_text(item) for item in context))
                matches.append({
                    "file": str(path),
                    "page": page_index + 1,
                    "name_on_page": name in page_text,
                    "account_suffix_on_page": _has_account_suffix(page_text, suffix),
                    "snippets": snippets[:3],
                })
    return {"pdf_files_scanned": scanned, "exact_datetime_matches": matches}


def _digits(value: Any) -> str:
    return "".join(char for char in str(value or "") if char.isdigit())


def _mask_account(value: Any) -> str:
    text = str(value or "")
    digits = _digits(text)
    if len(digits) < 5:
        return text
    return f"{'*' * min(12, len(digits) - 4)}{digits[-4:]}"


def _mask_text(value: str) -> str:
    return re.sub(
        r"(?<!\d)(?:\d[\d* -]{9,}\d|\*{3,}\d{2,})(?!\d)",
        lambda match: _mask_account(match.group(0)),
        value,
    )


def _has_account_suffix(text: str, suffix: str) -> bool:
    candidates = re.findall(r"(?<!\d)(?:\d[\d* -]{9,}\d|\*{3,}\d{2,})(?!\d)", text)
    return any(_digits(value).endswith(suffix) for value in candidates)


if __name__ == "__main__":
    raise SystemExit(main())
