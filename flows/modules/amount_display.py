"""金额展示格式；仅供界面和可读报告使用，不用于持久化业务金额。"""

from decimal import Decimal, InvalidOperation


def format_amount(value: object, missing: str = "—") -> str:
    """使用逗号千分位及两位小数，保留缺失值和无法解析的文本。"""
    if value is None or value == "":
        return missing
    text = str(value).strip()
    try:
        amount = Decimal(text.replace(",", ""))
    except (InvalidOperation, ValueError):
        return text or missing
    return f"{amount:,.2f}" if amount.is_finite() else text
