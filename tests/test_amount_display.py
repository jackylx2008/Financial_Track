import copy
import json
import shutil
import subprocess
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from flows.modules.amount_display import format_amount
from flows.modules.bank_transaction_full_review_html import _format_cents, _review_row
from flows.modules.ledger_quality_report import build_ledger_quality_report
from flows.modules.order_review_html import write_order_review_html


class AmountDisplayTests(unittest.TestCase):
    def test_amounts_include_grouping_and_keep_missing_or_invalid_text(self):
        for value, expected in [
            ("1234567.89", "1,234,567.89"),
            (Decimal("-12345.67"), "-12,345.67"),
            ("1,234.50", "1,234.50"),
            (1000, "1,000.00"), (0, "0.00"), ("0.00", "0.00"),
            ("12.34", "12.34"), (None, "—"), ("", "—"),
            ("待确认", "待确认"), ("NaN", "NaN"),
        ]:
            with self.subTest(value=value):
                self.assertEqual(format_amount(value), expected)
        self.assertEqual(format_amount(None, missing="未知"), "未知")

    def test_bank_display_and_refund_preserve_numeric_values(self):
        transaction = {"amount": "12345.67", "balance": "-98765.43"}
        original = copy.deepcopy(transaction)
        row = _review_row(transaction)
        self.assertEqual(row["amount_display"], "12,345.67")
        self.assertEqual(row["balance_display"], "-98,765.43")
        self.assertEqual(row["amount"], "12345.67")
        self.assertEqual(row["amount_value"], 12345.67)
        self.assertEqual(_format_cents(123456789), "1,234,567.89")
        self.assertEqual(transaction, original)

    def test_order_export_keeps_raw_amount_for_search_and_filter(self):
        orders = [{"paid_amount": "12345.67"}, {"paid_amount": 0}]
        original = copy.deepcopy(orders)
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "sample.html"
            write_order_review_html(orders, output)
            document = output.read_text(encoding="utf-8")
        self.assertIn('"amount_display":"12,345.67"', document)
        self.assertIn('"amount":"12345.67"', document)
        self.assertIn('"amount_value":12345.67', document)
        self.assertIn('"amount_display":"0.00"', document)
        self.assertIn("n('td',r.amount_display,'money')", document)
        self.assertEqual(orders, original)

    def test_readable_report_formats_totals_and_samples(self):
        report = build_ledger_quality_report([
            {"transaction_type": "支出", "amount": "12345.67", "review_required": True},
            {"transaction_type": "支出", "amount": "1000.00"},
        ], {})
        self.assertIn("amount=13,345.67", report)
        self.assertIn("amount=12,345.67", report)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for workbench rendering")
    def test_workbench_renders_balances_person_amounts_and_evidence(self):
        asset = Path(__file__).resolve().parents[1] / "flows/gui/workbench_assets/workbench.js"
        source = asset.read_text(encoding="utf-8").replace(
            'document.addEventListener("DOMContentLoaded", init);',
            'globalThis.testUI = {formatAmount, formatPoolAmount, loadBankBalances, renderPersonRows, showEvidence};',
        )
        harness = r'''
const assert = require('node:assert/strict');
class Element {
  constructor() { this.children = []; this.classList = {add() {}}; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren() { this.children = []; }
  showModal() {}
}
const nodes = new Map();
globalThis.location = {search: ''};
globalThis.document = {
  querySelector(key) { if (!nodes.has(key)) nodes.set(key, new Element()); return nodes.get(key); },
  createElement() { return new Element(); },
  createTextNode(text) { return {textContent: text}; }
};
globalThis.fetch = async () => ({ok: true, json: async () => ({
  rows: [{bank: 'demo', account_tail: '1000', currency: 'CNY', balance: '-12345.67', amount: '1000.00'}],
  totals: [{currency: 'CNY', balance: '-12345.67'}], date: '2026-01-01'
})});
'''
        checks = r'''
(async () => {
  for (const [value, expected] of [['1234567.89', '1,234,567.89'], ['1,234.50', '1,234.50'],
    [0, '0.00'], [null, '—'], ['', '—'], ['待确认', '待确认']]) {
    assert.equal(testUI.formatAmount(value), expected);
  }
  assert.equal(testUI.formatPoolAmount('1,234.50', 'CNY'), '1,234.50 CNY');
  await testUI.loadBankBalances({preventDefault() {}});
  const bank = nodes.get('#bank-balances-rows').children[0].children;
  assert.equal(bank[1].textContent, '1000');
  assert.equal(bank[3].textContent, '-12,345.67');
  assert.equal(bank[5].textContent, '1,000.00');
  assert.equal(nodes.get('#bank-balances-totals').children[0].children[1].textContent, '-12,345.67');
  const row = {date: '2026-01-01', person: 'demo', amount: '12345.67', currency: 'CNY', source_files: []};
  testUI.renderPersonRows([row]);
  assert.equal(nodes.get('#person-funds-body').children[0].children[3].textContent, '12,345.67 CNY');
  testUI.showEvidence(row, 0, 1);
  assert.ok(nodes.get('#evidence-title').textContent.includes('12,345.67 CNY'));
  console.log(JSON.stringify({ok: true}));
})().catch(error => { console.error(error); process.exitCode = 1; });
'''
        result = subprocess.run(
            [shutil.which("node"), "-"], input=harness + source + checks,
            text=True, encoding="utf-8", capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["ok"])
