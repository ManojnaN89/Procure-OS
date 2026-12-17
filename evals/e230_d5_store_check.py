"""E230: the store check counts an acknowledged order bought for the line only when it is usable before the need (D-5).

Independence: written from the review's WP6 task 6.1, Q11 and the dataset only. The oracle is the generator's own stock
position (`truth/truth_stock_position.csv`, scenario A0 at reset) and the plan (`inputs/production_order_line.csv`): the
cover is the shelf up to what the line lacks, and the shortfall is the rest. An acknowledged order bought for the line
adds cover up to its quantity, but only when its arrival plus the company's receiving and inspection buffer (working days
on the plant's calendar) is on or before the need date. Nothing here reads the platform's own rules.

Scenarios: the demo's own plan (PRO-CKN-2627-00001's ten materials) gives the A0 cover and shortfall; an acknowledged order for 30
castings bought for PRO-CKN-2627-00001's line, promised before the need, raises the cover by 30 and lowers the shortfall by 30; with a
two-day buffer and a promise on Friday 4 Dec for a Saturday 5 Dec need it counts for nothing (the latest arrival is
Thursday 3 Dec), and promised Thursday 3 Dec it counts again. Every check is read back from `GET /api/store-checks`.
"""

import csv
import uuid
from datetime import date
from decimal import Decimal
from typing import Any

import block1 as b
import env
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E230"
TITLE = "The store check counts an acknowledged order bought for the line only when it is usable before the need (D-5)"
REQUIREMENT = (
    "WP6 task 6.1, Q11, G1 and G5: an acknowledged order counts as cover in the store check when its arrival plus the "
    "receiving and inspection buffer is usable by the need date; nothing is reserved and nothing is bought while the "
    "check is a proposal"
)
PREFIX = "e230"
CKN = "PLT-CKN"
NEED = date(2026, 12, 5)
ITEM = "RM-01"  # the casting: none on the shelf, so its cover is only what a supplier has promised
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

        shelf = {
            r["item_code"]: D(r["usable"]) - D(r["reserved"]) - D(r["safety_stock"])
            for r in lib.rows("truth", "truth_stock_position")
            if r["scenario"] == "A0" and r["step"] == "reset" and r["location_code"] == CKN
        }
        needs = {r["item_code"]: D(r["qty"]) for r in _inputs() if r["order_no"] == "PRO-CKN-2627-00001"}
        expected = {i: min(qty, max(shelf.get(i, D(0)), D(0))) for i, qty in needs.items()}
        expected_short = {i: qty - expected[i] for i, qty in needs.items() if qty > expected[i]}

        # when the store runs a check on the demo's own plan
        mo1 = _check(client, world)["PRO-CKN-2627-00001"]
        got = {i: D(ln["from_stock"]) for i, ln in mo1.items()}
        short = {i: D(ln["uncovered"]) for i, ln in mo1.items() if D(ln["uncovered"]) > 0}
        check(got == expected, f"A0: the check sets aside {got}, the truth file and the plan give {expected}")
        check(short == expected_short, f"A0: the shortfall is {short}, expected {expected_short}")
        check(
            world.db.execute(text("select count(*) from stock_movement where source = 'platform'")).scalar_one() == 0,
            "reading a proposal moved stock",
        )
        check(
            world.db.execute(text("select count(*) from material_request_line where reserved_qty > 0")).scalar_one()
            == 0,
            "a proposal set stock aside before anyone confirmed it",
        )

        # when an order for 30 castings is bought for the line, promised two days before the need
        po = _ordered_for_line(world, mo1[ITEM], 30, date(2026, 12, 3))
        line = _check(client, world)["PRO-CKN-2627-00001"][ITEM]
        check(
            (D(line["from_incoming"]), D(line["from_stock"]), D(line["timely"]), D(line["late"]))
            == (D(30), D(0), D(30), D(0)),
            f"D-5: the casting's line says {line['from_incoming']} on an order, {line['from_stock']} from stock, "
            f"{line['timely']} timely and {line['late']} late; expected 30, 0, 30 and 0 (50 needed, promised in time)",
        )

        # and when the company's receiving and inspection buffer is two working days, that promise is too late
        _setting(world, "receiving_buffer_days", "2")
        _promised(world, po, date(2026, 12, 4))
        line = _check(client, world)["PRO-CKN-2627-00001"][ITEM]
        check(
            (D(line["from_incoming"]), D(line["timely"]), D(line["late"])) == (D(0), D(0), D(30)),
            f"buffer 2: a promise on Friday 4 Dec for Saturday 5 Dec gives {line['from_incoming']} on an order, "
            f"{line['timely']} timely and {line['late']} late; expected 0, 0 and 30 (the latest arrival is Thu 3 Dec)",
        )

        # a promise that is still usable with the buffer (Thursday 3 Dec) counts again
        _promised(world, po, date(2026, 12, 3))
        line = _check(client, world)["PRO-CKN-2627-00001"][ITEM]
        check(
            (D(line["from_incoming"]), D(line["timely"])) == (D(30), D(30)),
            "buffer 2: a promise on Thursday 3 Dec is usable by Saturday 5 Dec and must count",
        )
        out.metrics.update({"checks": check.done, "failed": len(check.failed), "lines": len(mo1)})
        out.notes.append(
            "The buffer is counted forward from the arrival on the place's calendar (two working days after Friday "
            "4 Dec is Monday 7 Dec for the Monday-to-Saturday plant), which is what 'usable before the need date' means."
        )
        return out
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(world.slug)


