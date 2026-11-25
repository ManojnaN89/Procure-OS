"""How a request line's value is split across its allocations, to the paisa.

A line may be charged to more than one cost centre, GL account or project. Each allocation says its part as a
quantity (`qty`, in the line's unit) or as a percentage of the line (`pct`), never both. The line's value is
`qty * est_price` (or the order price at the order), rounded to paise; the allocations take it in turn and the
last one takes the remainder, so the parts always add up to the line exactly. The remainder goes to the last
allocation, the one a person typed last, never to the biggest.

Plain arithmetic on Decimals: nothing here reads a database or a model.
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from p2p.formulas.money import PAISE, format_qty, to_decimal

QTY = Decimal("0.0001")
PCT = Decimal("0.0001")
HUNDRED = Decimal(100)


class AllocationError(ValueError):
    """The parts of a line do not add up to the line, or a part says both a quantity and a percentage."""


@dataclass(frozen=True)
class Part:
    """One allocation as it is written: a quantity or a percentage, and where it is charged."""

    qty: Decimal | None = None
    pct: Decimal | None = None

    @property
    def is_qty(self) -> bool:
        return self.qty is not None


def _parts(parts: list[Part]) -> None:
    """Every part says a quantity or a percentage, and all of them say the same kind."""
    if not parts:
        raise AllocationError("a line that is split needs at least one allocation")
    kinds = {p.is_qty for p in parts}
    if len(kinds) > 1:
        raise AllocationError("a line is split by quantity or by percentage, not both")
    for p in parts:
        if p.qty is not None and p.pct is not None:
            raise AllocationError("an allocation says a quantity or a percentage, not both")
        if p.qty is not None and to_decimal(p.qty) <= 0:
            raise AllocationError("an allocation's quantity must be more than zero")
        if p.pct is not None and to_decimal(p.pct) <= 0:
            raise AllocationError("an allocation's percentage must be more than zero")


def _share_value(part: Part) -> Decimal:
    """The number a part says: its quantity or its percentage."""
    value = part.qty if part.is_qty else part.pct
    if value is None:  # _parts refuses this; kept so the arithmetic never sees a None
        raise AllocationError("an allocation says a quantity or a percentage")
    return to_decimal(value)


def shares(parts: list[Part], line_qty: Decimal) -> list[Decimal]:
    """Each part as a fraction of the line (0.6, 0.4), from its quantity or its percentage.

    Quantities must add up to the line exactly (to 0.0001) and percentages to 100 (to 0.0001): a split that
    leaves part of the line uncharged, or charges more than the line, is refused rather than guessed.
    """
    _parts(parts)
    total = sum((_share_value(p) for p in parts), Decimal(0))
    if parts[0].is_qty:
        if total != to_decimal(line_qty).quantize(QTY):
            raise AllocationError(
                f"the allocations add up to {format_qty(total)}, but the line is for {format_qty(line_qty)}"
            )
        return [_share_value(p) / total for p in parts]
    if total.quantize(PCT) != HUNDRED:
        raise AllocationError(f"the allocations add up to {format_qty(total)}%, not 100%")
    return [_share_value(p) / HUNDRED for p in parts]


def split(parts: list[Part], line_qty: Decimal, value: Decimal) -> list[Decimal]:
    """The money each allocation carries: the line's value shared by the parts, in paise, the last taking the
    remainder so that the parts add up to `value` exactly."""
    got = shares(parts, line_qty)
    value = to_decimal(value).quantize(PAISE, rounding=ROUND_HALF_UP)
    amounts = [(value * share).quantize(PAISE, rounding=ROUND_HALF_UP) for share in got[:-1]]
    return [*amounts, value - sum(amounts, Decimal("0.00"))]


def line_value(qty: Decimal, price: Decimal | None) -> Decimal:
    """A line's value at its estimate or its order price, in paise."""
    return (to_decimal(qty) * to_decimal(price or 0)).quantize(PAISE, rounding=ROUND_HALF_UP)


def split_value(amounts: list[Decimal], value: Decimal) -> list[Decimal]:
    """Share a value by the parts already given (an order line's allocations, at the accepted quantity): the
    parts keep their share and the last takes the rounding, so the split adds up to `value` exactly."""
    total = sum((to_decimal(a) for a in amounts), Decimal("0.00"))
    value = to_decimal(value).quantize(PAISE, rounding=ROUND_HALF_UP)
    if not amounts or total <= 0:
        return [value]
    shares_ = [a / total for a in amounts[:-1]] if len(amounts) > 1 else []
    out = [(value * s).quantize(PAISE, rounding=ROUND_HALF_UP) for s in shares_]
    return [*out, value - sum(out, Decimal("0.00"))]
