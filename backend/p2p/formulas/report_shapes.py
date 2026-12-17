"""Shaping rules of the Purchase Manager's reports: the biggest ten and the rest, and month buckets."""

from datetime import date
from decimal import Decimal


def top_with_other(items: list[tuple[str, Decimal]], top: int = 10) -> list[dict[str, object]]:
    """The `top` biggest items by value, biggest first (ties by name), and everything after them as one "Other (n
    suppliers)" row put last, only when there is something after the top. Shares are of the grand total, to one
    decimal; a total of nothing gives no shares."""
    ordered = sorted(items, key=lambda item: (-item[1], item[0]))
    total = sum((value for _, value in ordered), Decimal(0))
    rows: list[dict[str, object]] = [{"label": name, "amount": value, "count": 1} for name, value in ordered[:top]]
    rest = ordered[top:]
    if rest:
        rows.append({"label": "Other", "amount": sum((value for _, value in rest), Decimal(0)), "count": len(rest)})
    for row in rows:
        amount = Decimal(str(row["amount"]))
        row["share"] = (amount * 100 / total).quantize(Decimal("0.1")) if total else None
    return rows


def month_key(day: date) -> str:
    return f"{day.year}-{day.month:02d}"


def months_between(start: date, end: date) -> list[str]:
    """Every month from the one holding `start` to the one holding `end`, so a month with nothing in it still shows."""
    out, year, month = [], start.year, start.month
    while (year, month) <= (end.year, end.month):
        out.append(f"{year}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out
