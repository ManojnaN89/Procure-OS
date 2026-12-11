"""Exact money and quantity arithmetic. Floats are refused: a float anywhere near money is a bug."""

from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import Any

PAISE = Decimal("0.01")


def to_decimal(value: Any) -> Decimal:
    """Convert int, str or Decimal to Decimal. A float raises TypeError."""
    if isinstance(value, float):
        raise TypeError("float is not allowed for money or quantity; use str or Decimal")
    if isinstance(value, bool):
        raise TypeError("bool is not a number here")
    return value if isinstance(value, Decimal) else Decimal(value)


def round_money(value: Any) -> Decimal:
    """Round to paise, halves up (the way invoices round)."""
    return to_decimal(value).quantize(PAISE, rounding=ROUND_HALF_UP)


def format_qty(value: Any) -> str:
    """A quantity as plain text without trailing zeros: 20.0000 becomes '20', 5096.3320 becomes '5096.332'."""
    text_value = f"{to_decimal(value):f}"
    return text_value.rstrip("0").rstrip(".") if "." in text_value else text_value


def round_rupee(value: Any) -> Decimal:
    """Round to a whole rupee, halves up (invoice round-off)."""
    return to_decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def ceil_to_multiple(value: Any, multiple: Any) -> Decimal:
    v, m = to_decimal(value), to_decimal(multiple)
    if m <= 0:
        raise ValueError("multiple must be positive")
    return (v / m).to_integral_value(rounding=ROUND_CEILING) * m


def format_inr(value: Any, *, symbol: bool = True) -> str:
    """Indian digit grouping: 12345678.9 becomes '₹ 1,23,45,678.90'."""
    v = round_money(value)
    sign = "-" if v < 0 else ""
    whole, _, frac = f"{abs(v):.2f}".partition(".")
    head, tail = whole[:-3], whole[-3:]
    groups: list[str] = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    grouped = ",".join([*groups, tail]) if groups else tail
    return f"{sign}{'₹ ' if symbol else ''}{grouped}.{frac}"


def format_compact_inr(value: Any) -> str:
    """Indian units for a card or a table cell: ₹1 L, ₹1.33 L, ₹48.6 K, ₹2.4 Cr. Up to two decimals, trailing zeros
    dropped; under ₹1,000 the amount in full. The exact amount belongs in a tooltip."""
    v = round_money(value)
    sign = "−" if v < 0 else ""
    a = abs(v)
    if a < 1000:
        text = f"{a:.2f}".rstrip("0").rstrip(".")
        return f"{sign}₹{text}"
    units = ((Decimal(10_000_000), "Cr"), (Decimal(100_000), "L"), (Decimal(1000), "K"))
    index = next(i for i, (size, _) in enumerate(units) if a >= size)
    shown = (a / units[index][0]).quantize(PAISE, rounding=ROUND_HALF_UP)
    if shown >= 100 and index > 0:  # 100 K is 1 L, 100 L is 1 Cr
        index -= 1
        shown = (a / units[index][0]).quantize(PAISE, rounding=ROUND_HALF_UP)
    number = f"{shown:f}".rstrip("0").rstrip(".")
    return f"{sign}₹{number} {units[index][1]}"


def format_short_inr(value: Any) -> str:
    """An amount in a rule's words (owner, 11 Dec): in full below a lakh without paise ('₹50,000'), in lakh or crore
    from there ('₹1 L', '₹2.5 L', '₹1 Cr'). Paise stay when there are any below a lakh ('₹499.50')."""
    v = round_money(value)
    if abs(v) >= 100_000:
        return format_compact_inr(v)
    return "₹" + format_inr(v, symbol=False).removesuffix(".00")
