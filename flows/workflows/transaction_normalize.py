from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from flows.context import AppContext
from flows.workflows.bank_transaction_consolidate import run as run_bank_normalize
from flows.workflows.financial_transaction_consolidate import run as run_financial_normalize
from flows.workflows.order_raw_consolidate import run as run_order_normalize


logger = logging.getLogger(__name__)


def run(
    ctx: AppContext,
    sources: list[str],
    output_dir: str | Path,
    email_records_path: str | Path,
    attachment_manifest_path: str | Path,
    standalone_bank_root: str | Path,
    order_json_root: str | Path,
    order_platforms: list[str],
    raw_order_root: str | Path = "raw_data",
) -> dict[str, Any]:
    output_path = ctx.resolve_path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    processing_path = ctx.project_root / "processed_data" / "normalization"
    processing_path.mkdir(parents=True, exist_ok=True)

    summary: dict[str, Any] = {
        "sources": sources,
        "output_dir": str(output_path),
        "processing_dir": str(processing_path),
        "results": {},
    }
    if "bank" in sources:
        summary["results"]["bank"] = run_bank_normalize(
            ctx=ctx,
            email_records_path=email_records_path,
            attachment_manifest_path=attachment_manifest_path,
            output_dir=processing_path,
            standalone_bank_root=standalone_bank_root,
        )
    if "orders" in sources:
        summary["results"]["orders"] = run_order_normalize(
            ctx=ctx,
            order_json_root=order_json_root,
            platforms=order_platforms,
            output_dir=processing_path,
            raw_order_root=raw_order_root,
        )
    summary["results"]["financial_transactions"] = run_financial_normalize(
        ctx=ctx,
        output_dir=processing_path,
    )
    summary["category_jsonl"] = _write_category_jsonl(processing_path, output_path, sources)

    summary_path = processing_path / "normalized_summary.json"
    report_path = processing_path / "normalized_quality_report.md"
    summary["summary"] = str(summary_path)
    summary["quality_report"] = str(report_path)
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path.write_text(_build_report(summary), encoding="utf-8")

    logger.info("Finished unified transaction normalization: %s", summary)
    return summary


def _write_category_jsonl(
    processing_path: Path,
    output_path: Path,
    sources: list[str],
) -> dict[str, Any]:
    transactions = _read_jsonl(processing_path / "bank_transactions.jsonl")
    orders = _read_jsonl(processing_path / "orders.jsonl")
    payment_keys = {"alipay", "wechat"}
    categories = {
        "bank": [item for item in transactions if item.get("bank_key") not in payment_keys],
        "payment": [item for item in transactions if item.get("bank_key") in payment_keys],
        "service": orders,
    }
    paths = {
        "bank": output_path / "bank_transactions.jsonl",
        "payment": output_path / "payment_transactions.jsonl",
        "service": output_path / "service_transactions.jsonl",
    }
    selected = {
        category: records
        for category, records in categories.items()
        if (category in {"bank", "payment"} and "bank" in sources)
        or (category == "service" and "orders" in sources)
    }
    selected_paths = {key: paths[key] for key in selected}
    for category, records in selected.items():
        with paths[category].open("w", encoding="utf-8", newline="\n") as file:
            for record in records:
                file.write(json.dumps(record, ensure_ascii=False, sort_keys=True))
                file.write("\n")
    return {
        "paths": {key: str(path) for key, path in selected_paths.items()},
        "counts": {key: len(records) for key, records in selected.items()},
    }


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line.strip()]


def _build_report(summary: dict[str, Any]) -> str:
    lines = [
        "# Unified Normalized Layer Report",
        "",
        f"- Sources: {', '.join(summary.get('sources', []))}",
        f"- Output directory: `{summary.get('output_dir', '')}`",
        "",
        "## Outputs",
    ]
    bank = summary.get("results", {}).get("bank")
    if bank:
        lines.extend(
            [
                "",
                "### Bank Transactions",
                f"- Raw transactions: {bank.get('raw_transactions', 0)}",
                f"- Deduped transactions: {bank.get('deduped_transactions', 0)}",
                f"- JSONL: `{bank.get('jsonl', '')}`",
                f"- Quality report: `{bank.get('quality_report', '')}`",
            ]
        )
    orders = summary.get("results", {}).get("orders")
    if orders:
        lines.extend(
            [
                "",
                "### Orders",
                f"- Raw orders: {orders.get('raw_orders', 0)}",
                f"- Deduped orders: {orders.get('deduped_orders', 0)}",
                f"- JSONL: `{orders.get('jsonl', '')}`",
                f"- Quality report: `{orders.get('quality_report', '')}`",
            ]
        )
    financial = summary.get("results", {}).get("financial_transactions")
    if financial:
        lines.extend(
            [
                "",
                "### Financial Transactions",
                f"- Facts: {financial.get('financial_transactions', 0)}",
                f"- Order-payment links: {financial.get('links', 0)}",
                f"- JSONL: `{financial.get('jsonl', '')}`",
                f"- Link JSONL: `{financial.get('links_jsonl', '')}`",
                f"- Quality report: `{financial.get('quality_report', '')}`",
            ]
        )
    lines.append("")
    return "\n".join(lines)
