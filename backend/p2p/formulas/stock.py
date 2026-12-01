"""Where a stocked item stands against its reorder data, and which batch of it a need may take.

Plain arithmetic on numbers from the item's planning record; nothing here reads the database or the clock.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

QTY = Decimal("0.0001")

# Worst first: the first one that applies is the status.
NEGATIVE = "negative"  # the books say less than nothing is on the shelf: a posting error to look into
STOCKOUT = "stockout"
ALL_RESERVED = "all_reserved"
BELOW_SAFETY = "below_safety"
REORDER = "reorder"
COVERED = "covered"  # at or below the reorder point, but enough is already on order
OVER_MAX = "over_max"
OK = "ok"
NOT_PLANNED = "not_planned"  # no reorder policy for this item here


def stock_status(
    on_hand: Decimal,
    on_order: Decimal,
    *,
    policy: str | None,
    reorder_point: Decimal | None,
    safety_stock: Decimal | None,
    max_qty: Decimal | None,
    reserved: Decimal = Decimal(0),
) -> str:
    """Compare the stock left after reservations with policy, using physical stock to identify a stockout."""
    free = on_hand - reserved
    if free < 0:
        return NEGATIVE
    if on_hand == 0:
        return STOCKOUT
    if free == 0:
        return ALL_RESERVED
    if policy in (None, "none"):
        return NOT_PLANNED
    if safety_stock is not None and free < safety_stock:
        return BELOW_SAFETY
    if reorder_point is not None and free <= reorder_point:
        return COVERED if free + on_order > reorder_point else REORDER
    if max_qty is not None and free > max_qty:
        return OVER_MAX
    return OK


def count_difference(counted: Decimal, on_hand: Decimal) -> Decimal:
    """What a stock count adds to (positive) or takes from (negative) the books to make them match the shelf."""
    return (counted - on_hand).quantize(QTY)


# ---- batches: which lot a need may take (FEFO) ---------------------------------------------------

# Why a lot cannot serve a need. The words a screen shows are in `REASON`.
EXPIRED = "expired"
SHORT_SHELF_LIFE = "short_shelf_life"
REASON = {
    EXPIRED: "expired",
    SHORT_SHELF_LIFE: "with too short a shelf life",
}


@dataclass(frozen=True)
class Lot:
    """What is left of one batch of an item at a place, and when it expires. `id` None is stock no batch accounts for
    (an opening balance, a count, a hold taken by hand): it never expires."""

    id: int | None
    qty: Decimal
    expiry: date | None = None
    received_on: date | None = None


@dataclass(frozen=True)
class Pick:
    """What one lot gives to a need: a lot id (None for stock with no batch) and a quantity in stock units."""

    lot_id: int | None
    qty: Decimal


def lot_fit(lot: Lot, *, need_by: date, today: date) -> str | None:
    """Why this lot cannot serve a need on `need_by`, or None. A lot is out once its expiry has passed, and it cannot
    serve a need that falls after its last day; on its last day it is still good."""
    if lot.expiry is None:
        return None
    if lot.expiry < today:
        return EXPIRED
    if lot.expiry < need_by:
        return SHORT_SHELF_LIFE
    return None


def lot_order(lots: Iterable[Lot]) -> list[Lot]:
    """FEFO's order: the earliest expiry first, then the earliest receipt, then the lot's id. A lot with no expiry goes
    last: it can be used at any time, so a dated one that is nearer its end is used before it."""
    return sorted(
        lots,
        key=lambda lot: (
            lot.expiry is None,
            lot.expiry or date.min,
            lot.received_on is None,
            lot.received_on or date.min,
            lot.id or 0,
        ),
    )


def fefo(lots: Iterable[Lot], qty: Decimal, *, need_by: date, today: date) -> tuple[list[Pick], Decimal]:
    """Take `qty` (stock units) from the lots that may serve a need on `need_by`, earliest expiry first. Returns what
    each lot gives and what the lots that may serve it cannot cover, so a caller can say how much is short."""
    left, picks = Decimal(qty).quantize(QTY), []
    for lot in lot_order(lots):
        if left <= 0:
            break
        if lot.qty <= 0 or lot_fit(lot, need_by=need_by, today=today) is not None:
            continue
        take = min(Decimal(lot.qty), left)
        picks.append(Pick(lot.id, take))
        left -= take
    return picks, left


def excluded(lots: Iterable[Lot], *, need_by: date, today: date) -> dict[str, Decimal]:
    """What these lots hold that no need on `need_by` may take, by reason (quantities in stock units, no zero rows)."""
    out: dict[str, Decimal] = {}
    for lot in lots:
        why = lot_fit(lot, need_by=need_by, today=today)
        if why is None or lot.qty <= 0:
            continue
        out[why] = out.get(why, Decimal(0)) + Decimal(lot.qty)
    return out
