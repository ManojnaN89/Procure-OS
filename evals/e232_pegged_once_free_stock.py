"""E232: incoming a confirmed check relies on is pegged, so MRP never counts it twice; MRP nets free stock (G2, G4).

Independence: written from WP6, the review's G2 and G4 and the dataset. The shelf is the generator's A0 position
(`truth/truth_stock_position.csv`); the plan needs 100 bearings for PRO-CKN-2627-00001 and 50 for one more order this eval writes.
The arithmetic is in this file: the confirmed check sets aside the usable shelf (40), an acknowledged order promised in
time covers 20 more, and the shortage is 100 - 40 - 20 = 40. MRP then plans 50 bearings with the shelf already set
aside for PRO-CKN-2627-00001 out of the way (40 usable - 40 set aside = 0 free) and the acknowledged order pegged to PRO-CKN-2627-00001's line, so
it counts neither: net 50.

Read back: the check line and the peg from the store check, and the MRP line from `POST /api/mrp/run`.
"""

import csv
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import block1 as b
import env
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E232"
TITLE = "Incoming a confirmed check relies on is pegged; MRP nets free stock and never the same order twice (G2, G4)"
REQUIREMENT = (
    "WP6, G2 and G4: acknowledged supply pegged to an open material request line is not counted again by MRP; a peg is "
    "recorded on confirmation; MRP nets usable stock less what is set aside, not usable stock"
)
PREFIX = "e232"
CKN = "PLT-CKN"
ITEM = "RM-06"  # the bearing: 40 usable at the plant, 100 needed by PRO-CKN-2627-00001
MO_NEED = date(2026, 12, 5)
NEXT_NEED = date(2026, 12, 20)
PRODUCT = "FG-01"  # a Make item: production orders need one
D = Decimal


def run(ctx: Any) -> Outcome:
    env.forget_tenants(PREFIX)
    try:
        return _run(ctx)
    finally:
        env.forget_tenants(PREFIX)


def _run(ctx: Any) -> Outcome:
    from fastapi.testclient import TestClient

    from p2p.main import app
    from p2p.platform import routing, tenants
    from p2p.requests import demand

    out = Outcome(True)
    check = b.Checker(out)
    lib.capture_mail()
    world = lib.build_world(PREFIX)
    try:
        client = TestClient(app)
        report = demand.import_demand(world.db, lib.DATASET, tenant=world.slug)
        check(report.rejected == [], f"the dataset's demand was not loaded: {report.rejected[:3]}")
        shelf = D(
            next(
                r["usable"]
                for r in lib.rows("truth", "truth_stock_position")
                if r["scenario"] == "A0" and r["step"] == "reset" and r["item_code"] == ITEM
            )
        )
        check(shelf == D(40), f"the bearing's A0 shelf is {shelf}, expected 40 (self-check)")

        asked = client.post("/api/material-requests/check", headers=world.headers("Store"), json={})
        check(asked.status_code == 200, f"the check answered {asked.status_code}: {asked.text[:200]}")
        proposals = client.get("/api/store-checks", headers=world.headers("Store")).json()
        mo1 = next(p for p in proposals if str(p.get("order_no")) == "PRO-CKN-2627-00001")
        line = next(ln for ln in mo1["lines"] if ln["item_code"] == ITEM)
        _ordered_for_line(world, line, 20, date(2026, 12, 3))
        mo1 = _recheck(client, world, "PRO-CKN-2627-00001")
        line = next(ln for ln in mo1["lines"] if ln["item_code"] == ITEM)
        expected_short = D(100) - shelf - D(20)
        check(
            (D(line["from_stock"]), D(line["from_incoming"]), D(line["timely"])) == (shelf, D(20), D(20)),
            f"the check gives {line['from_stock']} from stock, {line['from_incoming']} on the order and "
            f"{line['timely']} timely; expected {shelf}, 20 and 20",
        )
        check(
            D(line["uncovered"]) == expected_short,
            f"the check says {line['uncovered']} is short; expected {expected_short} (100 needed, {shelf} set "
            "aside, 20 bought for the line)",
        )

        # when the storekeeper confirms it
        by = client.post(f"/api/store-checks/{mo1['no']}/confirm", headers=world.headers("Store"))
        check(by.status_code == 200, f"confirming answered {by.status_code}: {by.text[:300]}")

        # then the order is pegged to the line, once, for what it gives it
        pegs = world.db.execute(
            text("select po_no, item_code, qty from supply_peg where mr_no = :m"), {"m": mo1["mr_no"]}
        ).all()
        check(
            [(r[1], D(r[2])) for r in pegs] == [(ITEM, D(20))],
            f"the pegs recorded are {pegs}, expected one for {ITEM} of 20",
        )
        reserved = D(
            world.db.execute(
                text("select reserved_qty from material_request_line where mr_no = :m and item_code = :i"),
                {"m": mo1["mr_no"], "i": ITEM},
            ).scalar_one()
        )
        check(reserved == shelf, f"the confirmed check set aside {reserved}, expected the shelf {shelf}")

        # and when MRP plans 50 more of the same bearing, it counts neither the shelf nor that order
        world.db.execute(text("update production_order set status = 'cancelled'"))
        _make_item_bom(world)
        world.db.commit()
        folder = _plan_folder()
        _write_plan(folder)
        report = demand.import_demand(world.db, folder, tenant=world.slug)
        check(report.rejected == [], f"the second plan was not loaded: {report.rejected[:3]}")
        run = client.post("/api/mrp/run", headers=world.role_headers("Planner"), json={})
        check(run.status_code == 200, f"MRP answered {run.status_code}: {run.text[:200]}")
        mrp_line = next(ln for ln in run.json()["lines"] if ln["item_code"] == ITEM)
        check(
            (D(mrp_line["on_hand"]), D(mrp_line["incoming"]), D(mrp_line["net"])) == (D(0), D(0), D(50)),
            f"MRP: on hand {mrp_line['on_hand']}, incoming {mrp_line['incoming']}, net {mrp_line['net']}; expected 0, "
            f"0 and 50 (the shelf is set aside for PRO-CKN-2627-00001 and the order is pegged to it)",
        )
        out.metrics.update({"checks": check.done, "failed": len(check.failed), "pegged": D(20)})
        out.notes.append(
            "G4: MRP reads the shelf the store check reads, less what open material request lines hold, so stock set "
            "aside for one order is not cover for another. G2: the pegged order line is excluded by its peg."
        )
        return out
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(world.slug)


