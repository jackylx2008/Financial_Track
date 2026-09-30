from __future__ import annotations

import json
import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flows.context import AppContext
from flows.modules.fund_trace_money import apportion, cents
from flows.modules.large_fund_trace import build_large_fund_trace
from flows.modules.large_fund_trace_html import write_large_fund_trace_html
from flows.workflows.large_fund_trace import run


START = "2020-01-01 10:00:00"
NUMBER_A = "1000000000001111"
NUMBER_B = "2000000000002222"


def transaction(key, when, direction, amount, *, account="demo:1111", **extra):
    return {
        "transaction_id": key, "bank_key": account.split(":")[0], "bank_name": "示例银行",
        "account_key": account, "account_tail": account.split(":")[-1], "card_type": "借记卡",
        "transaction_time": when, "direction": direction, "amount": str(amount), "currency": "CNY",
        "counterparty": "示例对方", "summary": "示例流水", "source_records": [], **extra,
    }


def baseline(value="40000", account="demo:1111", *, cutoff=START, **extra):
    return {
        "cutoff": cutoff,
        "accounts": [{"account_identity": account, "bank_key": account.split(":")[0], "bank_name": "示例银行",
                      "account_tail": account.split(":")[-1], "card_type": "借记卡", "currency": "CNY",
                      "balance": value, "status": "available", **extra}],
    }


def allocations(trace, method, target):
    edges = trace["scenarios"][method]["edges"]
    pending = [(edge["source"], cents(edge["allocated_amount"])) for edge in edges if edge["target"] == target]
    result = {}
    while pending:
        source, value = pending.pop()
        if trace["nodes"][source]["kind"] == "pool_state":
            parents = [edge for edge in edges if edge["target"] == source]
            amounts = apportion(value, [cents(edge["allocated_amount"]) for edge in parents])
            pending.extend((edge["source"], amount) for edge, amount in zip(parents, amounts) if amount)
        else:
            result[source] = result.get(source, 0) + value
    return {key: f"{value / 100:.2f}" for key, value in result.items()}


def chain_sample():
    rows = [
        transaction("sample_income", "2020-01-02 09:00:00", "inflow", 60000, account_full_name=NUMBER_A, balance="100000"),
        transaction("sample_move_out", "2020-01-03 09:00:00", "outflow", 100000, account_full_name=NUMBER_A, counterparty_account=NUMBER_B, balance="0"),
        transaction("sample_move_in", "2020-01-03 09:01:00", "inflow", 100000, account="demo_b:2222", account_full_name=NUMBER_B, counterparty_account=NUMBER_A, balance="100000"),
        transaction("sample_pay", "2020-01-04 09:00:00", "outflow", 80000, account="demo_b:2222", balance="20000"),
        transaction("sample_daily", "2020-01-05 09:00:00", "outflow", 5000, account="demo_b:2222", balance="15000"),
    ]
    opening = baseline()
    opening["accounts"].extend(baseline("0", "demo_b:2222")["accounts"])
    return rows, opening


