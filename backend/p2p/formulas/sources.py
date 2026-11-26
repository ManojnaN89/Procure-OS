"""Sharing one receipt on a consolidated order line to the request lines it serves (WP10 §6.2). Pure, no database.

A consolidated `po_line` stands for several request lines (`po_line_source`). When goods arrive, the accepted quantity
is spread over the sources earliest need first, never filling one past what it still needs; a rejection is taken back
from the least urgent source first, never below what that source has actually received. All quantities are Decimal.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from p2p.formulas.money import to_decimal

EARLIEST = "earliest"
LATEST = "latest"

Allocation = tuple[str, int, Decimal]  # (request_no, line_no, quantity)


@dataclass(frozen=True)
class Source:
    """One request line behind a consolidated order line."""

    request_no: str
    line_no: int
    qty: Decimal  # ordered for this source
    received: Decimal  # already received against it
    need_by: date

    @property
    def remaining(self) -> Decimal:
        """What this source has still to receive."""
        return self.qty - self.received


@dataclass(frozen=True)
class Share:
    """A quantity of one receipt or payment that belongs to one request line behind an order line, and where it is
    charged: that source's cost centre and GL account."""

    request_no: str
    line_no: int
    qty: Decimal
    cost_centre_code: str | None = None
    gl_code: str | None = None


def spread(qty: Decimal, sources: Sequence[Source], order: str = EARLIEST) -> list[Allocation]:
    """Share `qty` received over the sources, each up to what it still needs: earliest need first by default. A source
    that receives nothing is left out."""
    return _fill(qty, sources, lambda source: source.remaining, order)


def return_of(qty: Decimal, sources: Sequence[Source]) -> list[Allocation]:
    """The sources a rejection of `qty` is taken back from: latest need first, each down to what it has received."""
    return _fill(qty, sources, lambda source: source.received, LATEST)


def _fill(
    qty: Decimal, sources: Sequence[Source], available: Callable[[Source], Decimal], order: str
) -> list[Allocation]:
    _check(sources)
    wanted = to_decimal(qty)
    if wanted < 0:
        raise ValueError("a quantity must not be negative")
    taken: list[Allocation] = []
    left = wanted
    for source in _ordered(sources, order):
        if left <= 0:
            break
        take = min(left, available(source))
        if take > 0:
            taken.append((source.request_no, source.line_no, take))
            left -= take
    return taken


def _ordered(sources: Sequence[Source], order: str) -> list[Source]:
    if order not in (EARLIEST, LATEST):
        raise ValueError("the order is 'earliest' or 'latest'")
    descending = order == LATEST

    def key(source: Source) -> tuple[int, str, int]:
        day = -source.need_by.toordinal() if descending else source.need_by.toordinal()
        return day, source.request_no, source.line_no  # the request and line keep ties in the same order both ways

    return sorted(sources, key=key)


def _check(sources: Sequence[Source]) -> None:
    for source in sources:
        if source.received < 0 or source.qty < 0:
            raise ValueError(f"{source.request_no} line {source.line_no}: a quantity must not be negative")
        if source.received > source.qty:
            raise ValueError(f"{source.request_no} line {source.line_no}: received more than it was ordered")
