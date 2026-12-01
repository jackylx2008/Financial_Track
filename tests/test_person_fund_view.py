from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import fitz

from flows.modules.person_fund_view import load_person_funds, read_source_file, render_source_pdf


class PersonFundViewTests(unittest.TestCase):
    def test_jsonl_unicode_line_separator_inside_value_does_not_split_record(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            normalized = root / "processed_data" / "normalized"
            normalized.mkdir(parents=True)
            row = {
                "transaction_id": "unicode-separator",
                "transaction_time": "2025-01-01",
                "direction": "inflow",
                "counterparty": "Demo\u2028Person",
            }
            (normalized / "bank_transactions.jsonl").write_text(
                json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")

            result = load_person_funds(root, "Person")

            self.assertEqual([item["entry_id"] for item in result["rows"]], ["unicode-separator"])

    def test_search_falls_back_to_icbc_raw_counterparty_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            normalized = root / "processed_data" / "normalized"
            normalized.mkdir(parents=True)
            records = [
                {
                    "transaction_id": "icbc_raw_party", "bank_key": "icbc", "bank_name": "工商银行",
                    "direction": "outflow", "amount": "88.00", "counterparty": "", "counterparty_account": "",
                    "raw_record": {"对方户名": "Sample Person", "对方账号": "622200******9876"},
                },
                {
                    "transaction_id": "icbc_raw_line", "bank_key": "icbc", "direction": "inflow",
                    "transaction_time": "2025-01-02 09:00:00",
                    "counterparty": "", "counterparty_account": "",
                    "raw_record": {"line": "转账收入 Sample Person 622200******4321"},
                },
            ]
            (normalized / "bank_transactions.jsonl").write_text(
                "\n".join(json.dumps(record, ensure_ascii=False) for record in records), encoding="utf-8")

            result = load_person_funds(root, "Sample Person;9876")
            self.assertEqual([row["entry_id"] for row in result["rows"]], ["icbc_raw_party"])
            result = load_person_funds(root, "4321")
            self.assertEqual([row["entry_id"] for row in result["rows"]], ["icbc_raw_line"])
            self.assertEqual(load_person_funds(root, "0102")["rows"], [])

    def test_person_filter_pdf_page_and_masked_screenshot(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            raw = root / "raw_data" / "bank"
            raw.mkdir(parents=True)
            pdf_path = raw / "sample.pdf"
            document = fitz.open()
            page = document.new_page()
            page.insert_text((40, 50), "2025-01-02 100.00 Demo Person")
            page.insert_text((40, 100), "2025-01-03 999.00 Other Person")
            document.save(pdf_path)
            document.close()
            source_csv = raw / "sample.csv"
            source_csv.write_text("date,amount\n2025-01-02,100.00\n", encoding="utf-8")
            normalized = root / "processed_data" / "normalized"
            normalized.mkdir(parents=True)
            entry = {
                "transaction_id": "entry_demo", "transaction_time": "2025-01-02 09:30:00",
                "direction": "outflow", "amount": "100.00", "currency": "CNY",
                "bank_name": "Demo Bank", "account_tail": "5678", "counterparty_account": "****1234",
                "counterparty": "Demo Person", "summary": "Demo Person 转账", "source_records": [
                    {"source_file": str(pdf_path), "page": 1},
                    {"source_file": str(source_csv), "row": 2},
                ],
            }
            other = {"transaction_id": "other_entry", "transaction_time": "2025-01-03", "direction": "inflow",
                     "amount": "30.00", "currency": "CNY", "counterparty": "Other Person", "summary": "salary",
                     "merchant": "Sample Person", "raw_record": {"memo": "Demo Person"}}
            (normalized / "bank_transactions.jsonl").write_text(
                "\n".join(json.dumps(item, ensure_ascii=False) for item in (entry, other)) + "\n", encoding="utf-8")

            result = load_person_funds(root, "Demo Person")
            self.assertEqual(len(result["rows"]), 1)
            self.assertEqual(result["rows"][0]["source_files"], [
                {"index": 0, "page": 1, "row": None, "file_name": "sample.pdf", "is_pdf": True},
                {"index": 1, "page": 1, "row": 2, "file_name": "sample.csv", "is_pdf": False},
            ])
            self.assertEqual(result["rows"][0]["date"], "2025-01-02 09:30:00")
            self.assertEqual(result["rows"][0]["type"], "转出")
            self.assertEqual(result["rows"][0]["our_account"], "Demo Bank 5678")
            self.assertEqual(result["rows"][0]["counterparty_account"], "****1234")
            self.assertEqual(len(load_person_funds(root, "person")["rows"]), 2)
            self.assertEqual(load_person_funds(root, "Sample Person")["rows"], [])
            self.assertEqual(len(load_person_funds(root, "1234")["rows"]), 1)
            self.assertEqual(len(load_person_funds(root, "Demo Person;1234")["rows"]), 1)
            excluded = load_person_funds(root, "Demo Person", exclude="转账")
            self.assertEqual(excluded["rows"], [])
            self.assertEqual(excluded["excluded_count"], 1)
            self.assertEqual(load_person_funds(root, sort_order="asc")["rows"][0]["entry_id"], "entry_demo")
            self.assertEqual(load_person_funds(root, sort_order="desc")["rows"][0]["entry_id"], "other_entry")
            self.assertIn(b"%PDF", render_source_pdf(root, "entry_demo", 0))
            csv_bytes, content_type, filename = read_source_file(root, "entry_demo", 1)
            self.assertIn(b"amount", csv_bytes)
            self.assertEqual(content_type, "text/csv")
            self.assertEqual(filename, "sample.csv")
            png = fitz.Pixmap(render_source_pdf(root, "entry_demo", 0, screenshot=True))
            self.assertEqual(png.n, 3)
            self.assertGreater(png.width, 0)

    def test_pdf_outside_raw_data_is_not_accessible(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            elsewhere = root / "private.pdf"
            document = fitz.open()
            document.new_page()
            document.save(elsewhere)
            document.close()
            normalized = root / "processed_data" / "normalized"
            normalized.mkdir(parents=True)
            entry = {"transaction_id": "entry_demo", "source_records": [{"source_file": str(elsewhere)}]}
            (normalized / "bank_transactions.jsonl").write_text(json.dumps(entry) + "\n", encoding="utf-8")
            with self.assertRaises(FileNotFoundError):
                render_source_pdf(root, "entry_demo", 0)


if __name__ == "__main__":
    unittest.main()
