"""Quantity rules for counted catalogue items."""

from decimal import ROUND_CEILING, Decimal
from math import lcm
from typing import Any

from p2p.formulas.money import ceil_to_multiple
from p2p.formulas.quantities import whole_numbers_only as whole_numbers_only

STORED_QTY_LIMIT = Decimal("1e14")


def round_up(qty: Decimal, whole: bool) -> Decimal:
    return qty.to_integral_value(rounding=ROUND_CEILING) if whole else qty


def release_pegs(pegs: list[dict[str, Any]], whole: bool) -> list[tuple[int, dict[str, Any], Decimal]]:
    """Assign whole pieces in need order while keeping the total equal to the planned lot."""
    assigned_pegs = []
    cumulative = assigned = Decimal(0)
    for peg_no, peg in enumerate(pegs, start=1):
        cumulative += Decimal(peg["qty"])
        qty = round_up(cumulative, whole) - assigned
        assigned += qty
        if qty:
            assigned_pegs.append((peg_no, peg, qty))
    return assigned_pegs


def round_purchase(qty: Decimal, factor: Decimal, whole: bool, *, step: Decimal = Decimal("0.0001")) -> Decimal:
    """Keep purchasable increments and round up until the stock quantity is whole."""
    if not whole or qty <= 0:
        return qty
    _, denominator = (step * factor).as_integer_ratio()
    return ceil_to_multiple(qty, step * denominator)


def whole_pack(quantum: Decimal, pack: Decimal | None) -> Decimal:
    """Combine the whole-unit constraint with the selected policy's multiples."""
    scale = 10_000
    return Decimal(lcm(scale, int(quantum * scale), int(pack * scale) if pack else 1)) / scale
