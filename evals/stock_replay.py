"""What the dataset says about the shelf, what a bill of materials needs, and who gets free stock first.

The oracles for E223-E225. Everything here is worked out from the dataset's own files with plain arithmetic; no platform
code and no database is read. The stock on the shelf is block 1's replay of the opening balance and the usable movement
history (a held lot is its own quality and is never in it).
"""

from datetime import date
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

import block1 as b
import lib

Z = Decimal(0)


def usable(dataset: Path = lib.DATASET, location: str = "PLT-CKN") -> dict[str, Decimal]:
    """On the shelf and usable at the place."""
    return {item: qty for (item, loc), qty in b.on_hand_at_cutoff(dataset).items() if loc == location}


def safety(dataset: Path = lib.DATASET, location: str = "PLT-CKN") -> dict[str, Decimal]:
    """The safety stock each item keeps at the place (none recorded is none)."""
    return {
        r["item_code"]: lib.D(r["safety_stock"])
        for r in lib.rows("master", "item_location", dataset)
        if r["location_code"] == location and r["safety_stock"]
    }


def free(dataset: Path = lib.DATASET, location: str = "PLT-CKN") -> dict[str, Decimal]:
    """What may be set aside: usable less the safety stock, never below nothing."""
    kept = safety(dataset, location)
    return {item: max(qty - kept.get(item, Z), Z) for item, qty in usable(dataset, location).items()}


def bom(dataset: Path = lib.DATASET, product: str = "FG-01", quantity: str = "1") -> dict[str, Decimal]:
    """The materials one order of `quantity` products needs: the bill of materials times the quantity."""
    return {
        r["item_code"]: lib.D(r["qty"]) * lib.D(quantity)
        for r in lib.rows("inputs", "bom", dataset)
        if r["product_code"] == product
    }


def share(
    needs: list[tuple[str, str, Decimal, date, int]], free_stock: dict[str, Decimal]
) -> dict[tuple[str, str], Decimal]:
    """Give free stock out earliest need-by first, the earlier material request first where two need it on one day.

    `needs` is (order, item, need, need_by, the material request's place in the queue). Returns what each line is set
    aside. No supply is on its way in these scenarios, so nothing has to be worked out about purchase requests.
    """
    left = dict(free_stock)
    out: dict[tuple[str, str], Decimal] = {}
    for order, item, need, _, _ in sorted(needs, key=lambda n: (n[3], n[4], n[0], n[1])):
        take = min(need, max(left.get(item, Z), Z))
        left[item] = left.get(item, Z) - take
        out[(order, item)] = take
    return out


def purchase_units(need: Decimal, pack: Decimal, moq: Decimal) -> Decimal:
    """What to ask a supplier for: whole packs upwards (a weight, bought in its stock unit, to 0.001), then up to the
    supplier's minimum order. Nothing needed is nothing ordered, whatever the minimum."""
    if need <= 0:
        return Z
    step = Decimal("0.001") if pack <= 1 else Decimal(1)
    return max(moq, _up(need / pack, step))


def _up(value: Decimal, multiple: Decimal) -> Decimal:
    return (value / multiple).to_integral_value(rounding=ROUND_CEILING) * multiple
