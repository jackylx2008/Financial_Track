from __future__ import annotations

from typing import Any


ICBC_SOURCE_REVIEW_WARNING = "icbc_csv_pdf_review_required"


def icbc_source_kinds(transaction: dict[str, Any]) -> set[str]:
    kinds: set[str] = set()
    for source in transaction.get("source_records", []):
        source_type = str(source.get("source_type", ""))
        if source_type in {"standalone_bank_csv", "email_attachment_csv"}:
            kinds.add("csv")
        elif source_type.startswith(("email_attachment_pdf", "standalone_bank_pdf")):
            kinds.add("pdf")
    return kinds


def icbc_source_review(transaction: dict[str, Any]) -> dict[str, Any]:
    """按来源类别检查工行流水；多份同类文件不能代替 CSV/PDF 双来源。"""
    if transaction.get("bank_key") != "icbc":
        return {}
    kinds = icbc_source_kinds(transaction)
    missing = [label for kind, label in (("csv", "CSV"), ("pdf", "PDF")) if kind not in kinds]
    return {
        "primary_source_type": "csv" if "csv" in kinds else "",
        "verification_source_type": "pdf" if "pdf" in kinds else "",
        "source_review_required": bool(missing),
        "source_review_status": "needs_review" if missing else "dual_source",
        "source_review_message": (
            f"需校核：缺少 {'、'.join(missing)} 来源"
            if missing else "CSV 主数据 · PDF 校核来源齐全"
        ),
    }
