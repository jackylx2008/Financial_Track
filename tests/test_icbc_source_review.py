from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from flows.modules.bank_transaction_deduper import dedupe_transactions
from flows.modules.bank_transaction_full_review_html import _review_row, write_full_review_html
from flows.modules.bank_transaction_schema import make_transaction
from flows.modules.financial_attachment_reader import _read_csv_transactions
from flows.modules.icbc_source_review import ICBC_SOURCE_REVIEW_WARNING


class IcbcSourceReviewTests(unittest.TestCase):
    def transaction(self, kind: str, time: str = "2026-12-01 12:34:56") -> dict:
        return make_transaction(
            bank_key="icbc", bank_name="工商银行", account_tail="1234", transaction_time=time,
            direction="outflow", amount="10.00", balance="100.00", counterparty="示例收款人",
            summary="示例摘要", source_records=[{
                "source_type": kind, "source_file": "sample.csv" if kind.endswith("csv") else "sample.pdf",
                "row": 8,
            }], raw_record={"demo_source": kind},
        )

    def test_csv_fields_and_time_win_regardless_of_input_order(self) -> None:
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                csv = self.transaction("standalone_bank_csv", "2026-12-01 09:12:34")
                csv.update(summary="CSV 示例摘要", counterparty_account="", posting_date="2026-12-02")
                pdf = self.transaction("email_attachment_pdf", "2026-12-01 15:00:00")
                pdf.update(summary="PDF 示例摘要", counterparty_account="9876", posting_date="2026-12-01")
                rows, stats = dedupe_transactions([pdf, csv] if reverse else [csv, pdf])
                self.assertEqual(len(rows), 1)
                row = rows[0]
                self.assertEqual(row["transaction_time"], csv["transaction_time"])
                self.assertEqual(row["posting_date"], csv["posting_date"])
                self.assertEqual(row["summary"], csv["summary"])
                self.assertEqual(row["counterparty_account"], "")
                self.assertEqual(row["raw_record"], csv["raw_record"])
                self.assertEqual(row["pdf_verification_records"][0]["transaction_time"], pdf["transaction_time"])
                self.assertEqual(row["pdf_verification_records"][0]["counterparty_account"], "9876")
                self.assertEqual(len(row["source_records"]), 2)
                self.assertFalse(row["source_review_required"])
                self.assertNotIn(ICBC_SOURCE_REVIEW_WARNING, row["warnings"])
                self.assertEqual(stats["icbc_source_review_required"], 0)

    def test_csv_date_is_not_filled_with_pdf_time(self) -> None:
        csv = self.transaction("standalone_bank_csv", "2026-12-01")
        pdf = self.transaction("email_attachment_pdf")
        rows, _ = dedupe_transactions([pdf, csv])
        self.assertEqual(rows[0]["transaction_time"], "2026-12-01")

    def test_csv_overrides_pdf_when_initial_dedupe_keys_already_match(self) -> None:
        pdf = self.transaction("email_attachment_pdf")
        pdf.update(summary="PDF 示例摘要", channel="扫描渠道")
        csv = self.transaction("standalone_bank_csv")
        csv.update(summary="CSV 示例摘要", channel="")
        rows, _ = dedupe_transactions([pdf, csv])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["summary"], csv["summary"])
        self.assertEqual(rows[0]["channel"], "")
        self.assertEqual(rows[0]["raw_record"], csv["raw_record"])
        self.assertEqual(rows[0]["pdf_verification_records"][0]["channel"], "扫描渠道")

    def test_single_source_or_two_pdfs_require_review_and_later_csv_clears_it(self) -> None:
        pdf = self.transaction("email_attachment_pdf")
        rows, stats = dedupe_transactions([pdf])
        self.assertEqual(stats["icbc_source_review_required"], 1)
        self.assertIn(ICBC_SOURCE_REVIEW_WARNING, rows[0]["warnings"])
        self.assertIn("缺少 CSV", _review_row(rows[0])["source_review_message"])
        rows[0]["source_records"].append({"source_type": "email_attachment_pdf_reviewed", "source_file": "other.pdf"})
        self.assertTrue(_review_row(rows[0])["source_review_required"])
        csv = self.transaction("standalone_bank_csv")
        merged, _ = dedupe_transactions([rows[0], csv])
        self.assertEqual(len(merged), 1)
        self.assertNotIn(ICBC_SOURCE_REVIEW_WARNING, merged[0]["warnings"])
        self.assertFalse(_review_row(merged[0])["source_review_required"])

    def test_csv_only_and_missing_all_sources_show_which_source_is_missing(self) -> None:
        csv = self.transaction("standalone_bank_csv")
        self.assertIn("缺少 PDF", _review_row(csv)["source_review_message"])
        csv["source_records"] = []
        self.assertIn("缺少 CSV、PDF", _review_row(csv)["source_review_message"])
        csv["bank_key"] = "ccb"
        self.assertNotIn("source_review_required", _review_row(csv))

    def test_review_html_shows_review_required_outside_collapsed_details(self) -> None:
        csv = self.transaction("standalone_bank_csv")
        row = _review_row(csv)
        self.assertIn("需校核：缺少 PDF 来源", row["warnings"])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.html"
            write_full_review_html([csv], path)
            html = path.read_text(encoding="utf-8")
        self.assertIn("需校核：缺少 PDF 来源", html)
        self.assertIn('row.source_review_required?" · 需校核":""', html)
        self.assertIn("row.warnings.join('；')", html)

    def test_web_export_preserves_csv_timestamp(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.csv"
            path.write_text(
                "卡号: 6222****1234\n\n"
                "交易日期,记账金额(收入),记账金额(支出),记账币种,余额\n"
                "2026-12-01 09:12:34,-,10.00,人民币,100.00\n",
                encoding="utf-8",
            )
            rows = _read_csv_transactions(path, {"bank_key": "icbc"}, "standalone_bank_csv")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["transaction_time"], "2026-12-01 09:12:34")

    def test_web_export_preserves_separate_date_and_time(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.csv"
            path.write_text(
                "卡号: 6222****1234\n"
                "交易日期,交易时间,记账金额(收入),记账金额(支出),记账币种,余额\n"
                "2026-12-01,09:12:34,-,10.00,人民币,100.00\n",
                encoding="utf-8",
            )
            rows = _read_csv_transactions(path, {"bank_key": "icbc"}, "standalone_bank_csv")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["transaction_time"], "2026-12-01 09:12:34")


if __name__ == "__main__":
    unittest.main()
