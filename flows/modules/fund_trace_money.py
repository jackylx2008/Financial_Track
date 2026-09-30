"""资金链使用整数最小货币单位，分配尾差采用稳定的最大余数法。"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal, InvalidOperation
from typing import Any


def cents(value: Any) -> int | None:
    if value in (None, "", "—"):
        return None
    try:
        amount = Decimal(str(value).replace(",", ""))
        if not amount.is_finite() or amount != amount.quantize(Decimal("0.01")):
            return None
        return int(amount * 100)
    except (ValueError, InvalidOperation):
        return None


def money(value: int | None) -> str | None:
    return None if value is None else format(Decimal(value) / 100, ".2f")


def digest(*values: Any) -> str:
    payload = json.dumps(values, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def apportion(total: int, weights: list[int]) -> list[int]:
    """总分配量不大于权重和，结果逐项不超额且精确守恒。"""
    denominator = sum(weights)
    if total < 0 or total > denominator or any(weight < 0 for weight in weights):
        raise ValueError("资金分配超出可用金额")
    if not denominator:
        return [0] * len(weights)
    parts = [divmod(total * weight, denominator) for weight in weights]
    amounts = [part[0] for part in parts]
    remainder = total - sum(amounts)
    for index in sorted(range(len(parts)), key=lambda i: (-parts[i][1], i))[:remainder]:
        amounts[index] += 1
    return amounts
