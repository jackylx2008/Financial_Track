from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from flows.modules.source_processing_audit import build_source_processing_audit


class SourceProcessingAuditTests(unittest.TestCase):
    def test_indexes_file_hashes_email_and_normalized_source_rows(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "raw_data"
            raw.mkdir()
            pdf = raw / "statement.pdf"
            csv = raw / "payments.csv"
            email = raw / "sample.eml"
            pdf.write_bytes(b"demo pdf")
            csv.write_text("demo,csv\n", encoding="utf-8")
            email.write_bytes(b"Subject: sample\n\nbody")
            email_records = raw / "financial_email_records.jsonl"
            email_records.write_text(
                json.dumps({"source_file": str(email), "message_uid": "demo-uid"}) + "\n",
                encoding="utf-8",
            )
            database = root / "processed_data" / "source_processing_audit.sqlite3"
            transactions = [
                {
                    "transaction_id": "tx-demo-1",
                    "source_records": [
                        {"source_file": str(pdf), "source_record_sha256": "a" * 64, "page": "1"},
                        {"source_file": str(csv), "source_record_sha256": "b" * 64, "row": 2},
                        {
                            "source_type": "email_body",
                            "message_uid": "demo-uid",
                            "source_record_sha256": "c" * 64,
                            "candidate_index": 1,
                        },
                    ],
                },
                {
                    "transaction_id": "tx-demo-2",
                    "source_records": [
                        {"source_file": str(pdf), "source_record_sha256": "d" * 64, "page": "1"}
                    ],
                },
            ]

            result = build_source_processing_audit(database, root, transactions, email_records)

            self.assertEqual(result["source_items"], 3)
            connection = sqlite3.connect(database)
            try:
                rows = connection.execute(
                    "SELECT kind, source_path, source_sha256, processed_rows, normalized_transactions "
                    "FROM source_items ORDER BY kind"
                ).fetchall()
            finally:
                connection.close()
            by_kind = {row[0]: row for row in rows}
            self.assertEqual(by_kind["pdf"][3:], (2, 2))
            self.assertEqual(by_kind["csv"][3:], (1, 1))
            self.assertEqual(by_kind["email"][3:], (1, 1))
            self.assertTrue(all(len(row[2]) == 64 for row in rows))


if __name__ == "__main__":
    unittest.main()
