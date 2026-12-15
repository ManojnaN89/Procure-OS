"""E233: a second MRP run after a release buys only the delta (G3, Q12).

Independence: written from WP6, Q12 and the plan this eval writes (`production_order.csv`): 50 castings needed on
5 December, then 60 after the ERP raises the plan. The arithmetic in this file: the first release asks for 50; a second
run sees the open requirement as supply and asks for nothing; the raised plan asks for 10 more, so the requirements add
up to 60 and never to 110.

Read back: `POST /api/mrp/run`, `POST /api/mrp/runs/{no}/release` and the requirements the store sees (`GET
/api/material-requests` is not needed: the requirement rows are what the release writes, read as the plan's own
quantities).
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

ID = "E233"
TITLE = "A second MRP run after a release buys only the delta, and a raised plan buys its increase once (G3, Q12)"
REQUIREMENT = (
    "WP6, G3 and Q12: releasing run 2 after run 1 must not buy the same requirement twice; a plan that grows by ten "
    "buys ten; the requirements add up to the plan"
)
PREFIX = "e233"
CKN = "PLT-CKN"
NEED = date(2026, 12, 5)
ITEM = "RM-01"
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
        folder = _plan_folder()
        _write(folder, 50)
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

        # when the planner runs MRP and releases the plan
        first = _run_mrp(check, client, world)
        released = client.post(f"/api/mrp/runs/{first}/release", headers=world.role_headers("Planner"))
        check(
            released.status_code == 200,
            f"releasing the first run answered {released.status_code}: {released.text[:300]}",
        )
        want = D(50) - shelf
        check(
            _requirements(world, ITEM) == want,
            f"a release for 50 with a shelf of {shelf} asked for {_requirements(world, ITEM)}, expected {want}",
        )

        # and when run 2 is released, nothing is bought again
        second = _run_mrp(check, client, world)
        detail = client.get(f"/api/mrp/runs/{second}", headers=world.role_headers("Planner")).json()
        line = next(ln for ln in detail["lines"] if ln["item_code"] == ITEM)
        check(
            (D(line["incoming"]), D(line["net"])) == (want, D(0)),
            f"run 2: incoming {line['incoming']}, net {line['net']}; expected {want} (the open requirement) and 0",
        )
        again = client.post(f"/api/mrp/runs/{second}/release", headers=world.role_headers("Planner"))
        # nothing new is short: refused when no line has anything to make or buy; a Make item's plan line (the
        # production order is the ERP's) still lists what to make, and then no material request is written
        nothing_bought = again.status_code == 200 and not again.json().get("material_requests")
        check(
            (again.status_code == 422 and "nothing new is short" in again.text) or nothing_bought,
            f"releasing run 2 answered {again.status_code}: {again.text[:200]}",
        )
        check(
            _requirements(world, ITEM) == want,
            f"the second release bought again: {_requirements(world, ITEM)} requirements",
        )

        # when the plan grows to sixty, only the ten more are asked for
        _write(folder, 60)
        report = demand.import_demand(world.db, folder, tenant=world.slug)
        check(report.rejected == [], f"the raised plan was not loaded: {report.rejected[:3]}")
        third = _run_mrp(check, client, world)
        detail = client.get(f"/api/mrp/runs/{third}", headers=world.role_headers("Planner")).json()
        line = next(ln for ln in detail["lines"] if ln["item_code"] == ITEM)
        check(
            (D(line["incoming"]), D(line["net"])) == (want, D(10)),
            f"run 3: incoming {line['incoming']}, net {line['net']}; expected {want} and 10",
        )
        out_of = client.post(f"/api/mrp/runs/{third}/release", headers=world.role_headers("Planner"))
        check(out_of.status_code == 200, f"releasing run 3 answered {out_of.status_code}: {out_of.text[:300]}")
        check(
            _requirements(world, ITEM) == D(60) - shelf,
            f"the requirements add up to {_requirements(world, ITEM)}, expected {D(60) - shelf} (the plan, once)",
        )
        out.metrics.update(
            {"checks": check.done, "failed": len(check.failed), "requirements": _requirements(world, ITEM)}
        )
        out.notes.append(
            "The plan is a Make item with a one-casting bill of materials, so MRP explodes it; the shelf is the generator's A0 position (none)."
        )
        return out
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(world.slug)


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


def _run_mrp(check: b.Checker, client: Any, world: lib.World) -> str:
    run = client.post("/api/mrp/run", headers=world.role_headers("Planner"), json={})
    check(run.status_code == 200, f"MRP answered {run.status_code}: {run.text[:200]}")
    return str(run.json()["no"])


def _requirements(world: lib.World, item: str) -> Decimal:
    found = world.db.execute(
        text("select coalesce(sum(qty), 0) from material_requirement where item_code = :i and source_kind = 'mrp'"),
        {"i": item},
    ).scalar_one()
    return D(found)


def _write(folder: Path, qty: int) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "production_order.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["order_no", "product_code", "qty", "need_by", "reason", "location_code", "status"])
        writer.writerow(["MO-E233", PRODUCT, str(qty), NEED.isoformat(), "eval E233", CKN, ""])
    # no component lines: MRP explodes the bill of materials of the Make item


def _plan_folder() -> Path:
    """A folder of demand files this eval writes, outside the repository."""
    import tempfile

    return Path(tempfile.mkdtemp(prefix="p2p-eval-"))
