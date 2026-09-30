"""把两种资金图嵌入可离线审核的 HTML，不依赖外部脚本或网络资源。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from flows.modules.bank_transaction_full_review_html import _all_source_links
from flows.modules.bank_transaction_schema import currency_display_name


ASSET_ROOT = Path(__file__).with_name("fund_trace_assets")
BEIJING_TIMEZONE = timezone(timedelta(hours=8))


def write_large_fund_trace_html(trace: dict[str, Any], output_path: Path) -> dict[str, Any]:
    nodes = {}
    for key, value in trace["nodes"].items():
        item = {k: v for k, v in value.items() if k not in {"source_records", "scenario_analysis"}}
        item["source_links"] = _all_source_links(value.get("source_records", []))
        item["currency_display"] = currency_display_name(value.get("currency"))
        nodes[key] = item
    scenarios = {
        method: {key: value for key, value in scenario.items() if key != "ledger"}
        for method, scenario in trace["scenarios"].items()
    }
    payload = {
        "generated_at": datetime.now(BEIJING_TIMEZONE).isoformat(sep=" ", timespec="seconds"),
        "nodes": nodes, "scenarios": scenarios, "event_ids": [event["id"] for event in trace["events"]],
        "chains": trace["chains"], "display_candidate_links": trace["display_candidate_links"],
        **{key: trace[key] for key in ("settings", "summary", "methodology", "transfers", "pending_transfers", "issues")},
        "opening_balance_source": trace.get("opening_balance_source", ""),
        "opening_balance_generated_at": trace.get("opening_balance_generated_at", ""),
    }
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    html = HTML_TEMPLATE.replace("__STYLE__", (ASSET_ROOT / "review.css").read_text(encoding="utf-8"))
    html = html.replace("__SCRIPT__", (ASSET_ROOT / "review.js").read_text(encoding="utf-8"))
    html = html.replace("__TRACE_DATA__", data)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html, encoding="utf-8")
    return {"path": str(output_path), "large_events": len(trace["events"])}


HTML_TEMPLATE = '''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>大额资金流水追溯分析 · 双方案审核</title><style>__STYLE__</style></head><body>
<header><h1>大额资金流水追溯分析</h1><p id="generated"></p></header>
<p class="notice" id="methodology"></p>
<section class="filters">
<input id="search" aria-label="全文搜索" placeholder="搜索机构、对方、摘要、账户">
<select id="direction" aria-label="方向"><option value="">全部方向</option><option value="inflow">转入</option><option value="outflow">转出</option></select>
<select id="institution" aria-label="机构"><option value="">全部机构</option></select>
<select id="currency" aria-label="币种"><option value="">全部币种</option></select>
<select id="sort" aria-label="排序"><option value="amount-desc">金额从大到小</option><option value="time-desc">时间从新到旧</option><option value="time-asc">时间从旧到新</option><option value="destination">按去向名称</option></select>
</section>
<div id="summary" class="summary"></div>
<details class="audit"><summary id="auditTitle">余额核对和本人转账待审核</summary><div id="auditBody"></div></details>
<main class="flow-list" id="flowList"></main><button id="moreRows" class="more">显示更多资金链</button><p id="empty" hidden>没有符合条件的资金链</p>
<dialog id="modal"><div class="modal-head"><h2 id="modalTitle"></h2><button id="close" aria-label="关闭">×</button></div>
<div class="modal-body"><p>实线：双方流水对应／人工确认；虚线：模型分配。线路标本笔资金贡献额，节点保留原流水金额。</p>
<section id="chainOverview"></section>
<div class="graph-tools"><label>展开深度 <select id="depth"><option>3</option><option selected>6</option><option>12</option><option value="100000">全部</option></select></label>
<label>节点上限 <select id="nodeLimit"><option selected>120</option><option>300</option><option>1000</option></select></label>
<span>Ctrl＋滚轮缩放；拖动空白处平移。两种方案使用相同账单和基准。</span></div>
<div class="comparison" id="comparison"></div><section id="nodeDetail" class="detail-panel" aria-live="polite"></section>
</div></dialog>
<script>const TRACE_DATA=__TRACE_DATA__;</script><script>__SCRIPT__</script>
</body></html>'''
