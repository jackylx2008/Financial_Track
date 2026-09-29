from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from flows.context import AppContext
from flows.modules.bank_opening_balance import build_bank_opening_balances
from flows.workflows.bank_opening_balance import format_human_summary, generate, run
from logging_config import redact_log_monetary_values


def transaction(
    transaction_id: str,
    timestamp: str,
    direction: str,
    amount: str,
    *,
    balance: str = "",
    bank_key: str = "demo",
    bank_name: str = "示例银行",
    account_tail: str = "1234",
    card_type: str = "借记卡",
    currency: str = "CNY",
) -> dict[str, object]:
    return {
        "transaction_id": transaction_id,
        "flow_hash_sha256": f"hash-{transaction_id}",
        "bank_key": bank_key,
        "bank_name": bank_name,
        "account_key": f"{bank_key}:{account_tail}",
        "account_tail": account_tail,
        "card_type": card_type,
        "transaction_time": timestamp,
        "direction": direction,
        "amount": amount,
        "balance": balance,
        "currency": currency,
        "source_records": [
            {
                "source_file": "sample_statement.pdf",
                "page": 1,
                "row": 2,
                "source_file_sha256": "a" * 64,
            }
        ],
    }


class BankOpeningBalanceTests(unittest.TestCase):
    def test_calculates_forward_from_latest_balance(self) -> None:
        rows = [
            transaction("anchor", "2015-01-01 09:00:00", "inflow", "100", balance="1000"),
            transaction("later-out", "2015-01-01 09:30:00", "outflow", "250"),
        ]

        result = build_bank_opening_balances(rows, cutoff="2015-01-01 10:00:00")
        account = result["accounts"][0]

        self.assertEqual(account["balance"], "750.00")
        self.assertEqual(account["method"], "calculated_forward_from_latest_balance")
        self.assertEqual(account["transactions_applied"], 1)
        self.assertEqual(account["applied_transaction_ids"], ["hash-later-out"])
        self.assertEqual(len(account["baseline_record_sha256"]), 64)

    def test_calculates_backward_from_earliest_balance(self) -> None:
        rows = [
            transaction("deposit", "2015-01-02 09:00:00", "inflow", "300", balance="1300"),
        ]

        result = build_bank_opening_balances(rows, cutoff="2015-01-01 10:00:00")
        account = result["accounts"][0]

        self.assertEqual(account["balance"], "1000.00")
        self.assertEqual(account["method"], "calculated_backward_from_earliest_balance")
        self.assertEqual(account["transactions_applied"], 1)
        self.assertIn("反推值", account["warnings"][0])

    def test_credit_card_uses_email_amount_due_and_positive_card_keeps_sign_rule(self) -> None:
        rows = [
            transaction(
                "credit",
                "2015-01-01 10:00:00",
                "outflow",
                "10",
                balance="800",
                account_tail="1111",
                card_type="信用卡",
            ),
            transaction(
                "positive-card",
                "2015-01-01 10:00:00",
                "inflow",
                "10",
                balance="-600",
                account_tail="2222",
                card_type="贷记卡",
            ),
        ]
        statement_balances = [
            {
                "bank_key": "demo",
                "bank_name": "示例银行",
                "card_type": "信用卡",
                "account_tail": "1111",
                "account_identity": "demo:credit:1111",
                "statement_date": "2015-01-01",
                "period_start": "2014-12-02",
                "period_end": "2015-01-01",
                "currency": "CNY",
                "amount_due": "800",
                "net_balance": "-800",
                "credit_balance": "0",
                "statement_balance_sha256": "b" * 64,
                "source_records": [{"source_type": "email_statement_summary"}],
            }
        ]

        result = build_bank_opening_balances(
            rows,
            cutoff="2015-01-01 23:59:59",
            statement_balances=statement_balances,
        )
        balances = {item["card_type"]: item["balance"] for item in result["accounts"]}

        self.assertEqual(balances["信用卡"], "-800.00")
        self.assertEqual(balances["贷记卡"], "600.00")
        totals = {item["card_type"]: item["balance"] for item in result["institution_totals"]}
        self.assertEqual(totals, {"信用卡": "-800.00", "贷记卡": "600.00"})

    def test_credit_card_pdf_balance_is_not_used_without_email_statement(self) -> None:
        rows = [
            transaction(
                "credit-pdf",
                "2016-01-01 09:00:00",
                "outflow",
                "10",
                balance="-9000",
                card_type="信用卡",
            )
        ]

        result = build_bank_opening_balances(rows, cutoff="2016-01-01 10:00:00")
        account = result["accounts"][0]

        self.assertEqual(account["status"], "missing")
        self.assertIsNone(account["balance"])
        self.assertIn("PDF 流水余额不作为欠款", account["warnings"][0])

    def test_credit_card_uses_january_statement_even_when_cutoff_is_outside_period(self) -> None:
        rows = [
            transaction(
                "cmb-pdf",
                "2016-01-01 09:00:00",
                "outflow",
                "10",
                balance="-9000",
                bank_key="cmb",
                bank_name="招商银行",
                card_type="信用卡",
            )
        ]
        icbc_statement = {
            "bank_key": "icbc",
            "bank_name": "工商银行",
            "account_tail": "5670",
            "account_identity": "icbc:credit:monthly_statement",
            "statement_date": "2016-01-11",
            "period_start": "2015-12-12",
            "period_end": "2016-01-11",
            "currency": "CNY",
            "amount_due": "300",
            "net_balance": "-300",
            "source_records": [],
        }
        result = build_bank_opening_balances(
            rows,
            cutoff="2016-01-01 10:00:00",
            statement_balances=[icbc_statement],
        )
        by_bank = {item["bank_key"]: item for item in result["accounts"]}
        self.assertEqual(by_bank["icbc"]["status"], "available")
        self.assertEqual(by_bank["icbc"]["anchor"]["period_start"], "2015-12-12")
        self.assertEqual(by_bank["cmb"]["status"], "missing")

        outside = build_bank_opening_balances(
            [],
            cutoff="2016-02-01 10:00:00",
            statement_balances=[icbc_statement],
        )
        self.assertEqual(outside["accounts"][0]["balance"], "-300.00")
        self.assertEqual(outside["accounts"][0]["method"], "january_email_statement_snapshot")
        self.assertEqual(outside["accounts"][0]["transactions_applied"], 0)
        legacy = {key: value for key, value in icbc_statement.items() if key not in {
            "period_start", "period_end"
        }}
        without_period = build_bank_opening_balances(
            [],
            cutoff="2016-01-01 10:00:00",
            statement_balances=[legacy],
        )
        self.assertEqual(without_period["accounts"][0]["balance"], "-300.00")
        different_year = build_bank_opening_balances(
            [],
            cutoff="2017-01-01 10:00:00",
            statement_balances=[icbc_statement],
        )
        self.assertEqual(different_year["accounts"], [])
        self.assertEqual(different_year["icbc_credit_ignored_currencies"], ["CNY"])

    def test_credit_card_uses_mail_month_not_statement_period_end(self) -> None:
        january_mail = {
            "bank_key": "icbc",
            "bank_name": "工商银行",
            "account_tail": "5670",
            "statement_date": "2015-12-31",
            "email_date": "2016-01-02",
            "period_start": "2015-12-01",
            "period_end": "2015-12-31",
            "currency": "CNY",
            "amount_due": "200",
            "net_balance": "-200",
        }
        february_mail = {
            **january_mail,
            "statement_date": "2016-01-31",
            "email_date": "2016-02-02",
            "period_start": "2016-01-01",
            "period_end": "2016-01-31",
            "amount_due": "500",
            "net_balance": "-500",
        }

        result = build_bank_opening_balances(
            [],
            cutoff="2016-01-01 10:00:00",
            statement_balances=[january_mail, february_mail],
        )

        self.assertEqual(result["icbc_credit_statement_currencies"], ["CNY"])
        self.assertEqual(result["accounts"][0]["balance"], "-200.00")
        self.assertEqual(result["accounts"][0]["balance_observed_at"], "2015-12-31")
        self.assertEqual(result["accounts"][0]["anchor"]["email_date"], "2016-01-02")

    def test_negative_email_amount_due_becomes_credit_balance_not_debt(self) -> None:
        statement_balances = [
            {
                "bank_key": "icbc",
                "bank_name": "工商银行",
                "card_type": "信用卡",
                "account_tail": "5670",
                "account_identity": "icbc:credit:monthly_statement",
                "statement_date": "2016-01-01",
                "period_start": "2015-12-02",
                "period_end": "2016-01-01",
                "currency": "JPY",
                "amount_due": "-5000",
                "net_balance": "5000",
                "credit_balance": "5000",
                "statement_balance_sha256": "c" * 64,
                "source_records": [{"source_type": "email_statement_summary"}],
            }
        ]

        result = build_bank_opening_balances(
            [],
            cutoff="2016-01-01 23:59:59",
            statement_balances=statement_balances,
        )
        account = result["accounts"][0]

        self.assertEqual(account["balance"], "0.00")
        self.assertEqual(account["credit_balance"], "5000.00")
        self.assertEqual(account["anchor"]["anchor_type"], "email_statement_amount_due")

    def test_shared_credit_cards_are_grouped_by_statement_account(self) -> None:
        rows = [
            transaction(
                "main",
                "2016-01-02 09:00:00",
                "outflow",
                "100",
                balance="-100",
                bank_key="icbc",
                bank_name="工商银行",
                account_tail="2481",
                card_type="信用卡",
            ),
            transaction(
                "supplementary",
                "2016-01-03 09:00:00",
                "outflow",
                "50",
                balance="-150",
                bank_key="icbc",
                bank_name="工商银行",
                account_tail="0789",
                card_type="信用卡",
            ),
        ]
        statement_balances = [
            {
                "bank_key": "icbc",
                "bank_name": "工商银行",
                "account_tail": "5670",
                "account_identity": "icbc:credit:monthly_statement",
                "statement_date": "2016-01-04",
                "period_start": "2015-12-05",
                "period_end": "2016-01-04",
                "currency": "CNY",
                "amount_due": "150",
                "net_balance": "-150",
                "credit_balance": "0",
                "source_records": [{"source_type": "email_statement_summary"}],
            }
        ]

        result = build_bank_opening_balances(
            rows,
            cutoff="2016-01-01 10:00:00",
            statement_balances=statement_balances,
        )

        self.assertEqual(len(result["accounts"]), 1)
        self.assertEqual(result["accounts"][0]["account_tail"], "5670")
        self.assertEqual(result["accounts"][0]["balance"], "-150.00")
        self.assertEqual(result["accounts"][0]["transactions_applied"], 0)

    def test_zero_balance_is_a_valid_observation(self) -> None:
        rows = [transaction("zero", "2015-01-01 10:00:00", "inflow", "1", balance="0")]

        result = build_bank_opening_balances(rows, cutoff="2015-01-01 10:00:00")

        self.assertEqual(result["accounts"][0]["balance"], "0.00")
        self.assertEqual(result["summary"]["accounts_missing"], 0)

    def test_missing_balance_and_invalid_interval_are_reported(self) -> None:
        no_balance = transaction("missing", "2015-01-01", "inflow", "10", account_tail="1111")
        invalid = transaction(
            "invalid",
            "2015-01-01 09:30:00",
            "unknown",
            "20",
            account_tail="2222",
        )
        anchor = transaction(
            "anchor",
            "2015-01-01 09:00:00",
            "inflow",
            "10",
            balance="100",
            account_tail="2222",
        )

        result = build_bank_opening_balances(
            [no_balance, anchor, invalid],
            cutoff="2015-01-01 10:00:00",
        )

        self.assertEqual(result["summary"]["accounts_missing"], 2)
        reasons = [item["warnings"][0] for item in result["missing_items"]]
        self.assertTrue(any("没有可用" in reason for reason in reasons))
        self.assertTrue(any("金额或方向不完整" in reason for reason in reasons))
        self.assertFalse(result["institution_totals"][0]["is_complete"])

    def test_workflow_writes_independent_json_and_missing_summary(self) -> None:
        rows = [transaction("missing", "2015-01-01", "inflow", "10")]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ctx = AppContext(
                project_root=root,
                config={
                    "bank_opening_balance": {
                        "cutoff": "2015-01-01 10:00:00",
                        "output_filename": "opening.json",
                    }
                },
                entry_name="test",
            )
            summary = generate(ctx, rows, "processed_data/normalized")
            output = root / "processed_data/normalized/opening.json"
            payload = json.loads(output.read_text(encoding="utf-8"))

        self.assertEqual(summary["accounts_missing"], 1)
        self.assertEqual(summary["missing_items"][0]["bank_name"], "示例银行")
        self.assertEqual(payload["cutoff"], "2015-01-01 10:00:00")
        self.assertEqual(len(payload["missing_items"]), 1)

    def test_human_summary_lists_available_missing_and_totals(self) -> None:
        rows = [
            transaction(
                "available",
                "2015-01-01 10:00:00",
                "inflow",
                "10",
                balance="500",
                account_tail="1111",
            ),
            transaction(
                "missing",
                "2015-01-01 10:00:00",
                "inflow",
                "10",
                account_tail="2222",
            ),
        ]
        with tempfile.TemporaryDirectory() as directory:
            ctx = AppContext(
                project_root=Path(directory),
                config={"bank_opening_balance": {"output_filename": "opening.json"}},
                entry_name="test",
            )
            summary = generate(ctx, rows, "output")

        text = format_human_summary(summary)
        self.assertIn("已统计到的银行及卡片（1 项）", text)
        self.assertIn("示例银行｜借记卡｜账户尾号 1111｜CNY｜最终余额 500.00", text)
        self.assertIn("未统计到的银行及卡片（1 项）", text)
        self.assertIn("账户尾号 2222", text)
        self.assertIn("按银行、卡片类型及币种汇总", text)
        self.assertIn("示例银行｜借记卡｜CNY｜最终余额 500.00", text)
        self.assertIn("不完整（统计到 1/2 个账户）", text)
        self.assertNotIn('{"', text)

    def test_cutoff_override_drives_auto_output_filename(self) -> None:
        rows = [
            transaction(
                "available",
                "2017-02-03 04:05:06",
                "inflow",
                "10",
                balance="500",
            )
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ctx = AppContext(
                project_root=root,
                config={"bank_opening_balance": {"output_filename": "auto"}},
                entry_name="test",
            )
            summary = generate(
                ctx,
                rows,
                "output",
                cutoff="2017-02-03 04:05:06",
            )
            output = root / "output/bank_opening_balances_2017-02-03_040506.json"

            self.assertTrue(output.is_file())
            self.assertEqual(summary["cutoff"], "2017-02-03 04:05:06")
            self.assertEqual(summary["output"], str(output))

    def test_standalone_workflow_reads_credit_statement_sidecar(self) -> None:
        credit_pdf = transaction(
            "credit-pdf",
            "2016-01-01 09:00:00",
            "outflow",
            "100",
            balance="-9999",
            bank_key="icbc",
            bank_name="工商银行",
            account_tail="2481",
            card_type="信用卡",
        )
        statement_balance = {
            "bank_key": "icbc",
            "bank_name": "工商银行",
            "account_tail": "5670",
            "account_identity": "icbc:credit:monthly_statement",
            "statement_date": "2016-01-01",
            "period_start": "2015-12-02",
            "period_end": "2016-01-01",
            "currency": "CNY",
            "amount_due": "300",
            "net_balance": "-300",
            "credit_balance": "0",
            "source_records": [{"source_type": "email_statement_summary"}],
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_path = root / "input.jsonl"
            input_path.write_text(json.dumps(credit_pdf, ensure_ascii=False) + "\n", encoding="utf-8")
            sidecar = root / "statement_balances.json"
            sidecar.write_text(
                json.dumps([statement_balance], ensure_ascii=False),
                encoding="utf-8",
            )
            ctx = AppContext(
                project_root=root,
                config={"bank_opening_balance": {"output_filename": "opening.json"}},
                entry_name="test",
            )

            summary = run(
                ctx,
                input_path,
                "output",
                cutoff="2016-01-01 23:59:59",
                statement_balances_path=sidecar,
            )
            payload = json.loads((root / "output/opening.json").read_text(encoding="utf-8"))

        self.assertEqual(summary["accounts_available"], 1)
        self.assertEqual(payload["accounts"][0]["balance"], "-300.00")
        self.assertEqual(payload["accounts"][0]["account_tail"], "5670")

    def test_standalone_workflow_reads_email_when_sidecar_is_missing(self) -> None:
        credit_pdf = transaction(
            "credit-pdf",
            "2016-01-01 20:00:00",
            "outflow",
            "100",
            balance="-9999",
            bank_key="icbc",
            bank_name="工商银行",
            account_tail="2481",
            card_type="信用卡",
        )
        email_text = """中国工商银行信用卡对账单
账单周期 2015年12月12日 至 2016年01月11日 对账单生成日 2016年01月12日
需 还 款 明 细
5670(牡丹贷记卡) 人民币(本位币) 300.00/RMB 30.00/RMB 50,000.00/RMB
本 期 交 易 汇 总
"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_path = root / "input.jsonl"
            foreign_pdf = transaction(
                "foreign-pdf",
                "2016-01-02 12:00:00",
                "outflow",
                "80",
                bank_key="icbc",
                bank_name="工商银行",
                account_tail="0789",
                card_type="信用卡",
                currency="GBP",
            )
            input_path.write_text(
                "\n".join(json.dumps(row, ensure_ascii=False) for row in (credit_pdf, foreign_pdf))
                + "\n",
                encoding="utf-8",
            )
            body_path = root / "sample_body.txt"
            body_path.write_text(email_text, encoding="utf-8")
            records_path = root / "sample_records.jsonl"
            records_path.write_text(
                json.dumps(
                    {
                        "bank_key": "icbc",
                        "sent_at": "2016-01-12T11:00:00+08:00",
                        "body_text_file": str(body_path),
                        "source_file": str(root / "sample.eml"),
                    },
                    ensure_ascii=False,
                ) + "\n",
                encoding="utf-8",
            )
            ctx = AppContext(
                project_root=root,
                config={"bank_opening_balance": {"output_filename": "opening.json"}},
                entry_name="test",
            )
            summary = run(
                ctx,
                input_path,
                "output",
                cutoff="2016-01-01 10:00:00",
                statement_balances_path=root / "missing_sidecar.json",
                email_records_path=records_path,
            )
            payload = json.loads((root / "output/opening.json").read_text(encoding="utf-8"))

        self.assertEqual(summary["accounts_available"], 1)
        self.assertEqual(summary["icbc_credit_statement_currencies"], ["CNY"])
        self.assertEqual(summary["icbc_credit_ignored_currencies"], ["GBP"])
        self.assertEqual(len(payload["accounts"]), 1)
        self.assertEqual(payload["accounts"][0]["balance"], "-300.00")
        self.assertEqual(payload["accounts"][0]["transactions_applied"], 0)
        self.assertEqual(payload["accounts"][0]["balance_observed_at"], "2016-01-12")
        self.assertEqual(payload["accounts"][0]["method"], "january_email_statement_snapshot")
        self.assertEqual(payload["accounts"][0]["anchor"]["period_end"], "2016-01-11")
        self.assertEqual(payload["credit_statement_source"], str(records_path))
        report = format_human_summary(summary)
        self.assertIn("邮件应还款额 300.00 CNY", report)
        self.assertIn("一月账单负债余额 -300.00", report)
        self.assertIn("未使用区间交易计算", report)
        self.assertNotIn("区间净变动金额", report)
        persisted = redact_log_monetary_values(report)
        for amount in ("300.00", "-300.00"):
            self.assertNotIn(amount, persisted)
        self.assertIn("邮件应还款额 3**.*0 CNY", persisted)
        self.assertIn("2016-01-12", persisted)

    def test_rejects_invalid_cutoff_and_output_filename(self) -> None:
        with self.assertRaisesRegex(ValueError, "ISO 日期时间"):
            build_bank_opening_balances([], cutoff="not-a-date")
        with tempfile.TemporaryDirectory() as directory:
            ctx = AppContext(
                project_root=Path(directory),
                config={"bank_opening_balance": {"output_filename": "../outside.json"}},
                entry_name="test",
            )
            with self.assertRaisesRegex(ValueError, "单个 JSON 文件名"):
                generate(ctx, [], "output")


if __name__ == "__main__":
    unittest.main()
