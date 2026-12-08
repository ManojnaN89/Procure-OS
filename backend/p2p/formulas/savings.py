"""Savings against the previous price: what the received goods cost against what the same goods cost before.

Net, before GST. A line counts only when its reference is a contract price or the last price paid (the request line's
`est_source`): a standard price is a budget-like figure, so a line that falls back to it is left out. A price rise counts
against the total. Quantity is what was received, so a quantity change makes no saving.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from p2p.formulas.money import round_money

REFERENCE_SOURCES = ("contract", "last price paid")


def is_reference(source: str | None) -> bool:
    """Whether an estimate source is a contract price or the last price paid (a standard price or nothing is not)."""
    text = (source or "").strip().lower()
    return any(text == name or text.startswith(name + " ") for name in REFERENCE_SOURCES)


@dataclass(frozen=True)
class SavingLine:
    """One received order line: its reference price (the request line's estimate), its order price and what arrived."""

    reference_price: Decimal | None
    order_price: Decimal
    received_qty: Decimal
    source: str | None
    cancelled: bool = False


def line_saving(line: SavingLine) -> Decimal:
    """(reference price - order price) x received quantity, to the paisa; zero for a line that does not count."""
    if line.cancelled or line.reference_price is None or not is_reference(line.source):
        return Decimal("0.00")
    if line.received_qty <= 0:
        return Decimal("0.00")
    return round_money((line.reference_price - line.order_price) * line.received_qty)


def net_savings(lines: Iterable[SavingLine]) -> Decimal:
    """The sum of the lines' savings: rises subtract."""
    return sum((line_saving(line) for line in lines), Decimal("0.00"))
