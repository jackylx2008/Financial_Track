from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from flows.modules.bank_transaction_deduper import dedupe_transactions
from flows.modules.financial_attachment_reader import read_standalone_bank_transactions
from flows.modules.person_fund_view import load_person_funds
from flows.workflows.transaction_normalize import _write_category_jsonl


class CebStandaloneDiscoveryTests(unittest.TestCase):
    @staticmethod
    def _sample_book() -> Mock:
        values = [
            ["交易日期", "交易时间", "支出金额", "存入金额", "对方户名", "对方账号", "摘要"],
            ["2026-01-02", "09:30:00", "88.00", "", "示例人员", "6217****1234", "转账"],
            ["2026-01-02", "09:30:00", "88.00", "", "示例人员", "6217****1234", "转账"],
        ]
        sheet = Mock(nrows=len(values), ncols=len(values[0]))
        sheet.name = "示例流水"
        sheet.cell_value.side_effect = lambda row, col: values[row][col]
        return Mock(sheets=Mock(return_value=[sheet]))

    def test_discovers_directory_files_and_preserves_rows_through_person_search(self) -> None:
        import json

        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            root = project / "raw_data"
            bank = root / "bank" / "光大银行"
            nested = bank / "sample"
            nested.mkdir(parents=True)
            sources = [root / "中国光大银行账户明细查询清单.xls", bank / "demo.xls", nested / "sample.XLS"]
            for path in sources + [bank / "~$demo.xls", bank / "notes.txt"]:
                path.write_bytes(b"sample")
            with patch("xlrd.open_workbook", return_value=self._sample_book()) as reader:
                rows, stats = read_standalone_bank_transactions(root)

            self.assertEqual({Path(call.args[0]) for call in reader.call_args_list}, set(sources))
            self.assertEqual(stats["files_seen"], 3)
            self.assertEqual(stats["transactions"], 6)
            self.assertEqual(stats["parse_failures"], [])
            self.assertEqual(stats["unresolved_files"], [])
            self.assertTrue(all(row["bank_key"] == "ceb" and row["card_type"] == "借记卡" for row in rows))
            self.assertTrue(all("missing_account_tail" not in row["warnings"] for row in rows))
            self.assertEqual({source["row"] for row in rows for source in row["source_records"]}, {2, 3})
            deduped, _ = dedupe_transactions(rows)
            self.assertEqual(len(deduped), 6)
            processing = project / "processed_data" / "normalization"
            processing.mkdir(parents=True)
            (processing / "bank_transactions.jsonl").write_text(
                "\n".join(json.dumps(row, ensure_ascii=False) for row in deduped), encoding="utf-8")
            output = project / "normalized_data"
            output.mkdir()
            _write_category_jsonl(processing, output, ["bank"])
            result = load_person_funds(project, "示例人员")
            self.assertEqual(len(result["rows"]), 6)
            self.assertTrue(all(row["our_account"].startswith("光大银行") for row in result["rows"]))
            self.assertTrue(all(row["source_files"] for row in result["rows"]))

    def test_bad_directory_file_is_reported_and_other_files_continue(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bank = root / "bank" / "光大银行"
            bank.mkdir(parents=True)
            bad = bank / "bad.xls"
            good = bank / "good.xls"
            bad.write_bytes(b"invalid sample")
            good.write_bytes(b"sample")
            with patch("xlrd.open_workbook", side_effect=[ValueError("invalid sample"), self._sample_book()]):
                rows, stats = read_standalone_bank_transactions(root)

            self.assertEqual(len(rows), 2)
            self.assertEqual(stats["files_seen"], 2)
            self.assertEqual(len(stats["parse_failures"]), 1)
            self.assertEqual(len(stats["unresolved_files"]), 1)
            self.assertIn(bad.name, stats["parse_failures"][0])


if __name__ == "__main__":
    unittest.main()
