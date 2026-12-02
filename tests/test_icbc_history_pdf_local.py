from __future__ import annotations

import os
import json
import unittest
from pathlib import Path

from flows.modules.financial_attachment_reader import _read_pdf_transactions
from flows.modules.bank_transaction_deduper import dedupe_transactions
from flows.modules.bank_transaction_filter import filter_transactions


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PDF_PATTERNS = (
    "*26102717363662685632*.pdf",
    "*26091711090260716271*-1.pdf",
)
RUN_LOCAL_PDF_TEST = os.environ.get("FINANCIAL_TRACK_RUN_LOCAL_ICBC_PDF_TEST") == "1"


@unittest.skipUnless(
    RUN_LOCAL_PDF_TEST,
    "Set FINANCIAL_TRACK_RUN_LOCAL_ICBC_PDF_TEST=1 to read the local personal statement PDF.",
)
class IcbcHistoryPdfLocalTests(unittest.TestCase):
    def test_history_pdf_produces_complete_normalized_transactions_with_page_source(self) -> None:
        self._assert_pdf_normalizes_with_page_source(PDF_PATTERNS[0])

    def test_second_history_pdf_produces_complete_normalized_transactions_with_page_source(self) -> None:
        self._assert_pdf_normalizes_with_page_source(PDF_PATTERNS[1])

    def test_second_history_pdf_first_page_writes_review_jsonl(self) -> None:
        matches = list((PROJECT_ROOT / "raw_data" / "bank" / "工商银行").rglob(PDF_PATTERNS[1]))
        self.assertTrue(matches, "Local source PDF for the second sample was not found.")
        manifest_item = {"bank_key": "icbc", "bank_name": "工商银行", "status": "success"}

        transactions = _read_pdf_transactions(matches[0], manifest_item, page_numbers={1})
        accepted, _ = filter_transactions(transactions)
        normalized, _ = dedupe_transactions(accepted)
        self.assertTrue(normalized, "The first page produced no normalized transactions.")
        self.assertTrue(
            all(
                all(str(source.get("page")) == "1" for source in transaction["source_records"])
                for transaction in normalized
            ),
            "First-page output contains a source from another page.",
        )

        output_dir = PROJECT_ROOT / "tests" / "local_artifacts"
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / "icbc_history_26091711090260716271_page_1.jsonl"
        output_path.write_text(
            "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in normalized),
            encoding="utf-8",
        )

    def _assert_pdf_normalizes_with_page_source(self, pdf_pattern: str) -> None:
        matches = list((PROJECT_ROOT / "raw_data" / "bank" / "工商银行").rglob(pdf_pattern))
        self.assertTrue(matches, f"Local source PDF matching {pdf_pattern} was not found.")
        manifest_item = {"bank_key": "icbc", "bank_name": "工商银行", "status": "success"}

        transactions = _read_pdf_transactions(matches[0], manifest_item, page_numbers={1})
        accepted, _ = filter_transactions(transactions)
        normalized, _ = dedupe_transactions(accepted)

        self.assertTrue(transactions, "The source PDF produced no parsed transactions.")
        self.assertTrue(normalized, "Filtering and deduplication removed all PDF transactions.")
        for transaction in normalized:
            with self.subTest(fields="normalized transaction shape"):
                self.assertTrue(transaction["transaction_time"])
                self.assertIn(transaction["direction"], {"inflow", "outflow"})
                self.assertTrue(transaction["amount"])
                self.assertTrue(transaction["counterparty"])
                self.assertTrue(transaction["source_records"])
                self.assertTrue(transaction["source_records"][0].get("page"))


if __name__ == "__main__":
    unittest.main()
