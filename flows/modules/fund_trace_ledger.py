"""连续余额核对与资金批次分配。任何未知来源和余额调整均保留独立节点。"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any

from flows.modules.fund_trace_money import apportion, cents, digest, money


def build_scenario(
    rows: list[dict[str, Any]],
    opening: dict[tuple[str, str], dict[str, Any]],
    transfers: list[dict[str, Any]],
    pending: list[dict[str, Any]],
    *,
    method: str,
    cutoff: str,
    tolerance: int,
) -> dict[str, Any]:
    engine = _Ledger(method, cutoff, tolerance)
    for key, item in opening.items():
        engine.initialize(key, item)
    paired = {pair["inflow_id"]: pair for pair in transfers}
    candidate_ids = {pair.get("inflow_id") for pair in pending}
    for row in rows:
        engine.process(row, paired.get(row["id"]), row["id"] in candidate_ids)
    for pair in transfers:
        fee = cents(pair["fee_amount"]) or 0
        if fee:
            outgoing = engine.nodes[pair["outflow_id"]]
            node = engine.synthetic(outgoing, "transfer_fee", fee, "本人转账差额（人工确认）", pair["link_id"])
            engine.edge(pair["outflow_id"], node["id"], fee, "transfer_fee", pair["evidence"])
    return engine.finish()


class _Ledger:
    def __init__(self, method: str, cutoff: str, tolerance: int) -> None:
        self.method = method
        self.cutoff = cutoff
        self.tolerance = tolerance
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: list[dict[str, Any]] = []
        self.pools: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        self.accounts: dict[tuple[str, str], dict[str, Any]] = {}
        self.ledger: list[dict[str, Any]] = []
        self.analysis: dict[str, dict[str, Any]] = {}
        self.unknown: dict[str, int] = {}

    def initialize(self, key: tuple[str, str], item: dict[str, Any]) -> None:
        value = cents(item.get("balance")) if item.get("status") == "available" else None
        self.accounts[key] = {
            "account_identity": key[0], "currency": key[1],
            "institution": item.get("bank_name", ""), "account_tail": item.get("account_tail", "—"),
            "opening_balance": money(value), "opening_status": "available" if value is not None else "missing",
            "opening_evidence": item, "current": value, "net_change": 0, "issues": 0, "transactions": 0,
        }
        if value is not None and value > 0:
            base = {
                "account_identity": key[0], "currency": key[1], "institution": item.get("bank_name", ""),
                "account_tail": item.get("account_tail", "—"), "datetime": self.cutoff,
                "source_records": (item.get("anchor") or {}).get("source_locations", []),
                "baseline_record_sha256": item.get("baseline_record_sha256", ""),
            }
            node = self.synthetic(base, "opening_balance", value, "基准日前已有资金", key)
            self.deposit(key, node["id"], value, 0)

    def synthetic(self, base: dict[str, Any], kind: str, amount: int, title: str, token: Any) -> dict[str, Any]:
        node = {
            key: base.get(key, "") for key in (
                "account_identity", "currency", "institution", "account_tail", "datetime",
                "baseline_record_sha256",
            )
        }
        node.update({
            "id": digest("fund_trace", kind, token, self.cutoff), "kind": kind,
            "amount": money(amount), "summary": title, "party": title,
            "source_records": base.get("source_records", []),
        })
        self.nodes[node["id"]] = node
        return node

    def edge(self, source: str, target: str, value: int, relation: str, evidence: list[str] | None = None) -> None:
        if not value:
            return
        self.edges.append({
            "edge_id": digest(self.method, source, target, relation, value),
            "source": source, "target": target, "allocated_amount": money(value),
            "relation": relation, "evidence": evidence or [],
        })

    def deposit(self, key: tuple[str, str], source: str, value: int, unknown: int) -> None:
        self.unknown[source] = unknown
        if not value:
            return
        if self.method == "proportional" and self.pools[key]:
            # 资金池以有向无环图持久保存，每次合并只有两条边，避免收入×支出的展开。
            previous = self.pools[key][0]
            total = previous["remaining"] + value
            state = self.synthetic(self.nodes[source], "pool_state", total, "账户内混合资金", (source, previous["source"]))
            state["source_records"] = []
            self.edge(previous["source"], state["id"], previous["remaining"], "pool_merge")
            self.edge(source, state["id"], value, "pool_merge")
            self.pools[key] = [{"source": state["id"], "remaining": total, "unknown": previous["unknown"] + unknown}]
        else:
            self.pools[key].append({"source": source, "remaining": value, "unknown": unknown})

    def consume(self, key: tuple[str, str], target: str, value: int, relation: str = "model_allocation") -> int:
        lots = self.pools[key]
        total = sum(lot["remaining"] for lot in lots)
        if value > total:
            raise ValueError("资金池不足，必须先记录未知来源节点")
        if self.method == "proportional":
            allocations = apportion(value, [lot["remaining"] for lot in lots])
        else:
            allocations = [0] * len(lots)
            left = value
            indexes = range(len(lots) - 1, -1, -1) if self.method == "lifo" else range(len(lots))
            for i in indexes:
                allocations[i] = min(left, lots[i]["remaining"])
                left -= allocations[i]
                if not left:
                    break
        unknown = 0
        for lot, allocated in zip(lots, allocations):
            if not allocated:
                continue
            unknown_part = apportion(allocated, [lot["unknown"], lot["remaining"] - lot["unknown"]])[0]
            unknown += unknown_part
            self.edge(lot["source"], target, allocated, relation)
            lot["remaining"] -= allocated
            lot["unknown"] -= unknown_part
        self.pools[key] = [lot for lot in lots if lot["remaining"]]
        self.unknown[target] = unknown
        return unknown

    def process(self, row: dict[str, Any], transfer: dict[str, Any] | None, candidate: bool) -> None:
        key = (row["account_identity"], row["currency"])
        if key not in self.accounts:
            self.initialize(key, {"status": "missing", "bank_name": row["institution"], "account_tail": row["account_tail"]})
        account = self.accounts[key]
        node = {k: v for k, v in row.items() if k not in {"timestamp", "sequence", "amount_cents", "own_numbers", "holder_names"}}
        node.update({"amount": money(row["amount_cents"]), "kind": "transaction"})
        self.nodes[row["id"]] = node
        value = row["amount_cents"]
        previous = account["current"]
        change = value if row["direction"] == "inflow" else -value
        expected = None if previous is None else previous + change
        account["net_change"] += change
        account["transactions"] += 1
        if row["direction"] == "inflow":
            if transfer:
                self.edge(transfer["outflow_id"], row["id"], value, transfer["status"], transfer["evidence"])
                outgoing = self.nodes[transfer["outflow_id"]]
                source_value = cents(outgoing["amount"])
                source_unknown = self.unknown.get(transfer["outflow_id"], 0)
                unknown = apportion(value, [source_unknown, source_value - source_unknown])[0]
                node["boundary"] = "本人账户互转"
            else:
                unknown = value if candidate else 0
                node["boundary"] = "待确认的转入来源" if candidate else "外部入账（追溯至账单所列对方）"
            self.deposit(key, row["id"], value, unknown)
        else:
            available = sum(lot["remaining"] for lot in self.pools[key])
            if value > available:
                gap = value - available
                missing = self.synthetic(node, "unknown_source", gap, "支出资金缺口：期初未知或缺少流水", row["id"])
                self.deposit(key, missing["id"], gap, gap)
            unknown = self.consume(key, row["id"], value)

        observed = cents(row.get("balance"))
        difference = observed - expected if observed is not None and expected is not None else None
        effective = observed if observed is not None else expected
        issue = difference is not None and abs(difference) > self.tolerance
        status = "mismatch" if issue else "matched" if difference is not None else "unverified"
        if previous is None and observed is not None:
            status = "first_observed_balance"
        if issue:
            account["issues"] += 1
        # 每个账单余额均作为后续余额锚点；校准产生独立来源/去向，绝不隐藏缺口。
        if effective is not None:
            cash = sum(lot["remaining"] for lot in self.pools[key])
            adjustment = max(0, effective) - cash
            if adjustment > 0:
                missing = self.synthetic(node, "balance_gap", adjustment, "余额锚点发现未记录来源", row["id"])
                self.deposit(key, missing["id"], adjustment, adjustment)
            elif adjustment < 0:
                title = "收入先弥补账户负余额" if previous is not None and previous < 0 and not issue else "余额锚点发现未记录去向"
                kind = "deficit_settlement" if previous is not None and previous < 0 and not issue else "balance_adjustment"
                target = self.synthetic(node, kind, -adjustment, title, row["id"])
                self.consume(key, target["id"], -adjustment, kind)
        account["current"] = effective
        entry = {
            "transaction_id": row["id"], "account_identity": key[0], "currency": key[1],
            "previous_balance": money(previous), "signed_amount": money(change),
            "calculated_balance": money(expected), "statement_balance": money(observed),
            "difference": money(difference), "effective_balance": money(effective), "status": status,
        }
        self.ledger.append(entry)
        self.analysis[row["id"]] = {
            "unknown_amount": money(unknown), "known_amount": money(value - unknown), "ledger": entry,
        }

    def finish(self) -> dict[str, Any]:
        accounts = []
        for key, account in self.accounts.items():
            lots = self.pools[key]
            remaining = sum(lot["remaining"] for lot in lots)
            if remaining:
                base = {**account, "datetime": "", "source_records": []}
                end = self.synthetic(base, "remaining_balance", remaining, "当前资料末尾尚留在本账户", key)
                for lot in lots:
                    self.edge(lot["source"], end["id"], lot["remaining"], "retained_balance")
            accounts.append({
                **{k: v for k, v in account.items() if k not in {"current", "net_change"}},
                "ending_balance": money(account["current"]), "net_change": money(account["net_change"]),
                "remaining_funds": money(remaining),
            })
        order = graph_order(self.nodes, self.edges)
        # 每个来源最多分配一次；每个非根节点的入边之和等于其记录金额。
        incoming: dict[str, int] = defaultdict(int)
        outgoing: dict[str, int] = defaultdict(int)
        for edge in self.edges:
            incoming[edge["target"]] += cents(edge["allocated_amount"])
            outgoing[edge["source"]] += cents(edge["allocated_amount"])
        for key, node in self.nodes.items():
            value = cents(node["amount"])
            if outgoing[key] > value or (key in incoming and incoming[key] != value):
                raise ValueError("资金链金额守恒校验失败")
        routes = build_routes(self.nodes, self.edges)
        unknown_amounts = trace_unknown_amounts(self.nodes, self.edges, routes, order)
        for key, analysis in self.analysis.items():
            unknown = unknown_amounts[key]
            analysis["unknown_amount"] = money(unknown)
            analysis["known_amount"] = money(cents(self.nodes[key]["amount"]) - unknown)
        return {
            "method": self.method, "nodes": self.nodes, "edges": self.edges, "node_order": order,
            "routes": routes,
            "accounts": accounts, "ledger": self.ledger, "analysis": self.analysis,
            "summary": {"edges": len(self.edges), "balance_mismatches": sum(x["issues"] for x in accounts)},
        }


def build_routes(nodes: dict[str, Any], edges: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """为每条出边保存确定的分币区间，独立查询不同支出也不会重复归属同一分钱。"""
    incoming: dict[str, list[dict]] = defaultdict(list)
    outgoing: dict[str, list[dict]] = defaultdict(list)
    for edge in edges:
        incoming[edge["target"]].append(edge)
        outgoing[edge["source"]].append(edge)
    routes = {}
    for key in nodes:
        parents = incoming[key]
        if not parents:
            continue
        remaining = [cents(edge["allocated_amount"]) for edge in parents]
        used = [0] * len(parents)
        for edge in outgoing[key]:
            parts = apportion(cents(edge["allocated_amount"]), remaining)
            offset = 0
            segments = []
            for i, value in enumerate(parts):
                if value:
                    segments.append({"input": parents[i]["edge_id"], "input_start": str(used[i]), "output_start": str(offset), "length": str(value)})
                    used[i] += value
                    remaining[i] -= value
                    offset += value
            routes[edge["edge_id"]] = segments
    return routes


def trace_unknown_amounts(nodes: dict, edges: list[dict], routes: dict, order: list[str]) -> dict[str, int]:
    incoming, outgoing = defaultdict(list), defaultdict(list)
    for edge in edges:
        incoming[edge["target"]].append(edge)
        outgoing[edge["source"]].append(edge)
    ranges: dict[str, list[tuple[int, int]]] = {}
    totals = {}
    for key in order:
        parents = incoming[key]
        root_unknown = nodes[key]["kind"] in {"unknown_source", "balance_gap"} or nodes[key].get("boundary") == "待确认的转入来源"
        total = sum(b - a for edge in parents for a, b in ranges.get(edge["edge_id"], []))
        totals[key] = total if parents else cents(nodes[key]["amount"]) if root_unknown else 0
        for edge in outgoing[key]:
            if not parents:
                ranges[edge["edge_id"]] = [(0, cents(edge["allocated_amount"]))] if root_unknown else []
                continue
            pieces = []
            for route in routes.get(edge["edge_id"], []):
                start, length, offset = int(route["input_start"]), int(route["length"]), int(route["output_start"])
                for a, b in ranges.get(route["input"], []):
                    left, right = max(a, start), min(b, start + length)
                    if left < right:
                        pieces.append((offset + left - start, offset + right - start))
            merged = []
            for a, b in sorted(pieces):
                if merged and a <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
                else:
                    merged.append((a, b))
            ranges[edge["edge_id"]] = merged
        for edge in parents:
            ranges.pop(edge["edge_id"], None)
    return totals


def graph_order(nodes: dict[str, Any], edges: list[dict[str, Any]]) -> list[str]:
    degree = dict.fromkeys(nodes, 0)
    children: dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        degree[edge["target"]] += 1
        children[edge["source"]].append(edge["target"])
    queue = deque(key for key, value in degree.items() if value == 0)
    result = []
    while queue:
        key = queue.popleft()
        result.append(key)
        for target in children[key]:
            degree[target] -= 1
            if not degree[target]:
                queue.append(target)
    if len(result) != len(nodes):
        raise ValueError("资金链包含时间依赖环")
    return result
