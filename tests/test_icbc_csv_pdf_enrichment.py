from __future__ import annotations

import tempfile
import csv
import io
import unittest
from pathlib import Path

from flows.modules.bank_transaction_deduper import dedupe_transactions
from flows.modules.bank_transaction_schema import make_transaction
from flows.modules.financial_attachment_reader import read_standalone_bank_transactions


class IcbcCsvPdfEnrichmentTests(unittest.TestCase):
    def test_web_export_uses_posting_currency_preamble_and_physical_rows(self) -> None:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerows([
            ["历史明细查询"], [], ["卡号: 6222****1234", "币种: "], [],
            ["开始日期: demo", "结束日期: demo"], [],
            ["交易日期", "摘要", "交易详情", "交易金额(收入)", "交易金额(支出)",
             "交易币种", "记账金额(收入)", "记账金额(支出)", "记账币种", "余额", "对方户名", "对方账户"],
            ["2026-11-30", "消费", "示例订单", "-", "20.00", "美元", "-", "128.50",
             "人民币", "1,000.00", "示例商户", "6217****9876"],
            ["2026-11-30", "收入", "示例转入", "-", "-", "-", "88.00", "-",
             "人民币", "1,088.00", "示例付款人", "6217****5678"],
            ["人民币合计", "", "", "", "", "", "88.00", "128.50"],
        ])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / "bank" / "工商银行"
            folder.mkdir(parents=True)
            (folder / "sample.csv").write_text(buffer.getvalue(), encoding="utf-8-sig")
            rows, stats = read_standalone_bank_transactions(root)
        self.assertEqual(stats["unresolved_files"], [])
        self.assertEqual(len(rows), 2)
        self.assertEqual([row["amount"] for row in rows], ["128.50", "88.00"])
        self.assertEqual([row["direction"] for row in rows], ["outflow", "inflow"])
        self.assertEqual(rows[0]["currency"], "CNY")
        self.assertEqual(rows[0]["account_tail"], "1234")
        self.assertEqual(rows[0]["counterparty_account"], "6217****9876")
        self.assertEqual(rows[0]["balance"], "1000.00")
        self.assertEqual([row["source_records"][0]["row"] for row in rows], [8, 9])
        self.assertEqual(rows[0]["raw_record"]["交易金额(支出)"], "20.00")

    def test_same_day_amount_matches_one_to_one_using_balance(self) -> None:
        def transaction(source: str, balance: str, party: str) -> dict:
            return make_transaction(
                bank_key="icbc", account_tail="1234", transaction_time="2026-11-30",
                direction="outflow", amount="10.00", balance=balance, counterparty=party,
                source_records=[{"source_type": source, "source_file": f"sample.{source}"}],
            )
        pdfs = [transaction("email_attachment_pdf", value, "快捷支付") for value in ["100.00", "90.00"]]
        csvs = [transaction("standalone_bank_csv", value, "示例商户") for value in ["90.00", "100.00"]]
        rows, stats = dedupe_transactions([*pdfs, *csvs])
        self.assertEqual(len(rows), 2)
        self.assertEqual(stats["icbc_csv_pdf_enriched"], 2)
        self.assertTrue(all(row["counterparty"] == "示例商户" for row in rows))
        self.assertTrue(all(len(row["source_records"]) == 2 for row in rows))

    def test_conflicting_balance_and_ambiguous_candidates_are_not_merged(self) -> None:
        def transaction(source: str, balance: str, party: str) -> dict:
            return make_transaction(
                bank_key="icbc", account_tail="1234", transaction_time="2026-11-30",
                direction="outflow", amount="10.00", balance=balance, counterparty=party,
                source_records=[{"source_type": source}],
            )
        pdf = transaction("email_attachment_pdf", "100.00", "快捷支付")
        csv_row = transaction("standalone_bank_csv", "90.00", "示例商户")
        rows, stats = dedupe_transactions([pdf, csv_row])
        self.assertEqual(len(rows), 2)
        self.assertEqual(stats["icbc_csv_pdf_enriched"], 0)
        pdf["balance"] = ""
        another = transaction("standalone_bank_csv", "80.00", "另一示例商户")
        rows, stats = dedupe_transactions([pdf, csv_row, another])
        self.assertEqual(len(rows), 3)
        self.assertEqual(stats["icbc_csv_pdf_enriched"], 0)

    def test_manual_icbc_csv_is_read_and_enriches_pdf_transaction(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "raw_data"
            bank_dir = root / "bank" / "工商银行"
            bank_dir.mkdir(parents=True)
            (bank_dir / "sample.csv").write_text(
                "交易时间,交易方向,交易金额,交易卡号,对方户名,对方账户,余额\n"
                "2026-11-30 12:30:00,支出,128.50,622200001234,示例收款人,621700009876,9876.50\n",
                encoding="utf-8-sig",
            )

            csv_rows, stats = read_standalone_bank_transactions(root)

        pdf_row = make_transaction(
            bank_key="icbc",
            bank_name="工商银行",
            account_tail="1234",
            transaction_time="2026-11-30 12:30:00",
            direction="outflow",
            amount="128.50",
            merchant="网上消费",
            counterparty="网银支付",
            balance="",
            source_records=[{
                "source_type": "email_attachment_pdf",
                "source_file": "raw_data/bank/工商银行/sample.pdf",
                "page": "1",
            }],
            raw_record={"line": "12:30:00 1234 借 128.50"},
        )
        merged, merge_stats = dedupe_transactions([pdf_row, *csv_rows])

        self.assertEqual(stats["files_seen"], 1)
        self.assertEqual(len(csv_rows), 1)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["counterparty"], "示例收款人")
        self.assertEqual(merged[0]["counterparty_account"], "621700009876")
        self.assertEqual(merged[0]["balance"], "9876.50")
        self.assertEqual(merge_stats["icbc_csv_pdf_enriched"], 1)
        self.assertEqual(
            {source["source_type"] for source in merged[0]["source_records"]},
            {"standalone_bank_csv", "email_attachment_pdf"},
        )


if __name__ == "__main__":
    unittest.main()
