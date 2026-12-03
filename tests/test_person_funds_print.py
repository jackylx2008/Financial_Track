from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import fitz
from playwright.sync_api import Error, sync_playwright


ASSETS = Path(__file__).resolve().parents[1] / "flows/gui/workbench_assets"


class PersonFundsPrintTests(unittest.TestCase):
    def test_print_current_results_as_landscape_a4_with_repeated_headers(self) -> None:
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch(channel="chrome", headless=True)
            except Error:
                try:
                    browser = playwright.chromium.launch(headless=True)
                except Error as exc:
                    self.skipTest(f"Chrome/Chromium is required for print rendering: {exc}")
            with browser:
                page = browser.new_page()
                page.set_content((ASSETS / "index.html").read_text(encoding="utf-8"))
                source = (ASSETS / "workbench.js").read_text(encoding="utf-8").replace(
                    'document.addEventListener("DOMContentLoaded", init);',
                    'globalThis.printTest = { renderPersonRows, printPersonFunds, bind };',
                )
                page.add_script_tag(content=source)
                page.evaluate("printTest.bind(); document.querySelector('#person-funds-page').hidden = false")
                page.evaluate("printTest.renderPersonRows([])")
                self.assertTrue(page.locator("#person-print").is_disabled())
                page.evaluate("""() => {
                    const rows = Array.from({length: 95}, (_, i) => ({
                        date: '2026-01-01 12:34:56', person: '示例人员 <demo>',
                        direction: i % 2 ? 'inflow' : 'outflow', amount: '12345.67', currency: 'CNY',
                        summary: `示例摘要 ${i + 1} & <script>demo</script> ` + '长摘要测试'.repeat(8),
                        our_account: '示例银行 / 1234', counterparty_account: '5678', entry_id: `demo-${i}`,
                        source_files: [
                            {index: 0, is_pdf: true, file_name: 'sample.pdf', page: i + 1},
                            {index: 1, is_pdf: false, file_name: 'sample.xlsx', row: i + 2},
                        ],
                    }));
                    printTest.renderPersonRows(rows);
                    // Editing the filter does not change the already displayed result snapshot.
                    document.querySelector('#person-name').value = '未执行的新检索';
                    const open = window.open.bind(window);
                    window.open = (...args) => {
                        const popup = open(...args);
                        popup.print = () => { popup.printCalled = true; };
                        return popup;
                    };
                }""")
                self.assertFalse(page.locator("#person-print").is_disabled())
                with page.expect_popup() as opened:
                    page.locator("#person-print").click(force=True)
                popup = opened.value
                popup.wait_for_function("window.printCalled === true")
                self.assertEqual(popup.locator("tbody tr").count(), 95)
                self.assertEqual(popup.locator("button, a, script, iframe").count(), 0)
                self.assertNotIn("session=", popup.content())
                self.assertIn("示例人员 <demo>", popup.locator("tbody").inner_text())
                with tempfile.TemporaryDirectory() as temporary:
                    pdf_path = Path(temporary) / "sample.pdf"
                    popup.pdf(path=str(pdf_path), prefer_css_page_size=True)
                    with fitz.open(pdf_path) as pdf:
                        self.assertGreater(len(pdf), 1)
                        for sheet in pdf:
                            self.assertAlmostEqual(sheet.rect.width, 841.89, delta=1)
                            self.assertAlmostEqual(sheet.rect.height, 595.28, delta=1)
                            for header in ("日期时间", "人员", "类型", "金额", "摘要", "定位位置"):
                                self.assertIn(header, sheet.get_text())
                        text = "".join(sheet.get_text() for sheet in pdf)
                        self.assertIn("第 95 页", text)
                        self.assertIn("第 96 行", text)
                        self.assertIn("12,345.67", text)
                popup.close()
                page.evaluate("window.open = () => null; printTest.printPersonFunds()")
                self.assertIn("拦截", page.locator("#toast").inner_text())
                page.evaluate("printTest.renderPersonRows([])")
                self.assertTrue(page.locator("#person-print").is_disabled())
                page.evaluate("printTest.printPersonFunds()")
                self.assertIn("请先检索", page.locator("#toast").inner_text())


if __name__ == "__main__":
    unittest.main()
