from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from flows.context import AppContext
from flows.modules.bank_opening_balance import build_bank_opening_balances
from flows.workflows.bank_opening_balance import format_human_summary, generate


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

    def test_applies_requested_credit_and_positive_card_signs(self) -> None:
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

        result = build_bank_opening_balances(rows, cutoff="2015-01-01 10:00:00")
        balances = {item["card_type"]: item["balance"] for item in result["accounts"]}

        self.assertEqual(balances["信用卡"], "-800.00")
        self.assertEqual(balances["贷记卡"], "600.00")
        totals = {item["card_type"]: item["balance"] for item in result["institution_totals"]}
        self.assertEqual(totals, {"信用卡": "-800.00", "贷记卡": "600.00"})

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
