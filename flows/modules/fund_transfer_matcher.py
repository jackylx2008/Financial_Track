"""本人账户互转配对：证据不足和多候选只保留为待审核连接。"""

from __future__ import annotations

import heapq
import re
from collections import defaultdict
from datetime import timedelta
from typing import Any

from flows.modules.fund_trace_money import digest, money


def account_digits(value: Any) -> str:
    text = re.sub(r"[\s-]", "", str(value or ""))
    return text if text.isdigit() and len(text) >= 12 else ""


def match_transfers(
    rows: list[dict[str, Any]],
    *,
    window_days: int,
    fee_limit: int,
    review: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    by_id = {row["id"]: row for row in rows}
    metadata: dict[str, dict[str, set[str]]] = defaultdict(lambda: {"numbers": set(), "names": set()})
    incoming: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        meta = metadata[row["account_identity"]]
        meta["numbers"].update(row.get("own_numbers", []))
        meta["names"].update(row.get("holder_names", []))
        if row["direction"] == "inflow":
            incoming[row["currency"]].append(row)
    rejected = {(x["outflow_id"], x["inflow_id"]) for x in review.get("rejected_transfers", [])}
    matches, pending = [], []
    reserved: set[str] = set()
    for decision in review.get("confirmed_transfers", []):
        out_id, in_id = decision.get("outflow_id"), decision.get("inflow_id")
        outgoing, receipt = by_id.get(out_id), by_id.get(in_id)
        reason = ""
        if not outgoing or not receipt:
            reason = "人工配对的流水已不在当前基准范围内"
        elif not _eligible(outgoing, receipt, window_days, fee_limit):
            reason = "人工配对不满足方向、账户、币种、时间或手续费上限"
        elif any(
            row.get("record_fingerprint_sha256")
            and decision.get(key) != row["record_fingerprint_sha256"]
            for row, key in ((outgoing, "outflow_fingerprint"), (receipt, "inflow_fingerprint"))
        ):
            reason = "人工配对的记录指纹缺失或已变化，请重新审核"
        elif out_id in reserved or in_id in reserved or (out_id, in_id) in rejected:
            reason = "人工配对与其他决定冲突"
        if reason:
            pending.append({"outflow_id": out_id, "inflow_id": in_id, "status": "stale_review", "reason": reason})
            reserved.update(key for key in (out_id, in_id) if key in by_id)
            continue
        matches.append(_pair(outgoing, receipt, "manual_confirmed", ["人工确认双方流水"]))
        reserved.update((out_id, in_id))

    candidates = []
    for outgoing in rows:
        if outgoing["direction"] != "outflow" or outgoing["id"] in reserved:
            continue
        for receipt in incoming[outgoing["currency"]]:
            if receipt["id"] in reserved or (outgoing["id"], receipt["id"]) in rejected:
                continue
            if not _eligible(outgoing, receipt, window_days, fee_limit):
                continue
            evidence, strong = _evidence(outgoing, receipt, metadata)
            if not evidence:
                continue
            candidate = _pair(outgoing, receipt, "candidate", evidence)
            candidate["strong"] = strong and outgoing["amount_cents"] == receipt["amount_cents"]
            candidates.append(candidate)
    counts: dict[str, int] = defaultdict(int)
    for pair in candidates:
        counts[pair["outflow_id"]] += 1
        counts[pair["inflow_id"]] += 1
    for pair in candidates:
        strong = pair.pop("strong")
        unique = counts[pair["outflow_id"]] == counts[pair["inflow_id"]] == 1
        if strong and unique:
            pair["status"] = "statement_pair"
            matches.append(pair)
        else:
            pair["reason"] = "多笔候选需人工选择" if not unique else "账号证据不足或金额含差额，待人工确认"
            pending.append(pair)

    ordered = _topological_order(rows, matches)
    if ordered is None:
        # 仅同一时刻的跨账户依赖可能与各账户原始行序形成环。
        retained = []
        for pair in matches:
            if by_id[pair["outflow_id"]]["timestamp"] == by_id[pair["inflow_id"]]["timestamp"]:
                pending.append({**pair, "status": "candidate", "reason": "同一时刻的转账与账单行序冲突"})
            else:
                retained.append(pair)
        matches = retained
        ordered = _topological_order(rows, matches)
    if ordered is None:
        raise ValueError("资金事件无法按时间及账户行序排列")
    return matches, pending, ordered


def _eligible(outgoing: dict[str, Any], receipt: dict[str, Any], days: int, fee: int) -> bool:
    return (
        outgoing["direction"] == "outflow" and receipt["direction"] == "inflow"
        and outgoing["account_identity"] != receipt["account_identity"]
        and outgoing["currency"] == receipt["currency"]
        and timedelta(0) <= receipt["timestamp"] - outgoing["timestamp"] <= timedelta(days=days)
        and 0 <= outgoing["amount_cents"] - receipt["amount_cents"] <= fee
    )


def _evidence(outgoing: dict[str, Any], receipt: dict[str, Any], metadata: dict) -> tuple[list[str], bool]:
    source, target = metadata[outgoing["account_identity"]], metadata[receipt["account_identity"]]
    forward = account_digits(outgoing.get("counterparty_account"))
    backward = account_digits(receipt.get("counterparty_account"))
    # 完整账号若明确指向另一个人/账户，不能由同额同日覆盖冲突。
    if (forward and target["numbers"] and forward not in target["numbers"]) or (
        backward and source["numbers"] and backward not in source["numbers"]
    ):
        return [], False
    evidence = []
    both_accounts = bool(forward and forward in target["numbers"] and backward and backward in source["numbers"])
    if forward and forward in target["numbers"]:
        evidence.append("转出方记载的完整对方账号对应转入账户")
    if backward and backward in source["numbers"]:
        evidence.append("转入方记载的完整对方账号对应转出账户")
    reference = outgoing.get("transaction_reference", "")
    same_reference = len(reference) >= 6 and reference == receipt.get("transaction_reference")
    if same_reference:
        evidence.append("双方交易参考号相同")
    for row, other in ((outgoing, receipt), (receipt, outgoing)):
        tail = other.get("account_tail", "")
        masked = re.sub(r"\s", "", row.get("counterparty_account", ""))
        if tail not in {"", "—"} and masked.endswith(tail):
            evidence.append("对方账号尾号相符（需核实完整账号）")
    if outgoing["party"] in target["names"] and receipt["party"] in source["names"]:
        evidence.append("双方户名与本人账户登记相符")
    if not evidence and outgoing["amount_cents"] == receipt["amount_cents"]:
        evidence.append("仅同币种同金额及邻近时间，尚无本人互转的账号证据")
    strong = both_accounts or bool(same_reference and evidence and (forward in target["numbers"] or backward in source["numbers"]))
    return list(dict.fromkeys(evidence)), strong


def _pair(outgoing: dict[str, Any], receipt: dict[str, Any], status: str, evidence: list[str]) -> dict[str, Any]:
    return {
        "link_id": digest("own_transfer", outgoing["id"], receipt["id"]),
        "outflow_id": outgoing["id"], "inflow_id": receipt["id"],
        "outflow_fingerprint": outgoing.get("record_fingerprint_sha256", ""),
        "inflow_fingerprint": receipt.get("record_fingerprint_sha256", ""),
        "amount": money(receipt["amount_cents"]),
        "fee_amount": money(outgoing["amount_cents"] - receipt["amount_cents"]),
        "currency": outgoing["currency"], "status": status, "evidence": evidence,
    }


def _topological_order(rows: list[dict[str, Any]], pairs: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    by_id = {row["id"]: row for row in rows}
    following: dict[str, set[str]] = defaultdict(set)
    degrees = dict.fromkeys(by_id, 0)
    previous = {}
    for row in rows:
        key = (row["account_identity"], row["currency"])
        if key in previous:
            following[previous[key]].add(row["id"])
        previous[key] = row["id"]
    for pair in pairs:
        following[pair["outflow_id"]].add(pair["inflow_id"])
    for children in following.values():
        for child in children:
            degrees[child] += 1
    ready = [(by_id[key]["timestamp"], by_id[key]["sequence"], key) for key, degree in degrees.items() if degree == 0]
    heapq.heapify(ready)
    ordered = []
    while ready:
        _, _, key = heapq.heappop(ready)
        ordered.append(by_id[key])
        for child in sorted(following[key]):
            degrees[child] -= 1
            if degrees[child] == 0:
                heapq.heappush(ready, (by_id[child]["timestamp"], by_id[child]["sequence"], child))
    return ordered if len(ordered) == len(rows) else None