def _recheck(client: Any, world: lib.World, order_no: str) -> dict[str, Any]:
    """The button leaves a check that is waiting for the storekeeper as it is; the order the eval plants is a known
    change, which replaces it (as the event does)."""
    from p2p.platform import audit
    from p2p.requests import material

    asked = client.post("/api/material-requests/check", headers=world.headers("Store"), json={})
    assert asked.status_code == 200, asked.text
    material.store_check(world.db, audit.SYSTEM, tenant=world.slug, trigger="event")
    world.db.commit()
    return next(
        p
        for p in client.get("/api/store-checks", headers=world.headers("Store")).json()
        if str(p.get("order_no")) == order_no
    )


def _write_plan(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "production_order.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["order_no", "product_code", "qty", "need_by", "reason", "location_code", "status"])
        writer.writerow(["MO-E232", PRODUCT, "50", NEXT_NEED.isoformat(), "eval E232", CKN, ""])
    # no component lines: MRP explodes the bill of materials of the Make item


def _ordered_for_line(world: lib.World, line: dict[str, Any], qty: int, promised: date) -> str:
    """A purchase request line bought for this material request line, ordered and acknowledged, promised for a day."""
    db = world.db
    supplier = (
        db.execute(text("select code from supplier where status = 'active' order by code limit 1")).scalars().first()
    )
    req = "REQ-E232"
    for statement, params in (
        ("delete from material_request_buy where request_no = :n", {"n": req}),
        ("delete from po_line where po_no = 'PO-E232'", {}),
        ("delete from po where no = 'PO-E232'", {}),
        ("delete from request_line where request_no = :n", {"n": req}),
        ("delete from request where no = :n", {"n": req}),
    ):
        db.execute(text(statement), params)
    db.execute(
        text(
            "insert into request (no, ship_to_location, type, priority, channel, status, total_value, requester) "
            "values (:no, :loc, 'goods', 'normal', 'planning', 'approved', 0, 'system:system')"
        ),
        {"no": req, "loc": CKN},
    )
    db.execute(
        text(
            "insert into request_line (request_no, line_no, item_code, qty, uom, base_qty, est_price, need_by, status, "
            "stock_qty) values (:no, 1, :item, :q, 'NOS', :q, 100, :need, 'ordered', 0)"
        ),
        {"no": req, "item": line["item_code"], "q": qty, "need": MO_NEED},
    )
    db.execute(
        text("insert into material_request_buy (mr_line_id, request_no, request_line_no, qty) values (:l, :no, 1, :q)"),
        {"l": line["mr_line_id"], "no": req, "q": qty},
    )
    db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, taxable, total) "
            "values ('PO-E232', :s, :loc, 'acknowledged', 1200, 1416)"
        ),
        {"s": supplier, "loc": CKN},
    )
    db.execute(
        text(
            "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, description, qty, uom, "
            "base_qty, unit_price, gst_rate, taxable, need_by, promised_date, source, status) "
            "values ('PO-E232', 1, :req, 1, :item, 'eval', :q, 'NOS', :q, 100, 18, 1200, :need, :promised, "
            "'contract', 'open')"
        ),
        {"req": req, "item": line["item_code"], "q": qty, "need": MO_NEED, "promised": promised},
    )
    db.commit()
    return "PO-E232"


def _make_item_bom(world: lib.World) -> None:
    """The Make item the second plan builds needs a bill of materials in force (one bearing each), as in a real company."""
    bom = world.db.execute(
        text("insert into bom (parent_item_code, version, effective_from, status) values (:p, 1, :f, 'active') returning id"),
        {"p": PRODUCT, "f": date(2026, 4, 1)},
    ).scalar_one()
    world.db.execute(
        text("insert into bom_line (bom_id, line_no, component_item_code, qty_per, uom, scrap_pct) values (:b, 1, :c, 1, 'NOS', 0)"),
        {"b": bom, "c": ITEM},
    )


def _plan_folder() -> Path:
    """A folder of demand files this eval writes, outside the repository."""
    import tempfile

    return Path(tempfile.mkdtemp(prefix="p2p-eval-"))
