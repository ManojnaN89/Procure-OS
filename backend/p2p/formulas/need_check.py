"""Deterministic need-check arithmetic in the item's base unit."""

from decimal import Decimal

ZERO = Decimal(0)
MONTH_DAYS = Decimal(30)
PERCENT = Decimal(100)


def monthly_use(consumed: Decimal, days: int) -> Decimal:
    return max(consumed, ZERO) * MONTH_DAYS / days


def unusual_quantity(qty: Decimal, consumed: Decimal, days: int, multiplier: Decimal) -> bool:
    return qty * days > max(consumed, ZERO) * MONTH_DAYS * multiplier


def unusual_price(price: Decimal, last: Decimal, threshold: Decimal) -> bool:
    return abs(price - last) * PERCENT > last * threshold


def coverage_flag(qty: Decimal, stock: Decimal, orders: Decimal, requests: Decimal) -> str | None:
    if stock >= qty:
        return "stock_covers"
    if stock + orders + requests >= qty:
        return "already_ordered"
    return None
