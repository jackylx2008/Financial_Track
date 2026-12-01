from __future__ import annotations

import unittest
from datetime import date
from decimal import Decimal

from flows.modules.personal_fund_pool import build_personal_fund_pool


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
