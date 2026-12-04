from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

from flows.context import AppContext
from flows.modules.personal_fund_pool import build_personal_fund_pool
from flows.workflows.personal_fund_pool import run


def record(
    identity: str,
    day: str,
    *,
    account: str = "demo:1111",
    tail: str = "1111",
    direction: str = "inflow",
    amount: str = "0.00",
    balance: str = "",
    bank: str = "demo_bank",
    counterparty_account: str = "",
    merchant: str = "示例商户",
    summary: str = "示例流水",
    currency: str = "CNY",
) -> dict[str, object]:
    return {
        "transaction_id": identity,
        "bank_key": bank,
        "bank_name": "示例银行",
        "account_key": account,
        "account_tail": tail,
        "transaction_time": f"{day} 12:00:00",
        "posting_date": day,
        "direction": direction,
        "amount": amount,
        "signed_amount": amount if direction == "inflow" else f"-{amount}",
        "balance": balance,
        "currency": currency,
        "counterparty_account": counterparty_account,
        "merchant": merchant,
        "summary": summary,
        "raw_record": {},
        "source_records": [],
    }


class PersonalFundPoolTests(unittest.TestCase):
    def test_first_later_balance_seeds_pool_without_repeating_covered_flows(self) -> None:
        first = record("first", "2020-02-02", direction="outflow", amount="20", balance="80")
        later = record("later", "2020-02-02", direction="inflow", amount="5", balance="85")
        first["transaction_time"] = "2020-02-02 09:00:00"
        later["transaction_time"] = "2020-02-02 10:00:00"
        result = build_personal_fund_pool(
            [later, record("before", "2020-01-31", balance="999"), first,
             record("missing", "2020-02-01", direction="outflow", amount="10", balance="invalid"),
             record("next", "2020-02-03", direction="outflow", amount="3")],
            start_date=date(2020, 2, 1), as_of_date=date(2020, 2, 4),
        )

        cny = result["currencies"][0]
        self.assertEqual(cny["initial_balance"], Decimal("80"))
        self.assertEqual(cny["closing_balance"], Decimal("82"))
        self.assertEqual(cny["accounts_with_start_balance"], 1)
        self.assertEqual(cny["accounts_without_start_balance"], 0)
        account = cny["start_balance_by_account"][0]
        self.assertFalse(account["balance_found_on_start_date"])
        self.assertEqual(account["balance_record_date"], "2020-02-02")
        self.assertEqual([item["balance"] for item in cny["daily_balances"]],
                         [Decimal("80"), Decimal("85"), Decimal("82"), Decimal("82")])
        self.assertEqual(cny["months"][0]["opening_balance"], Decimal("80"))
        self.assertEqual(cny["months"][0]["net_flow"], Decimal("2"))
        rows = {item["transaction_id"]: item for item in result["transactions"]}
        self.assertFalse(rows["first"]["pool_included"])
        self.assertEqual(rows["later"]["pool_amount"], Decimal("5"))

    def test_fallback_is_independent_per_account_and_only_cny_is_included(self) -> None:
        result = build_personal_fund_pool(
            [record("a-start", "2015-01-01", balance="100"),
             record("a-later", "2015-01-02", balance="120", amount="20"),
             record("b-later", "2015-01-03", account="demo:2222", tail="2222", balance="50", amount="10"),
             record("usd", "2015-01-04", currency="USD", balance="30", amount="5")],
            as_of_date=date(2015, 1, 5),
        )
        currencies = {item["currency"]: item for item in result["currencies"]}
        self.assertEqual(currencies["CNY"]["initial_balance"], Decimal("150"))
        self.assertEqual(currencies["CNY"]["closing_balance"], Decimal("170"))
        self.assertEqual(set(currencies), {"CNY"})
        self.assertTrue(all(item["currency"] == "CNY" for item in result["transactions"]))
        self.assertNotIn("usd", {item["transaction_id"] for item in result["transactions"]})

    def test_only_foreign_currency_records_produce_empty_pool(self) -> None:
        result = build_personal_fund_pool(
            [record("usd", "2015-01-01", currency="USD", balance="100"),
             record("hkd", "2015-01-02", currency="HKD", amount="50")],
            as_of_date=date(2015, 1, 3),
        )
        self.assertEqual(result["currencies"], [])
        self.assertEqual(result["transactions"], [])

    def test_missing_currency_retains_default_cny_behavior(self) -> None:
        row = record("default", "2015-01-02", balance="100", currency="")
        result = build_personal_fund_pool([row], as_of_date=date(2015, 1, 3))
        self.assertEqual(result["currencies"][0]["currency"], "CNY")
        self.assertEqual(result["currencies"][0]["initial_balance"], Decimal("100"))

    def test_zero_balance_is_valid_and_missing_balances_are_skipped(self) -> None:
        result = build_personal_fund_pool(
            [record("empty", "2015-01-02", amount="10"),
             record("zero", "2015-01-03", balance="0", amount="20"),
             record("next", "2015-01-04", balance="5", amount="5")],
            as_of_date=date(2015, 1, 4),
        )
        cny = result["currencies"][0]
        self.assertEqual(cny["initial_balance"], Decimal("0"))
        self.assertEqual(cny["closing_balance"], Decimal("5"))
        self.assertEqual(cny["accounts_without_start_balance"], 0)
        self.assertEqual(cny["start_balance_by_account"][0]["balance_record_date"], "2015-01-03")

    def test_payment_accounts_are_absent_from_pool_even_with_balances(self) -> None:
        for bank in ("alipay", "wechat"):
            with self.subTest(bank=bank):
                payment = record("payment", "2015-01-02", bank=bank, balance="100", amount="10",
                                 account=f"{bank}:2222", tail="2222")
                result = build_personal_fund_pool([payment], as_of_date=date(2015, 1, 3))
                self.assertEqual(result["currencies"], [])
                self.assertEqual(result["transactions"], [])
                mixed = build_personal_fund_pool(
                    [record("bank-start", "2015-01-01", balance="50"), payment],
                    as_of_date=date(2015, 1, 3),
                )
                cny = mixed["currencies"][0]
                self.assertEqual(cny["initial_balance"], Decimal("50"))
                self.assertEqual(cny["closing_balance"], Decimal("50"))
                self.assertEqual(cny["accounts_without_start_balance"], 0)
                self.assertEqual([item["account_key"] for item in cny["start_balance_by_account"]],
                                 ["demo:1111"])
                self.assertEqual([item["transaction_id"] for item in mixed["transactions"]], ["bank-start"])

    def test_workflow_reads_only_bank_records(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            normalized = root / "normalized"
            normalized.mkdir()
            (normalized / "bank_transactions.jsonl").write_text(
                json.dumps(record("bank-start", "2015-01-01", balance="50")), encoding="utf-8",
            )
            # An invalid payment file must not affect a bank-only workflow.
            (normalized / "payment_transactions.jsonl").write_text("invalid json", encoding="utf-8")
            summary = run(AppContext(root, {}, "demo"), "normalized", "output")
            self.assertEqual(summary["input_transactions"], 1)
            report = json.loads(Path(summary["json"]).read_text(encoding="utf-8"))
            self.assertEqual(report["currencies"][0]["initial_balance"], "50.00")

    def test_daily_balances_start_at_snapshot_and_carry_forward_through_as_of_date(self) -> None:
        result = build_personal_fund_pool(
            [
                record("start", "2015-01-01", balance="100.00"),
                record("out", "2015-01-03", direction="outflow", amount="30.00"),
                record("in", "2015-01-05", direction="inflow", amount="10.00"),
            ],
            as_of_date=date(2015, 1, 6),
        )

        daily = result["currencies"][0]["daily_balances"]
        self.assertEqual(
            [item["date"] for item in daily],
            [
                "2015-01-01",
                "2015-01-02",
                "2015-01-03",
                "2015-01-04",
                "2015-01-05",
                "2015-01-06",
            ],
        )
        self.assertEqual(
            [item["balance"] for item in daily],
            [
                Decimal("100.00"), Decimal("100.00"), Decimal("70.00"),
                Decimal("70.00"), Decimal("80.00"), Decimal("80.00"),
            ],
        )

    def test_start_day_balances_are_summed_and_start_day_flows_are_not_repeated(self) -> None:
        rows = [
            record("start-a", "2015-01-01", balance="100.00"),
            record("start-a-later", "2015-01-01", direction="outflow", amount="20.00", balance="80.00"),
            record("start-b", "2015-01-01", account="demo:2222", tail="2222", balance="50.00"),
            record("next-day", "2015-01-02", direction="outflow", amount="30.00"),
        ]

        result = build_personal_fund_pool(rows)

        cny = result["currencies"][0]
        self.assertEqual(cny["initial_balance"], Decimal("130.00"))
        self.assertEqual(cny["months"][0]["closing_balance"], Decimal("100.00"))
        self.assertEqual(cny["start_balance_by_account"][0]["balance_found_on_start_date"], True)
        start_row = next(item for item in result["transactions"] if item["transaction_id"] == "start-a")
        self.assertIn("示例银行", start_row["account"])
        self.assertEqual(start_row["summary"], "示例流水")
        self.assertIn("基准日余额", start_row["pool_reason"])

    def test_missing_start_balance_defaults_to_zero_and_pool_can_be_negative(self) -> None:
        result = build_personal_fund_pool(
            [record("out", "2015-01-02", direction="outflow", amount="35.50")]
        )

        cny = result["currencies"][0]
        self.assertEqual(cny["accounts_without_start_balance"], 1)
        self.assertEqual(cny["closing_balance"], Decimal("-35.50"))

    def test_equal_credit_card_refund_pair_is_kept_but_excluded(self) -> None:
        result = build_personal_fund_pool(
            [
                record("card-out", "2015-01-02", direction="outflow", amount="88.00", bank="cmb"),
                record("card-refund", "2015-01-05", direction="inflow", amount="88.00", bank="cmb", summary="示例商户退款"),
            ]
        )

        rows = {item["transaction_id"]: item for item in result["transactions"]}
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows["card-out"]["pool_included"], False)
        self.assertEqual(rows["card-refund"]["pool_included"], False)
        self.assertEqual(result["currencies"][0]["closing_balance"], Decimal("0"))

    def test_different_amount_credit_card_refund_keeps_both_signed_flows(self) -> None:
        result = build_personal_fund_pool(
            [
                record("card-out", "2015-01-02", direction="outflow", amount="100.00", bank="cmb"),
                record("card-refund", "2015-01-05", direction="inflow", amount="30.00", bank="cmb", summary="示例商户退款"),
            ]
        )

        rows = {item["transaction_id"]: item for item in result["transactions"]}
        self.assertEqual(rows["card-out"]["pool_amount"], Decimal("-100.00"))
        self.assertEqual(rows["card-refund"]["pool_amount"], Decimal("30.00"))
        self.assertEqual(result["currencies"][0]["closing_balance"], Decimal("-70.00"))

    def test_reciprocal_internal_transfer_is_excluded_even_when_amounts_differ(self) -> None:
        result = build_personal_fund_pool(
            [
                record(
                    "transfer-out", "2015-01-02", account="bank-a:1111", direction="outflow",
                    amount="100.00", counterparty_account="****2222",
                ),
                record(
                    "transfer-in", "2015-01-03", account="bank-b:2222", tail="2222", direction="inflow",
                    amount="99.00", counterparty_account="****1111",
                ),
            ]
        )

        self.assertTrue(all(not item["pool_included"] for item in result["transactions"]))
        self.assertEqual(result["currencies"][0]["closing_balance"], Decimal("0"))


if __name__ == "__main__":
    unittest.main()