class LargeFundTraceTests(unittest.TestCase):
    def test_four_large_transactions_display_as_one_chain_not_four(self):
        rows, opening = chain_sample()
        result = build_large_fund_trace(rows, opening_balances=opening)
        self.assertEqual(len(result["events"]), 4)
        self.assertEqual(len(result["chains"]), 1)
        chain = result["chains"][0]
        self.assertEqual(chain["event_ids"], ["sample_income", "sample_move_out", "sample_move_in", "sample_pay"])
        self.assertEqual(len(chain["links"]), 3)
        self.assertEqual(chain["amount"], "100000.00")
        self.assertEqual(chain["pending_links"], 0)

    def test_unique_same_party_transfer_is_visible_but_does_not_rewrite_ledger(self):
        rows, opening = chain_sample()
        for row in rows:
            row.pop("account_full_name", None)
            row.pop("counterparty_account", None)
        rows[1]["summary"] = "跨行汇款"
        rows[2]["summary"] = "跨行转账"
        result = build_large_fund_trace(rows, opening_balances=opening)
        self.assertEqual(len(result["transfers"]), 0)
        self.assertEqual(len(result["chains"]), 1)
        self.assertEqual(result["chains"][0]["pending_links"], 1)
        self.assertEqual(result["display_candidate_links"][0]["relation"], "transfer_candidate")
        for scenario in result["scenarios"].values():
            self.assertFalse(any(edge["source"] == "sample_move_out" and edge["target"] == "sample_move_in" for edge in scenario["edges"]))
            self.assertEqual(scenario["analysis"]["sample_move_in"]["unknown_amount"], "100000.00")

    def test_candidate_chain_does_not_guess_ambiguous_or_rejected_pairs(self):
        rows, opening = chain_sample()
        for row in rows:
            row.pop("account_full_name", None)
            row.pop("counterparty_account", None)
            row["summary"] = "跨行转账"
        extra = transaction("sample_other_in", "2020-01-03 09:02:00", "inflow", 100000, account="demo_c:3333", summary="跨行转账")
        ambiguous = build_large_fund_trace(rows + [extra], opening_balances=opening)
        self.assertEqual(ambiguous["display_candidate_links"], [])
        rejected = build_large_fund_trace(rows, opening_balances=opening, account_review={"rejected_transfers": [{"outflow_id": "sample_move_out", "inflow_id": "sample_move_in"}]})
        self.assertEqual(rejected["display_candidate_links"], [])
        rows[2]["counterparty"] = "示例不同户名"
        self.assertEqual(build_large_fund_trace(rows, opening_balances=opening)["display_candidate_links"], [])

    def test_chain_grouping_ignores_shared_baseline_and_small_contributions(self):
        rows = [transaction("sample_in", "2020-01-02", "inflow", 50000), transaction("sample_out", "2020-01-03", "outflow", 200000)]
        result = build_large_fund_trace(rows, opening_balances=baseline("200000"))
        self.assertEqual(len(result["chains"]), 2)
        relaxed = build_large_fund_trace(rows, opening_balances=baseline("200000"), chain_min_share="0.25")
        self.assertEqual(len(relaxed["chains"]), 1)
        self.assertEqual(result["scenarios"], relaxed["scenarios"])
        for invalid in (0, -1, "NaN", "Infinity", "bad", 2):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                build_large_fund_trace(rows, chain_min_share=invalid)

    def test_two_methods_include_opening_and_have_different_contributions(self):
        rows = [transaction("in", "2020-01-02", "inflow", 60000), transaction("out", "2020-01-03", "outflow", 80000)]
        result = build_large_fund_trace(rows, opening_balances=baseline())
        root = next(key for key, node in result["nodes"].items() if node["kind"] == "opening_balance")
        self.assertEqual(allocations(result, "proportional", "out"), {root: "32000.00", "in": "48000.00"})
        self.assertEqual(allocations(result, "lifo", "out"), {root: "20000.00", "in": "60000.00"})
        self.assertEqual(result["summary"]["accounts_missing_baseline"], 0)

    def test_cross_bank_chain_and_small_spending_retain_remaining_funds(self):
        rows, opening = chain_sample()
        result = build_large_fund_trace(rows, opening_balances=opening)
        self.assertEqual(len(result["transfers"]), 1)
        self.assertEqual(result["transfers"][0]["status"], "statement_pair")
        self.assertNotIn("sample_daily", [event["id"] for event in result["events"]])
        for method, scenario in result["scenarios"].items():
            self.assertEqual(allocations(result, method, "sample_pay"), {"sample_move_in": "80000.00"})
            self.assertEqual(allocations(result, method, "sample_daily"), {"sample_move_in": "5000.00"})
            self.assertEqual(allocations(result, method, "sample_move_in"), {"sample_move_out": "100000.00"})
            self.assertEqual(scenario["summary"]["balance_mismatches"], 0)
            target = next(a for a in scenario["accounts"] if a["account_identity"] == "demo_b:2222")
            self.assertEqual(target["remaining_funds"], "15000.00")
            self.assertEqual(target["ending_balance"], "15000.00")

    def test_amounts_do_not_have_to_match_between_income_and_later_outflow(self):
        result = build_large_fund_trace([
            transaction("in", "2020-01-02", "inflow", 100000),
            transaction("out", "2020-01-03", "outflow", 80000),
            transaction("daily", "2020-01-04", "outflow", 20000),
        ], opening_balances=baseline("0"))
        for method in ("proportional", "lifo"):
            self.assertEqual(allocations(result, method, "out"), {"in": "80000.00"})
            self.assertEqual(result["scenarios"][method]["accounts"][0]["remaining_funds"], "0.00")

    def test_balance_mismatch_is_explicit_and_future_ledger_uses_observed_anchor(self):
        result = build_large_fund_trace([
            transaction("out", "2020-01-02", "outflow", 10, balance="85"),
            transaction("in", "2020-01-03", "inflow", 5, balance="90"),
        ], opening_balances=baseline("100"))
        for scenario in result["scenarios"].values():
            ledger = scenario["ledger"]
            self.assertEqual(ledger[0]["calculated_balance"], "90.00")
            self.assertEqual(ledger[0]["difference"], "-5.00")
            self.assertEqual(ledger[1]["previous_balance"], "85.00")
            self.assertEqual(ledger[1]["status"], "matched")
        self.assertTrue(any(n["kind"] == "balance_adjustment" for n in result["nodes"].values()))

    def test_missing_baseline_is_not_zero_and_gap_is_not_mislabeled_opening(self):
        result = build_large_fund_trace([transaction("out", "2020-01-02", "outflow", 80000)], cutoff=START)
        account = result["scenarios"]["lifo"]["accounts"][0]
        self.assertIsNone(account["opening_balance"])
        self.assertIsNone(account["ending_balance"])
        self.assertTrue(any(n["kind"] == "unknown_source" for n in result["nodes"].values()))
        self.assertFalse(any(n["kind"] == "opening_balance" for n in result["nodes"].values()))

    def test_negative_balance_is_repaid_before_income_can_be_reused(self):
        result = build_large_fund_trace([
            transaction("in", "2020-01-02", "inflow", 100),
            transaction("out", "2020-01-03", "outflow", 80),
        ], opening_balances=baseline("-20"))
        self.assertTrue(any(n["kind"] == "deficit_settlement" for n in result["nodes"].values()))
        for scenario in result["scenarios"].values():
            self.assertEqual(scenario["analysis"]["out"]["unknown_amount"], "0.00")
            self.assertEqual(scenario["accounts"][0]["remaining_funds"], "0.00")

    def test_old_money_does_not_expire(self):
        result = build_large_fund_trace([
            transaction("in", "2020-01-02", "inflow", 100000),
            transaction("out", "2025-01-02", "outflow", 80000),
        ], opening_balances=baseline("0"), lookback_days=30)
        self.assertEqual(allocations(result, "lifo", "out"), {"in": "80000.00"})
        self.assertTrue(result["settings"]["legacy_lookback_ignored"])

    def test_currency_and_credit_liability_do_not_seed_cash(self):
        opening = baseline("100000")
        opening["accounts"].extend(baseline("-900", "demo_credit:3333", card_type="信用卡")["accounts"])
        result = build_large_fund_trace([
            transaction("usd", "2020-01-02", "outflow", 100, currency="USD"),
            transaction("credit", "2020-01-02", "inflow", 50000, card_type="信用卡"),
        ], opening_balances=opening)
        self.assertEqual(len(result["excluded_baselines"]), 1)
        self.assertEqual(result["summary"]["skipped"]["排除信用卡"], 1)
        self.assertEqual(result["scenarios"]["proportional"]["analysis"]["usd"]["unknown_amount"], "100.00")

    def test_unknown_accounts_are_isolated_by_source_file(self):
        result = build_large_fund_trace([
            transaction("a", "2020-01-02", "inflow", 100000, account="demo:unknown", source_records=[{"source_file": "sample_a.xls"}]),
            transaction("b", "2020-01-03", "outflow", 80000, account="demo:unknown", source_records=[{"source_file": "sample_b.xls"}]),
        ], opening_balances=baseline("0", "demo:unknown"))
        self.assertNotEqual(result["nodes"]["a"]["account_identity"], result["nodes"]["b"]["account_identity"])
        self.assertEqual(result["scenarios"]["lifo"]["analysis"]["b"]["unknown_amount"], "80000.00")
        self.assertTrue(result["issues"])

    def test_local_source_mapping_can_join_an_unknown_account(self):
        result = build_large_fund_trace([
            transaction("a", "2020-01-02", "inflow", 100000, account="demo:unknown", source_records=[{"source_file": "sample/a.xls"}]),
            transaction("b", "2020-01-03", "outflow", 80000, account="demo:unknown", source_records=[{"source_file": "sample/b.xls"}]),
        ], opening_balances=baseline("0", "demo:unknown"), account_review={"accounts": [
            {"account_id": "sample_account", "source_files": ["sample\\a.xls", "sample/b.xls"]},
        ]})
        self.assertEqual(allocations(result, "lifo", "b"), {"a": "80000.00"})

    def test_ambiguous_same_amount_transfers_require_review(self):
        rows, opening = chain_sample()
        rows.insert(3, {**rows[2], "transaction_id": "sample_other", "transaction_time": "2020-01-03 09:02:00"})
        result = build_large_fund_trace(rows, opening_balances=opening)
        self.assertFalse(result["transfers"])
        self.assertEqual(len(result["pending_transfers"]), 2)

    def test_manual_fee_pair_and_fingerprints(self):
        rows = [
            transaction("out", "2020-01-02", "outflow", "100005", record_fingerprint_sha256="sample_out_fp"),
            transaction("in", "2020-01-03", "inflow", "100000", account="demo_b:2222", record_fingerprint_sha256="sample_in_fp"),
        ]
        decision = {"outflow_id": "out", "inflow_id": "in", "outflow_fingerprint": "sample_out_fp", "inflow_fingerprint": "sample_in_fp"}
        result = build_large_fund_trace(rows, opening_balances=baseline("100005"), account_review={"confirmed_transfers": [decision]})
        self.assertEqual(result["transfers"][0]["fee_amount"], "5.00")
        self.assertTrue(any(n["kind"] == "transfer_fee" for n in result["nodes"].values()))
        stale = build_large_fund_trace(rows, account_review={"confirmed_transfers": [{**decision, "outflow_fingerprint": "old"}]})
        self.assertFalse(stale["transfers"])
        self.assertEqual(stale["pending_transfers"][0]["status"], "stale_review")

    def test_partial_spend_does_not_become_a_twenty_percent_transfer_fee(self):
        rows = [transaction("out", "2020-01-02", "outflow", 100000), transaction("in", "2020-01-03", "inflow", 80000, account="demo_b:2222")]
        result = build_large_fund_trace(rows, account_review={"confirmed_transfers": [{"outflow_id": "out", "inflow_id": "in"}]})
        self.assertFalse(result["transfers"])
        self.assertTrue(result["pending_transfers"])

    def test_full_account_conflict_blocks_an_automatic_pair(self):
        rows, opening = chain_sample()
        rows[1]["counterparty_account"] = "9000000000009999"
        result = build_large_fund_trace(rows, opening_balances=opening)
        self.assertFalse(result["transfers"])

    def test_cutoff_excludes_previously_accounted_rows_and_flags_day_only_boundary(self):
        result = build_large_fund_trace([
            transaction("prior", START, "inflow", 100),
            transaction("day", "2020-01-01", "inflow", 200),
            transaction("after", "2020-01-02", "outflow", 100),
        ], opening_balances=baseline("100"))
        self.assertEqual(result["summary"]["eligible_transactions"], 1)
        self.assertTrue(result["issues"])
        self.assertEqual(result["scenarios"]["lifo"]["accounts"][0]["ending_balance"], "0.00")

    def test_zero_balance_and_baseline_only_account_are_retained(self):
        result = build_large_fund_trace([], opening_balances=baseline("0"))
        self.assertEqual(result["scenarios"]["lifo"]["accounts"][0]["opening_status"], "available")
        self.assertEqual(result["events"], [])

    def test_unknown_fraction_and_independent_queries_share_the_same_cent_routes(self):
        trace = build_large_fund_trace([
            transaction("sample_in", "2020-01-02", "inflow", "0.01", balance="0.02"),
            transaction("sample_first", "2020-01-03", "outflow", "0.01", balance="0.01"),
            transaction("sample_second", "2020-01-04", "outflow", "0.01", balance="0.00"),
        ], cutoff=START)
        analysis = trace["scenarios"]["proportional"]["analysis"]
        self.assertEqual(analysis["sample_first"]["unknown_amount"], "0.00")
        self.assertEqual(analysis["sample_second"]["unknown_amount"], "0.01")
        if not shutil.which("node"):
            return
        script = Path(__file__).resolve().parents[1] / "flows/modules/fund_trace_assets/review.js"
        code = '''
const fs=require('fs'), api=require(process.argv[1]), data=JSON.parse(fs.readFileSync(0,'utf8'));
for(const s of Object.values(data.scenarios)) {
 const idx=api.indexGraph(s), roots=s.node_order.filter(id=>!idx.incoming.has(id)), ends=s.node_order.filter(id=>!idx.outgoing.has(id));
 for(const root of roots) {
   const down=api.projectGraph(data.nodes,s,root,'downstream',idx);
   for(const end of ends) {
     const up=api.projectGraph(data.nodes,s,end,'upstream',idx);
     if((down.boundaries.get(end)||0n)!==(up.boundaries.get(root)||0n)) throw Error('cent reused in separate queries');
   }
 }
}
'''
        result = subprocess.run([shutil.which("node"), "-e", code, str(script)], input=json.dumps(trace), text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_proportional_graph_size_is_linear_in_number_of_transactions(self):
        from datetime import datetime, timedelta

        start = datetime(2020, 1, 2)
        rows = [transaction(f"sample_{i}", (start + timedelta(minutes=i)).isoformat(sep=" "), "inflow" if i % 2 == 0 else "outflow", 100 if i % 2 == 0 else 80) for i in range(500)]
        result = build_large_fund_trace(rows, opening_balances=baseline("0"))
        self.assertLess(len(result["scenarios"]["proportional"]["edges"]), len(rows) * 3)

    def test_auto_baseline_is_generated_from_saved_synthetic_rows_when_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "sample.jsonl"
            rows = [transaction("in", "2020-01-02", "inflow", 100, balance="110")]
            source.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
            ctx = AppContext(root, {"bank_opening_balance": {"cutoff": START}}, "sample")
            summary = run(ctx, source, root / "out")
            baseline_path = Path(summary["opening_balance_source"])
            self.assertTrue(baseline_path.is_file())
            saved = json.loads(baseline_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["accounts"][0]["balance"], "10.00")

    def test_stale_manual_review_does_not_fall_back_to_auto_confirmation(self):
        rows, opening = chain_sample()
        rows[1]["record_fingerprint_sha256"] = "new_sample_fingerprint"
        result = build_large_fund_trace(rows, opening_balances=opening, account_review={"confirmed_transfers": [
            {"outflow_id": "sample_move_out", "inflow_id": "sample_move_in", "outflow_fingerprint": "old_sample_fingerprint"},
        ]})
        self.assertFalse(result["transfers"])
        self.assertEqual(result["pending_transfers"][0]["status"], "stale_review")

    def test_setting_validation_and_threshold(self):
        for kwargs in ({"threshold": 0}, {"allocation_method": "random"}, {"balance_tolerance": -1}):
            with self.assertRaises(ValueError):
                build_large_fund_trace([], **kwargs)
        with self.assertRaises(ValueError):
            build_large_fund_trace([], opening_balances=baseline(), cutoff="2021-01-01")
        result = build_large_fund_trace([transaction("a", "2020-01-02", "inflow", "49999.99"), transaction("b", "2020-01-03", "inflow", "50000")])
        self.assertEqual([e["id"] for e in result["events"]], ["b"])

    def test_duplicate_ids_are_not_double_counted(self):
        row = transaction("same", "2020-01-02", "inflow", 100000)
        result = build_large_fund_trace([row, dict(row)])
        self.assertEqual(result["summary"]["eligible_transactions"], 1)
        with self.assertRaises(ValueError):
            build_large_fund_trace([row, {**row, "amount": "90000"}])

    def test_cent_rounding_conserves_and_random_ledgers_do_not_reuse_money(self):
        self.assertEqual(apportion(2, [1, 1, 1]), [1, 1, 0])
        rng = random.Random(42)
        balance = 10000
        rows = []
        for index in range(200):
            direction = rng.choice(["inflow", "outflow"])
            value = rng.randint(1, 500)
            if direction == "outflow":
                value = min(value, balance)
            if not value:
                continue
            balance += value if direction == "inflow" else -value
            rows.append(transaction(f"sample_{index}", f"2020-02-{index // 24 + 1:02d} {index % 24:02d}:00:00", direction, f"{value / 100:.2f}", balance=f"{balance / 100:.2f}"))
        result = build_large_fund_trace(rows, opening_balances=baseline("100"))
        for scenario in result["scenarios"].values():
            self.assertEqual(cents(scenario["accounts"][0]["remaining_funds"]), balance)
            self.assertEqual(scenario["summary"]["balance_mismatches"], 0)
            self.assertEqual(len(scenario["node_order"]), len(set(scenario["node_order"])))

    def test_same_timestamp_transfer_reorders_between_accounts_without_reordering_account_rows(self):
        rows, opening = chain_sample()
        rows[2]["transaction_time"] = rows[1]["transaction_time"]
        rows[1], rows[2] = rows[2], rows[1]
        result = build_large_fund_trace(rows, opening_balances=opening)
        order = result["scenarios"]["lifo"]["node_order"]
        self.assertLess(order.index("sample_move_out"), order.index("sample_move_in"))

    @unittest.skipUnless(shutil.which("node"), "Node.js 未安装，跳过浏览器链路投影核对")
    def test_three_bank_round_trip_merges_without_recounting_original_money(self):
        number_c = "3000000000003333"
        rows = []
        pairs = [
            ("ab", "02", "demo:1111", NUMBER_A, "demo_b:2222", NUMBER_B, 60000),
            ("ac", "03", "demo:1111", NUMBER_A, "demo_c:3333", number_c, 40000),
            ("ba", "04", "demo_b:2222", NUMBER_B, "demo:1111", NUMBER_A, 20000),
            ("ca", "05", "demo_c:3333", number_c, "demo:1111", NUMBER_A, 10000),
        ]
        for key, day, source, source_number, target, target_number, value in pairs:
            rows.extend([
                transaction(key + "_out", f"2020-01-{day} 09:00:00", "outflow", value, account=source, account_full_name=source_number, counterparty_account=target_number),
                transaction(key + "_in", f"2020-01-{day} 09:01:00", "inflow", value, account=target, account_full_name=target_number, counterparty_account=source_number),
            ])
        rows.append(transaction("final", "2020-01-06", "outflow", 30000))
        opening = baseline("100000")
        for account in ("demo_b:2222", "demo_c:3333"):
            opening["accounts"].extend(baseline("0", account)["accounts"])
        result = build_large_fund_trace(rows, opening_balances=opening)
        self.assertEqual(len(result["transfers"]), 4)
        script = Path(__file__).resolve().parents[1] / "flows/modules/fund_trace_assets/review.js"
        code = '''
const fs=require('fs'), api=require(process.argv[1]), data=JSON.parse(fs.readFileSync(0,'utf8'));
const root=Object.values(data.nodes).find(n=>n.kind==='opening_balance').id;
for(const s of Object.values(data.scenarios)) {
 const up=api.projectGraph(data.nodes,s,'final','upstream');
 if(up.boundaries.size!==1 || up.boundaries.get(root)!==3000000n) throw Error('round trip counted twice');
 const down=api.projectGraph(data.nodes,s,root,'downstream');
 if([...down.boundaries.values()].reduce((a,b)=>a+b,0n)!==10000000n) throw Error('money vanished');
 const compact=api.collapsePools(data.nodes,s,up.intervals,api.indexGraph(s));
 if(compact.some(e=>data.nodes[e.source].kind==='pool_state'||data.nodes[e.target].kind==='pool_state')) throw Error('internal pool not collapsed');
}
'''
        process = subprocess.run([shutil.which("node"), "-e", code, str(script)], input=json.dumps(result), text=True, capture_output=True, check=False)
        self.assertEqual(process.returncode, 0, process.stderr)

    def test_workflow_uses_saved_baseline_and_writes_both_scenarios(self):
        rows, opening = chain_sample()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "sample.jsonl"
            source.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
            saved = root / "sample_opening.json"
            saved.write_text(json.dumps(opening), encoding="utf-8")
            ctx = AppContext(root, {"bank_opening_balance": {"cutoff": START}}, "sample")
            with patch("flows.workflows.large_fund_trace.run_opening_balance") as rebuild:
                summary = run(ctx, source, root / "out", opening_balance_path=saved)
            rebuild.assert_not_called()
            payload = json.loads(Path(summary["json"]).read_text(encoding="utf-8"))
            self.assertEqual(set(payload["scenarios"]), {"proportional", "lifo"})
            html = Path(summary["html"]["path"]).read_text(encoding="utf-8")
            self.assertIn("按比例分配", html)
            self.assertIn("最近入账优先", html)
            self.assertIn("showModal", html)
            self.assertIn("createElementNS", html)
            self.assertIn("/open-source", html)
            self.assertNotIn("<table", html)
            self.assertNotIn("推断置信度", html)

    def test_html_escapes_script_in_source_content(self):
        result = build_large_fund_trace([transaction("in", "2020-01-02", "inflow", 100000, summary="</script><img src=x>")])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.html"
            write_large_fund_trace_html(result, path)
            self.assertNotIn("</script><img src=x>", path.read_text(encoding="utf-8"))

    @unittest.skipUnless(shutil.which("node"), "Node.js 未安装，跳过浏览器整数路径算法测试")
    def test_browser_projection_keeps_full_chain_and_exact_cent_totals(self):
        rows, opening = chain_sample()
        trace = build_large_fund_trace(rows, opening_balances=opening)
        script = Path(__file__).resolve().parents[1] / "flows/modules/fund_trace_assets/review.js"
        code = '''
const fs=require('fs'), api=require(process.argv[1]), data=JSON.parse(fs.readFileSync(0,'utf8'));
for(const method of ['proportional','lifo']) {
  const s=data.scenarios[method];
  const chainIds=data.chains[0].event_ids;
  for(const direction of ['upstream','downstream']) {
    const multi=api.projectGraph(data.nodes,s,chainIds,direction);
    for(const edge of s.edges) {
      const selected=multi.edges.get(edge.edge_id)||0n;
      if(selected>api.cents(edge.allocated_amount)) throw Error('chain union double counts an edge');
      for(const id of chainIds) {
        const single=api.projectGraph(data.nodes,s,id,direction);
        if((single.edges.get(edge.edge_id)||0n)>selected) throw Error('chain union misses a member path');
      }
    }
  }
  for(const direction of ['upstream','downstream']) {
    const p=api.projectGraph(data.nodes,s,'sample_move_in',direction);
    const total=[...p.boundaries.values()].reduce((a,b)=>a+b,0n);
    if(total!==10000000n) throw Error('non-conserved trace');
    if(direction==='downstream' && p.boundaries.get('sample_pay')!==8000000n) throw Error('missing later spend');
  }
}
if(api.money(123456789012345678n)!=='1,234,567,890,123,456.78') throw Error('precision lost');
'''
        process = subprocess.run([shutil.which("node"), "-e", code, str(script)], input=json.dumps(trace), text=True, capture_output=True, check=False)
        self.assertEqual(process.returncode, 0, process.stderr)


if __name__ == "__main__":
    unittest.main()
