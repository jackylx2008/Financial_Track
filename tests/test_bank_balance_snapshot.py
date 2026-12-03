from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from flows.modules.bank_balance_snapshot import load_bank_balance_snapshot


class BankBalanceSnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "sample.jsonl"

    def query(self, rows: list[dict], day: str = "2026-01-02", rules=None) -> dict:
        self.path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
        return load_bank_balance_snapshot(self.path, day, rules)

    def entry(self, time: str, balance: str = "100.10", **kwargs) -> dict:
        return dict(bank_key="demo", account_key="sample:1111", transaction_time=time,
                    balance=balance, **kwargs)

    def test_latest_per_account_end_of_day_and_decimal_totals(self) -> None:
        rows = [
            self.entry("2026-01-02 23:59:59", "0.20"),
            self.entry("2026-01-02 00:00:00", "10"),
            self.entry("2026-01-03 00:00:00", "999"),
            {**self.entry("2026-01-01", "0.10"), "account_key": "sample:2222"},
            {**self.entry("2026-01-01", "-5.00"), "currency": "USD"},
            {**self.entry("2026-01-01", "100"), "bank_key": "wechat"},
        ]
        result = self.query(rows)
        self.assertEqual(len(result["rows"]), 3)
        self.assertEqual(result["totals"], [
            {"currency": "CNY", "balance": "0.30", "missing_count": 0},
            {"currency": "USD", "balance": "-5.00", "missing_count": 0},
        ])

    def test_missing_latest_balance_does_not_use_older_balance(self) -> None:
        result = self.query([self.entry("2026-01-01"), self.entry("2026-01-02", "")])
        self.assertIsNone(result["rows"][0]["balance"])
        self.assertEqual(result["totals"][0]["missing_count"], 1)

    def test_same_timestamp_uses_last_entry_and_retains_zero(self) -> None:
        result = self.query([self.entry("2026-01-02"), self.entry("2026-01-02", "0")])
        self.assertEqual(result["rows"][0]["balance"], "0")

    def test_posting_date_fallback_invalid_dates_and_timezone(self) -> None:
        result = self.query([
            {**self.entry(""), "posting_date": "2026-01-01"},
            self.entry("invalid"),
            self.entry("2026-01-02T16:00:00+00:00", "999"),
        ])
        self.assertEqual(result["rows"][0]["balance"], "100.10")
        self.assertEqual(result["invalid_date_count"], 1)

    def test_nonfinite_balance_is_missing(self) -> None:
        for value in ("NaN", "Infinity", "bad", None):
            with self.subTest(value=value):
                self.assertIsNone(self.query([self.entry("2026-01-01", value)])["rows"][0]["balance"])

    def test_empty_and_before_first_record(self) -> None:
        self.assertEqual(self.query([])["rows"], [])
        self.assertEqual(self.query([self.entry("2026-02-01")])["totals"], [])

    def test_invalid_query_date_and_corrupt_data(self) -> None:
        for value in ("", "2026-02-30", "20260102"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.query([], value)
        self.path.write_text("not json", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "第 1 行"):
            load_bank_balance_snapshot(self.path, "2026-01-02")

    def test_missing_file(self) -> None:
        with self.assertRaises(FileNotFoundError):
            load_bank_balance_snapshot(self.path, "2026-01-02")

    def test_credit_exclusion_and_debit_currency_limit_hide_rows_and_filter_totals(self) -> None:
        rules = [
            {"bank_key": "demo", "account_tail": "1111", "include_in_total": False,
             "reason": "信用卡不计入余额"},
            {"bank_key": "demo", "account_tail": "2222", "currencies": ["CNY"]},
        ]
        rows = [
            self.entry("2026-01-01", "500"),
            {**self.entry("2026-01-01", ""), "currency": "USD"},
            {**self.entry("2026-01-01", "200"), "account_key": "demo:2222", "currency": "RMB"},
            {**self.entry("2026-01-01", "300"), "account_key": "demo:2222", "currency": "USD"},
            {**self.entry("2026-01-01", "400"), "account_key": "demo:2222", "currency": "JPY"},
            {**self.entry("2026-01-01", "40"), "bank_key": "other"},
        ]
        result = self.query(rows, rules=rules)
        self.assertEqual(len(result["rows"]), 2)
        self.assertEqual({(row["account"], row["currency"]) for row in result["rows"]},
                         {("demo:2222", "CNY"), ("sample:1111", "CNY")})
        self.assertEqual(result["totals"], [{"currency": "CNY", "balance": "240", "missing_count": 0}])

    def test_account_tail_field_applies_rules_even_with_legacy_key(self) -> None:
        result = self.query([self.entry("2026-01-01", account_tail="3333")], rules=[
            {"bank_key": "demo", "account_tail": "3333", "include_in_total": False},
        ])
        self.assertEqual(result["totals"], [])
        self.assertEqual(result["rows"], [])

    def test_invalid_rules_fail_explicitly(self) -> None:
        for rules in ({}, [None], [{}], [{"bank_key": "demo", "account_tail": "1111", "include_in_total": "false"}],
                      [{"bank_key": "demo", "account_tail": "1111", "currencies": "CNY"}]):
            with self.subTest(rules=rules), self.assertRaises(ValueError):
                self.query([], rules=rules)
