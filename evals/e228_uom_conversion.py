"""E228: a quantity in another unit converts or is refused with the reason that names it.

Independence: the oracle is the conversion factor this eval chooses and its own Decimal arithmetic (`5 x 0.001`, `12 x
4`), plus the prices in the dataset's own item file. Every expected quantity and amount is computed here; the eval reads
the company's rows with SQL to compare.

Given an item kept in one unit, when the ERP counts it in another unit with no conversion on record, then the row is
refused and the reason names both units — and when the conversion is added, the same row lands as the converted quantity.
An order line in a box of twelve keeps the ERP's quantity in `qty` and ours in `base_qty`, and its taxable value is the
price times the ERP's quantity, not ours.
"""

from decimal import Decimal
from typing import Any

import flow_erp_quality as flow
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E228"
TITLE = "A quantity in another unit converts with the recorded factor, or is refused naming both units"
REQUIREMENT = (
    "WP12 12.4: a unit the ERP sends that is not the item's own converts with the item's own factor, to four places; a "
    "pair with no factor is a refusal that names the two units and what to give; the order line keeps both quantities"
)
PREFIX = "e228"


def run(ctx: Any) -> Outcome:
    out = Outcome(True)
    world = flow.company(PREFIX)
    try:
        _run(out, world)
    finally:
        world.db.close()
    return out


def _on_hand(world: lib.World, item: str, location: str) -> Decimal | None:
    found = world.db.execute(
        text(
            "select on_hand from stock_level where item_code = :i and location_code = :l"
        ),
        {"i": item, "l": location},
    ).scalar()
    return None if found is None else Decimal(str(found))


def _run(out: Outcome, world: lib.World) -> None:
    import tempfile
    from pathlib import Path

    from p2p.erp import uom
    from p2p.platform.sod import user

    folder = Path(tempfile.mkdtemp(prefix="e228-"))
    connection = flow.connected(world, folder)
    plant = lib.location()
    gram_item, box_item = (
        "RM-08",
        "RM-06",
    )  # copper wire is kept in KGS; bearings are kept in NOS
    before = _on_hand(world, gram_item, plant)

    # ---- a unit with no factor is refused, and the reason names both units -----------------------------------------
    flow.write(folder, items=[], stock=[
        {"item_code": gram_item, "location_code": plant, "qty": "5000", "uom": "GMS"}
    ])  # fmt: skip
    refused = flow.sync(world, connection, ["item_master", "stock"])
    flow.check(
        out,
        refused["counts"]["stock"] == {"loaded": 0, "updated": 0, "rejected": 1},
        f"stock: {refused['counts']}",
    )
    reason = str(
        world.db.execute(
            text(
                "select reason from erp_sync_record where run_id = :r and entity = 'stock'"
            ),
            {"r": refused["run_id"]},
        ).scalar_one()
    )
    flow.check(
        out,
        f"{gram_item} is kept in KGS and the ERP sends GMS" in reason,
        f"the refusal does not name both units: {reason}",
    )
    flow.check(
        out,
        _on_hand(world, gram_item, plant) == before,
        "a refused row changed the shelf",
    )

    # ---- the conversion added, the same row lands as the converted quantity ----------------------------------------
    factor = Decimal("0.001")  # one gram is a thousandth of a kilogram
    uom.add(world.db, user(world.logins["Admin"]), gram_item, "GMS", "KGS", factor)
    took = flow.sync(world, connection, ["stock"])
    flow.check(
        out,
        took["counts"]["stock"] == {"loaded": 0, "updated": 1, "rejected": 0},
        f"stock: {took['counts']}",
    )
    expected = (Decimal(5000) * factor).quantize(Decimal("0.0001"))
    flow.check(
        out,
        _on_hand(world, gram_item, plant) == expected,
        f"the shelf is {_on_hand(world, gram_item, plant)}, not {expected}",
    )
    flow.check(
        out,
        uom.factor(world.db, gram_item, "KGS", "GMS") == Decimal(1) / factor,
        "the inverse of the conversion is not the one the eval's factor implies",
    )

    # ---- an order line in a box of twelve keeps both quantities, and is taxed on the ERP's own ---------------------
    box = Decimal(12)
    uom.add(world.db, user(world.logins["Admin"]), box_item, "BOX", "NOS", box)
    price = Decimal(flow.dataset_item(box_item)["standard_price"])
    supplier = lib.rows("master", "supplier")[0]["code"]
    flow.write(folder, pos=[
        {"po_no": "EV-PO-1", "supplier_code": supplier, "location_code": plant, "item_code": box_item,
         "qty": "4", "uom": "BOX", "price": str(price), "promised_date": "2026-12-01", "status": "acknowledged"},
    ])  # fmt: skip
    ordered = flow.sync(world, connection, ["open_po"])
    flow.check(
        out,
        ordered["counts"]["open_po"] == {"loaded": 1, "updated": 0, "rejected": 0},
        f"orders: {ordered['counts']}",
    )
    line = (
        world.db.execute(
            text(
                "select qty, uom, base_qty, taxable, unit_price from po_line where po_no = 'EV-PO-1'"
            )
        )
        .mappings()
        .one()
    )
    flow.check(
        out,
        Decimal(line["qty"]) == Decimal(4),
        f"our quantity crowded out the ERP's: {line['qty']}",
    )
    flow.check(
        out, str(line["uom"]) == "BOX", f"the line keeps the ERP's unit: {line['uom']}"
    )
    want_base = (Decimal(4) * box).quantize(Decimal("0.0001"))
    flow.check(
        out,
        Decimal(line["base_qty"]) == want_base,
        f"base_qty is {line['base_qty']}, not {want_base}",
    )
    want_taxable = (Decimal(4) * price).quantize(Decimal("0.01"))
    flow.check(
        out,
        Decimal(line["taxable"]) == want_taxable,
        f"taxable is {line['taxable']}, not {want_taxable}",
    )

    out.metrics = {
        "grams to kilograms": f"5000 GMS = {expected} KGS",
        "boxes to pieces": f"4 BOX = {want_base} NOS",
        "order taxable": str(want_taxable),
    }
    out.notes.append(
        "The refused row is the conflict report: it is kept in the run's own record with the two units and what to give, "
        "and the shelf is untouched, so a missing factor can never turn into a guessed quantity."
    )
