"""资金链展示分组；待确认的跨行连接不改写余额或分配账本。"""

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation

from flows.modules.fund_trace_money import cents, digest


def build_chains(nodes, events, scenario, pending, minimum_share="0.50"):
    try:
        share = Decimal(str(minimum_share))
        if not share.is_finite() or not 0 < share <= 1:
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ValueError("资金链分组比例必须大于 0 且不超过 1") from None
    event_ids = {event["id"] for event in events}
    parents = {key: key for key in event_ids}

    def root(key):
        while parents[key] != key:
            parents[key] = parents[parents[key]]
            key = parents[key]
        return key

    links = []
    for edge in scenario["edges"]:
        source, target = edge["source"], edge["target"]
        if source not in event_ids or target not in event_ids:
            continue
        if edge["relation"] == "model_allocation" and Decimal(cents(edge["allocated_amount"])) < Decimal(cents(nodes[target]["amount"])) * share:
            continue
        links.append({**edge, "grouping_basis": "lifo"})

    # 所有候选参与唯一性判断，不从多候选中擅自挑出最像的一对。
    counts = Counter(key for pair in pending for key in (pair.get("outflow_id"), pair.get("inflow_id")))
    proposals = []
    for pair in pending:
        source, target = pair.get("outflow_id"), pair.get("inflow_id")
        if pair.get("status") != "candidate" or source not in event_ids or target not in event_ids:
            continue
        a, b = nodes[source], nodes[target]
        if a["datetime"] >= b["datetime"]:
            continue
        if counts[source] != 1 or counts[target] != 1 or cents(a["amount"]) != cents(b["amount"]):
            continue
        same_party = a["party"].strip() not in {"", "—", "(空)", "未知"} and a["party"].strip() == b["party"].strip()
        transfer_words = ("转账", "汇款", "汇入", "汇出", "转入", "转出")
        is_transfer = all(any(word in str(row.get("summary", "")) + str(row.get("channel", "")) for word in transfer_words) for row in (a, b))
        if not same_party or not is_transfer:
            continue
        link = {
            "edge_id": pair["link_id"], "source": source, "target": target,
            "relation": "transfer_candidate", "allocated_amount": pair["amount"],
            "evidence": pair["evidence"] + ["同名转账、同额、匹配窗口内双方候选唯一；仅用于待审核链路展示"],
            "grouping_basis": "candidate_only",
        }
        proposals.append(link)
        links.append(link)
    for link in links:
        parents[root(link["target"])] = root(link["source"])
    grouped, grouped_links = defaultdict(list), defaultdict(list)
    for key in sorted(event_ids, key=lambda key: (nodes[key]["datetime"], key)):
        grouped[root(key)].append(key)
    for link in links:
        grouped_links[root(link["source"])].append(link)
    chains = []
    for key, members in grouped.items():
        chain_links = grouped_links[key]
        # 排序取链内最大一笔，不将同笔钱在多个账户的过账金额相加。
        anchor = max(members, key=lambda item: (cents(nodes[item]["amount"]), nodes[item]["datetime"], item))
        chains.append({
            "id": digest("fund_chain", sorted(members)), "event_ids": members, "links": chain_links,
            "anchor_id": anchor, "amount": nodes[anchor]["amount"], "currency": nodes[anchor]["currency"],
            "start": nodes[members[0]]["datetime"], "end": nodes[members[-1]]["datetime"],
            "pending_links": sum(link["relation"] == "transfer_candidate" for link in chain_links),
        })
    chains.sort(key=lambda chain: (-cents(chain["amount"]), chain["start"], chain["id"]))
    return chains, proposals
