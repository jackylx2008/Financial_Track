from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from flows.gui.html_workbench import HtmlWorkbenchServer, _log_tag


class HtmlWorkbenchServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.project_root = Path(self.temporary.name)
        (self.project_root / "config.yaml").write_text(
            "llamacpp:\n  base_url: http://user:sample-secret@127.0.0.1:8080/v1\n"
            "  api_key: sample-api-key\n  model: sample-model\n",
            encoding="utf-8",
        )
        self.server = HtmlWorkbenchServer(self.project_root)
        self.base_url = self.server.start()
        self.addCleanup(self.server.close)
        self.addCleanup(self.temporary.cleanup)

    def _get_json(self, path: str, *, authorized: bool = True) -> dict[str, object]:
        url = self.base_url.split("?", 1)[0] + path
        headers = {"Authorization": f"Bearer {self.server.token}"} if authorized else {}
        request = Request(url, headers=headers)
        with urlopen(request, timeout=3) as response:
            return json.loads(response.read().decode("utf-8"))

    def test_home_page_has_workbench_marker_and_api_requires_session(self) -> None:
        with urlopen(self.base_url, timeout=3) as response:
            page = response.read().decode("utf-8")
        self.assertIn("Financial Track · Local Workbench", page)
        self.assertIn('id="fund-pool-page"', page)
        self.assertIn('id="fund-pool-chart"', page)
        self.assertIn("资金池余额走势", page)
        self.assertIn("fund-pool-navigator-selection", page)
        self.assertIn("fund-pool-range-start", page)
        self.assertIn("逐笔资金流水", page)
        with self.assertRaises(HTTPError) as error:
            self._get_json("/api/workflows", authorized=False)
        self.assertEqual(error.exception.code, 403)

    def test_workflow_api_exposes_all_workflows_and_pool_workflow(self) -> None:
        payload = self._get_json("/api/workflows")
        workflows = payload["workflows"]
        self.assertEqual(len(workflows), 11)
        self.assertIn("个人资金池", {item["title"] for item in workflows})
        pool = next(item for item in workflows if item["key"] == "fund_pool")
        self.assertIn("2015-01-01", pool["description"])
        self.assertIn("池余额可正可负", pool["description"])

    def test_review_api_opens_bank_payment_and_order_html_pages(self) -> None:
        folder = self.project_root / "processed_data/normalization"
        folder.mkdir(parents=True)
        for key, filename in (
            ("bank", "bank_transactions_full_review.html"),
            ("payment", "payment_transactions_full_review.html"),
            ("orders", "orders_full_review.html"),
        ):
            with self.subTest(key=key):
                marker = f"demo-{key}-review"
                (folder / filename).write_text(f"<html><body>{marker}</body></html>", encoding="utf-8")
                request = Request(
                    self.base_url.split("?", 1)[0] + "/api/review",
                    data=json.dumps({"key": key}).encode("utf-8"),
                    headers={"Authorization": f"Bearer {self.server.token}", "Content-Type": "application/json"},
                )
                with patch("webbrowser.open_new", return_value=True) as open_browser:
                    with urlopen(request, timeout=3) as response:
                        result = json.loads(response.read().decode("utf-8"))
                self.assertEqual(result["opened"], "true")
                open_browser.assert_called_once_with(result["url"])
                with urlopen(result["url"], timeout=3) as response:
                    self.assertIn(marker, response.read().decode("utf-8"))

    def test_bank_balances_api_date_validation_auth_and_data(self) -> None:
        for path, authorized, code in [
            ("/api/bank-balances?date=2026-01-02", False, 403),
            ("/api/bank-balances?date=bad", True, 400),
            ("/api/bank-balances?date=2026-01-02", True, 404),
        ]:
            with self.subTest(path=path, authorized=authorized), self.assertRaises(HTTPError) as error:
                self._get_json(path, authorized=authorized)
            self.assertEqual(error.exception.code, code)
        folder = self.project_root / "normalized_data"
        folder.mkdir()
        (folder / "bank_transactions.jsonl").write_text(json.dumps({
            "bank_key": "demo", "account_key": "sample", "posting_date": "2026-01-01",
            "balance": "12.34",
        }), encoding="utf-8")
        result = self._get_json("/api/bank-balances?date=2026-01-02")
        self.assertEqual(result["totals"][0]["balance"], "12.34")
        self.assertEqual(result["rows"][0]["date"], "2026-01-01 00:00:00")
        self.server.config["bank_balance_snapshot"] = {"account_rules": [
            {"bank_key": "demo", "account_tail": "sample", "include_in_total": False},
        ]}
        result = self._get_json("/api/bank-balances?date=2026-01-02")
        self.assertEqual(result["totals"], [])
        self.assertEqual(result["rows"], [])

    def test_pool_workflow_has_a_dedicated_home_group(self) -> None:
        asset = Path(__file__).resolve().parents[1] / "flows/gui/workbench_assets/workbench.js"
        source = asset.read_text(encoding="utf-8")
        self.assertIn('{ title: "资金池分析", keys: ["fund_pool"] }', source)

    def test_cleanup_api_lists_targets_and_clears_only_requested_target(self) -> None:
        targets = self._get_json("/api/cleanup/targets")["targets"]
        self.assertEqual(
            {item["key"] for item in targets},
            {"normalized", "email_raw", "pdf_html_review"},
        )

        normalized = self.project_root / "normalized_data"
        derived = [
            self.project_root / "processed_data" / name
            for name in ("normalization", "fund_pool", "ledger", "review")
        ]
        preserved = [self.project_root / "processed_data" / name for name in ("pdf_html_review", "tmp")]
        normalized.mkdir(parents=True)
        for folder in derived + preserved:
            folder.mkdir(parents=True)
        (normalized / "sample.txt").write_text("sample", encoding="utf-8")
        request = Request(
            self.base_url.split("?", 1)[0] + "/api/cleanup",
            data=json.dumps({"target": "normalized"}).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.server.token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urlopen(request, timeout=3) as response:
            result = json.loads(response.read().decode("utf-8"))

        self.assertEqual(result["status"], "cleared")
        self.assertFalse(normalized.exists())
        self.assertTrue(all(not folder.exists() for folder in derived))
        self.assertTrue(all(folder.is_dir() for folder in preserved))

    def test_cleanup_api_clears_pdf_html_review_data(self) -> None:
        pdf_review = self.project_root / "processed_data" / "pdf_html_review"
        pdf_review.mkdir(parents=True)
        (pdf_review / "sample.json").write_text("{}", encoding="utf-8")
        request = Request(
            self.base_url.split("?", 1)[0] + "/api/cleanup",
            data=json.dumps({"target": "pdf_html_review"}).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.server.token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urlopen(request, timeout=3) as response:
            result = json.loads(response.read().decode("utf-8"))

        self.assertEqual(result["status"], "cleared")
        self.assertFalse(pdf_review.exists())

    def test_config_api_never_exposes_configured_secrets(self) -> None:
        payload = self._get_json("/api/config")
        serialized = json.dumps(payload, ensure_ascii=False)
        self.assertIn("AI.env", serialized)
        self.assertNotIn("sample-secret", serialized)
        self.assertNotIn("sample-api-key", serialized)
        self.assertNotIn("sample-model", serialized)
        self.assertNotIn("127.0.0.1:8080", serialized)

    def test_log_color_uses_explicit_severity_before_message_content(self) -> None:
        info = "2026-11-30 16:43:12,158 - INFO - flows.sample - Finished extraction: {'failed': 0}"
        error = "2026-11-30 16:43:12,158 - ERROR - flows.sample - Extraction failed"
        warning = "2026-11-30 16:43:12,158 - WARNING - flows.sample - 1 attachment skipped"

        self.assertEqual(_log_tag(info), "info")
        self.assertEqual(_log_tag(error), "error")
        self.assertEqual(_log_tag(warning), "warning")

    def test_preview_uses_workflow_command_builder(self) -> None:
        body = json.dumps({"workflow": "fund_pool", "values": {}}).encode("utf-8")
        request = Request(
            self.base_url.split("?", 1)[0] + "/api/preview",
            data=body,
            headers={
                "Authorization": f"Bearer {self.server.token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urlopen(request, timeout=3) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertIn("personal_fund_pool.py", payload["command"])
        self.assertIn("processed_data/fund_pool", payload["command"])

    def test_fund_pool_report_api_serves_local_dashboard_data(self) -> None:
        report_path = self.project_root / "processed_data/fund_pool/personal_fund_pool.json"
        report_path.parent.mkdir(parents=True)
        expected = {
            "start_date": "2015-01-01",
            "transactions": [],
            "currencies": [{"currency": "CNY", "months": []}],
        }
        report_path.write_text(json.dumps(expected), encoding="utf-8")

        self.assertEqual(self._get_json("/api/fund-pool"), expected)

    def test_person_fund_search_logs_criteria_and_each_match(self) -> None:
        normalized = self.project_root / "normalized_data"
        normalized.mkdir(parents=True)
        records = [
            {"transaction_id": "match-1", "transaction_time": "2025-01-01 08:00:00", "direction": "inflow",
             "amount": "12.00", "currency": "CNY", "counterparty": "Demo Person", "summary": "转账"},
            {"transaction_id": "match-2", "transaction_time": "2025-01-02", "direction": "outflow",
             "amount": "5.00", "currency": "CNY", "counterparty": "Demo Person", "summary": "还款"},
            {"transaction_id": "no-match", "direction": "outflow", "counterparty": "Other", "summary": "Demo Person"},
        ]
        (normalized / "bank_transactions.jsonl").write_text(
            "\n".join(json.dumps(item, ensure_ascii=False) for item in records), encoding="utf-8")

        result = self.server.person_funds("Demo Person", "asc", "还款")
        messages = [item["message"] for item in self.server.state()["logs"]]
        self.assertEqual(len(result["rows"]), 1)
        self.assertEqual(result["excluded_count"], 1)
        self.assertTrue(any("排除 1 条" in message and "命中 1 条" in message for message in messages))
        self.assertTrue(any("对方名称或对方账号后四位" in message for message in messages))
        self.assertEqual(sum(message.startswith("匹配 ") for message in messages), 1)
        self.assertFalse(any("no-match" in message for message in messages))


if __name__ == "__main__":
    unittest.main()
