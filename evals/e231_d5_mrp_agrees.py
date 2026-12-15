"""E231: MRP counts acknowledged incoming only when it is usable before the need date, by the same rule (D-5, G5).

Independence: written from WP6, Q11 and the dataset. The plan is one production order for a Make item (one casting each, a bill of materials set up here) at the plant
(`production_order.csv` written here, need 5 Dec, 50 pieces); the shelf is the generator's A0 position
(`truth/truth_stock_position.csv`, none of this casting); the order is this eval's, promised on a day it chooses. The
arithmetic in this file: cover counts it only when its arrival plus the receiving and inspection buffer (working days on
the plant's calendar) is on or before the need, and the net is 50 less the shelf less that cover.

Scenarios: promised two days before the need, the run counts 30 and nets 20; with a two-day buffer and a promise on
Friday 4 Dec (past the latest arrival, Thursday 3 Dec) it counts nothing and nets 50; promised Thursday 3 Dec it counts 30
again. The figures the
run stores are read back from `GET /api/mrp/runs/{no}`.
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

ID = "E231"
TITLE = "MRP counts acknowledged incoming only when it is usable before the need, by the same buffer rule (D-5)"
REQUIREMENT = (
    "WP6 task 6.1, Q11 and G5: the receiving and inspection buffer is in working days of the place's calendar in MRP "
    "netting too; supply promised before the need but not usable by it is not cover"
)
PREFIX = "e231"
CKN = "PLT-CKN"
PRODUCT = "FG-01"  # a Make item: production orders need one
NEED = date(2026, 12, 5)
ITEM = "RM-01"
PLAN = 50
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
        folder = _plan_folder()
        _write(folder)
        report = demand.import_demand(world.db, folder, tenant=world.slug)
        check(report.rejected == [], f"the plan was not loaded: {report.rejected[:3]}")
        _make_item_bom(world)
        shelf = D(
            next(
                r["usable"]
                for r in lib.rows("truth", "truth_stock_position")
                if r["scenario"] == "A0" and r["step"] == "reset" and r["item_code"] == ITEM
            )
        )
        check(shelf == D(0), f"the casting's A0 shelf is {shelf}, expected none (self-check)")

        po = _promise(world, D(30), date(2026, 12, 3))
        _figures(check, client, world, incoming=D(30), net=D(PLAN - 30))

        _setting(world, "receiving_buffer_days", "2")
        _mrp_buffer(world, 2)
        _promised(world, po, date(2026, 12, 4))
        _figures(check, client, world, incoming=D(0), net=D(PLAN))

        _promised(world, po, date(2026, 12, 3))
        _figures(check, client, world, incoming=D(30), net=D(PLAN - 30))

        out.metrics.update({"checks": check.done, "failed": len(check.failed), "plan": PLAN})
        out.notes.append(
            "The buffer is a company policy this eval sets; the latest arrival (Saturday 5 Dec moved back two working "
            "days on the plant calendar is Thursday 3 Dec) is in this file."
        )
        return out
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(world.slug)


def _figures(check: b.Checker, client: Any, world: lib.World, *, incoming: Decimal, net: Decimal) -> None:
    """Run MRP and compare one plan line's incoming and net with the rule's arithmetic (the planner's own login: the
    Admin role is setup only and holds no business permission)."""
    planner = world.role_headers("Planner")
    run = client.post("/api/mrp/run", headers=planner, json={})
    check(run.status_code == 200, f"MRP answered {run.status_code}: {run.text[:200]}")
    detail = client.get(f"/api/mrp/runs/{run.json()['no']}", headers=planner).json()
    line = next(ln for ln in detail["lines"] if ln["item_code"] == ITEM)
    check(
        (D(line["gross"]), D(line["on_hand"]), D(line["incoming"]), D(line["net"])) == (D(PLAN), D(0), incoming, net),
        f"MRP: gross {line['gross']}, on hand {line['on_hand']}, incoming {line['incoming']}, net {line['net']}; "
        f"expected {PLAN}, 0, {incoming}, {net}",
    )


def _write(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "production_order.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["order_no", "product_code", "qty", "need_by", "reason", "location_code", "status"])
        writer.writerow(["MO-E231", PRODUCT, str(PLAN), NEED.isoformat(), "eval E231", CKN, ""])
    # no component lines: MRP explodes the bill of materials of the Make item


def _make_item_bom(world: lib.World) -> None:
    """The Make item the plan builds needs a bill of materials in force (one casting each), as in a real company."""
    bom = world.db.execute(
        text("insert into bom (parent_item_code, version, effective_from, status) values (:p, 1, :f, 'active') returning id"),
        {"p": PRODUCT, "f": date(2026, 4, 1)},
    ).scalar_one()
    world.db.execute(
        text("insert into bom_line (bom_id, line_no, component_item_code, qty_per, uom, scrap_pct) values (:b, 1, :c, 1, 'NOS', 0)"),
        {"b": bom, "c": ITEM},
    )
    world.db.commit()


def _promise(world: lib.World, qty: Decimal, promised: date) -> str:
    db = world.db
    supplier = (
        db.execute(text("select code from supplier where status = 'active' order by code limit 1")).scalars().first()
    )
    no = "PO-E231"
    db.execute(text("delete from po_line where po_no = :n"), {"n": no})
    db.execute(text("delete from po where no = :n"), {"n": no})
    db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, taxable, total) "
            "values (:no, :s, :loc, 'acknowledged', 1200, 1416)"
        ),
        {"no": no, "s": supplier, "loc": CKN},
    )
    db.execute(
        text(
            "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, description, qty, uom, "
            "base_qty, unit_price, gst_rate, taxable, need_by, promised_date, source, status) "
            "values (:no, 1, '', 0, :item, 'eval', :q, 'NOS', :q, 100, 18, 1200, :need, :promised, 'contract', 'open')"
        ),
        {"no": no, "item": ITEM, "q": qty, "need": NEED, "promised": promised},
    )
    db.execute(
        text(
            "insert into po_line_source (po_no, po_line_no, request_no, request_line_no, qty, need_by) "
            "select po_no, line_no, request_no, request_line_no, qty, need_by from po_line where po_no = :no"
        ),
        {"no": no},
    )  # an order line carries its one source, as the order service and the ERP load make it
    db.commit()
    return no


def _promised(world: lib.World, po: str, promised: date) -> None:
    world.db.execute(text("update po_line set promised_date = :p where po_no = :n"), {"p": promised, "n": po})
    world.db.commit()


def _mrp_buffer(world: lib.World, days: int) -> None:
    """MRP takes its receiving and inspection buffer from its own versioned planning policy (the store check from the
    company setting): the casting's policy gets the same number of working days, in force from the eval's day."""
    with lib.owner_session(world.slug) as db:
        db.execute(
            text(
                "insert into mrp_policy_version (item_code, effective_from, lot_mode, fixed_lot, pack_qty, fence_workdays, "
                "date_tolerance_workdays, qty_tolerance, qty_quantum, receiving_buffer_workdays, rounding_policy, "
                "created_by, reason) select :i, :d, lot_mode, fixed_lot, pack_qty, fence_workdays, "
                "date_tolerance_workdays, qty_tolerance, qty_quantum, :b, rounding_policy, 'eval', 'eval E231' "
                "from mrp_policy_version where item_code is null order by effective_from desc, revision desc limit 1"
            ),
            {"i": ITEM, "d": date(2026, 11, 6), "b": days},
        )
        db.commit()


def _setting(world: lib.World, key: str, value: str) -> None:
    world.db.execute(
        text(
            "insert into org_setting (key, value, description) values (:k, :v, 'eval E231') "
            "on conflict (key) do update set value = :v"
        ),
        {"k": key, "v": value},
    )
    world.db.commit()


def _plan_folder() -> Path:
    """A folder of demand files this eval writes, outside the repository."""
    import tempfile

    return Path(tempfile.mkdtemp(prefix="p2p-eval-"))
