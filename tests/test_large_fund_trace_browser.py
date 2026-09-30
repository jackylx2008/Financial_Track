"""可选浏览器集成测试：RUN_FUND_TRACE_BROWSER_TESTS=1，仅使用临时示例数据。"""

from __future__ import annotations

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

from flows.modules.large_fund_trace import build_large_fund_trace
from flows.modules.large_fund_trace_html import write_large_fund_trace_html
from tests.test_large_fund_trace import baseline, chain_sample, transaction


@unittest.skipUnless(
    os.environ.get("RUN_FUND_TRACE_BROWSER_TESTS") == "1" and importlib.util.find_spec("playwright"),
    "浏览器集成测试需显式启用，并安装 Playwright 及浏览器",
)
class LargeFundTraceBrowserTests(unittest.TestCase):
    def test_real_browser_compares_models_zoom_and_node_details(self):
        from playwright.sync_api import sync_playwright

        rows = [transaction("in", "2020-01-02", "inflow", 60000), transaction("out", "2020-01-03", "outflow", 80000)]
        trace = build_large_fund_trace(rows, opening_balances=baseline())
        with tempfile.TemporaryDirectory() as directory, sync_playwright() as playwright:
            path = Path(directory) / "sample.html"
            write_large_fund_trace_html(trace, path)
            browser = playwright.chromium.launch(channel="msedge" if os.name == "nt" else None, headless=True)
            try:
                page = browser.new_page(viewport={"width": 1800, "height": 1000})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(path.as_uri())
                self.assertEqual(page.locator(".flow-item").count(), 1)
                page.locator(".flow-item").filter(has_text="80,000.00").click()
                self.assertTrue(page.locator("#modal").is_visible())
                self.assertEqual(page.locator(".scenario").count(), 2)
                self.assertIn("32,000.00", page.locator(".scenario").nth(0).inner_text())
                self.assertIn("20,000.00", page.locator(".scenario").nth(1).inner_text())
                graph = page.locator(".trace-map").first
                old_width = graph.locator("svg").evaluate("el => el.style.width")
                graph.hover()
                page.keyboard.down("Control")
                page.mouse.wheel(0, -200)
                page.keyboard.up("Control")
                page.wait_for_timeout(100)
                self.assertNotEqual(old_width, graph.locator("svg").evaluate("el => el.style.width"))
                page.locator(".graph-node.selected").first.click()
                self.assertIn("流水标识", page.locator("#nodeDetail").inner_text())
                page.select_option("#depth", "12")
                self.assertEqual(page.locator(".scenario").count(), 2)
                visual_dir = os.environ.get("FUND_TRACE_TEST_VISUAL_DIR")
                if visual_dir:
                    destination = Path(visual_dir).resolve()
                    self.assertTrue(destination.is_relative_to(Path(tempfile.gettempdir()).resolve()))
                    destination.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(destination / "fund_trace_comparison.png"))
                page.click("#close")
                page.fill("#search", "no_such_sample")
                self.assertTrue(page.locator("#empty").is_visible())
                self.assertEqual(errors, [])
            finally:
                browser.close()

    def test_real_browser_multihop_chain_includes_daily_spending_and_retention(self):
        from playwright.sync_api import sync_playwright

        rows, opening = chain_sample()
        trace = build_large_fund_trace(rows, opening_balances=opening)
        with tempfile.TemporaryDirectory() as directory, sync_playwright() as playwright:
            path = Path(directory) / "sample_chain.html"
            write_large_fund_trace_html(trace, path)
            browser = playwright.chromium.launch(channel="msedge" if os.name == "nt" else None, headless=True)
            try:
                page = browser.new_page(viewport={"width": 1800, "height": 1000})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(path.as_uri())
                self.assertEqual(page.locator(".flow-item").count(), 1)
                self.assertEqual(page.locator(".flow-item .chain-node").count(), 4)
                self.assertEqual(page.locator(".flow-item .graph-edge").count(), 3)
                page.select_option("#direction", "inflow")
                page.locator(".flow-item").filter(has_text="100,000.00").click()
                self.assertIn("4 笔大额流水", page.locator("#modalTitle").inner_text())
                self.assertEqual(page.locator("#chainOverview .chain-node").count(), 4)
                for pane in page.locator(".scenario").all():
                    text = pane.inner_text()
                    self.assertIn("80,000.00", text)
                    self.assertIn("5,000.00", text)
                    self.assertIn("15,000.00", text)
                    self.assertIn("账户剩余", text)
                self.assertEqual(errors, [])
            finally:
                browser.close()

    def test_real_browser_candidate_chain_keeps_four_nodes_and_pending_marker(self):
        from playwright.sync_api import sync_playwright

        rows, opening = chain_sample()
        for row in rows:
            row.pop("account_full_name", None)
            row.pop("counterparty_account", None)
        rows[1]["summary"] = "跨行汇款"
        rows[2]["summary"] = "跨行转账"
        trace = build_large_fund_trace(rows, opening_balances=opening)
        with tempfile.TemporaryDirectory() as directory, sync_playwright() as playwright:
            path = Path(directory) / "sample_pending_chain.html"
            write_large_fund_trace_html(trace, path)
            browser = playwright.chromium.launch(channel="msedge" if os.name == "nt" else None, headless=True)
            try:
                page = browser.new_page(viewport={"width": 1800, "height": 1000})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(path.as_uri())
                self.assertEqual(page.locator(".flow-item").count(), 1)
                self.assertIn("含 1 处待确认连接", page.locator(".flow-item").inner_text())
                self.assertFalse(page.locator("#moreRows").is_visible())
                page.select_option("#direction", "outflow")
                self.assertEqual(page.locator(".flow-item .chain-node").count(), 4)
                page.select_option("#sort", "time-asc")
                page.locator(".flow-item").click()
                self.assertEqual(page.locator("#chainOverview .chain-node").count(), 4)
                self.assertEqual(page.locator(".scenario .graph-edge.transfer_candidate").count(), 2)
                page.locator('#chainOverview [data-node-id="sample_pay"]').click()
                self.assertIn("80,000.00", page.locator("#modalTitle").inner_text())
                self.assertEqual(page.locator("#chainOverview .chain-node").count(), 4)
                visual_dir = os.environ.get("FUND_TRACE_TEST_VISUAL_DIR")
                if visual_dir:
                    destination = Path(visual_dir).resolve()
                    self.assertTrue(destination.is_relative_to(Path(tempfile.gettempdir()).resolve()))
                    destination.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(destination / "fund_chain_pending.png"))
                    page.click("#close")
                    page.screenshot(path=str(destination / "fund_chain_list.png"))
                self.assertEqual(errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