def _inputs() -> list[dict[str, str]]:
    with (lib.DATASET / "inputs" / "production_order_line.csv").open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _check(client: Any, world: lib.World) -> dict[str, dict[str, dict[str, Any]]]:
    """Run the store check and read the proposals back as the storekeeper sees them. The button leaves a check that is
    waiting for the storekeeper as it is; a known change (the order the eval plants) replaces it, as the event does."""
    from p2p.platform import audit
    from p2p.requests import material

    asked = client.post("/api/material-requests/check", headers=world.headers("Store"), json={})
    assert asked.status_code == 200, asked.text
    material.store_check(world.db, audit.SYSTEM, tenant=world.slug, trigger="event")
    world.db.commit()
    listed = client.get("/api/store-checks", headers=world.headers("Store"))
    assert listed.status_code == 200, listed.text
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for proposal in listed.json():
        out[str(proposal["order_no"])] = {ln["item_code"]: ln for ln in proposal["lines"]}
    assert out, "the check proposed nothing"
    return out


def _ordered_for_line(world: lib.World, line: dict[str, Any], qty: int, promised: date) -> str:
    """A purchase request line bought for this material request line, ordered and acknowledged, promised for a day.
    Returns the order's number."""
    db = world.db
    supplier = (
        db.execute(text("select code from supplier where status = 'active' order by code limit 1")).scalars().first()
    )
    tag = uuid.uuid4().hex[:6]
    req = f"REQ-E230-{tag}"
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
        {"no": req, "item": line["item_code"], "q": qty, "need": NEED},
    )
    db.execute(
        text("insert into material_request_buy (mr_line_id, request_no, request_line_no, qty) values (:l, :no, 1, :q)"),
        {"l": line["mr_line_id"], "no": req, "q": qty},
    )
    po = f"PO-E230-{tag}"
    db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, taxable, total) "
            "values (:no, :s, :loc, 'acknowledged', 1200, 1416)"
        ),
        {"no": po, "s": supplier, "loc": CKN},
    )
    db.execute(
        text(
            "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, description, qty, uom, "
            "base_qty, unit_price, gst_rate, taxable, need_by, promised_date, source, status) "
            "values (:no, 1, :req, 1, :item, 'eval', :q, 'NOS', :q, 100, 18, 1200, :need, :promised, 'contract', "
            "'open')"
        ),
        {"no": po, "req": req, "item": line["item_code"], "q": qty, "need": NEED, "promised": promised},
    )
    db.commit()
    return po


def _promised(world: lib.World, po: str, promised: date) -> None:
    """The supplier's promise for that order moves."""
    world.db.execute(text("update po_line set promised_date = :p where po_no = :n"), {"p": promised, "n": po})
    world.db.commit()


def _setting(world: lib.World, key: str, value: str) -> None:
    world.db.execute(
        text(
            "insert into org_setting (key, value, description) values (:k, :v, 'eval E230') "
            "on conflict (key) do update set value = :v"
        ),
        {"k": key, "v": value},
    )
    world.db.commit()
