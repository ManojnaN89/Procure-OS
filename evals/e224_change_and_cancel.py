"""E224: a change to the ERP's demand, and its cancel, recompute what is set aside.

Independence: written from the plan's section 1.7 ("recompute on change; release on cancel; no double reservation") and
the review's Q21. The shelf is the dataset's opening balance plus its usable movement history, the needs are its bill of
materials times my order quantities, and free stock goes earliest need-by first (`stock_replay`). With one order and one
line per item, what a line holds after any change is what its new need can take from the shelf it started with.

Scenario, one company built from the dataset:
- MO-E224-1 for 60 pumps: the check sets aside the oracle's share and one purchase request asks for the rest.
- the ERP asks for more of one material (RM-03 60 -> 120) and less of another (RM-06 120 -> 80): the change proposes a
  fresh check; confirming it sets aside exactly the new share (the increase comes off the shelf, the decrease is given
  back) and the request buys only what nothing covers.
- the ERP cancels the order: nothing is held any more, its request is cancelled, and the shelf is free again - which the
  next order then gets, up to what it needs.
"""

import csv
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import block1 as b
import env
import lib
import stock_replay as replay
from lib import Outcome
from sqlalchemy import text

ID = "E224"
TITLE = (
    "A change or a cancel of the ERP's demand recomputes the set-aside: more taken, the extra given back, then freed"
)
REQUIREMENT = (
    "Plan 1.7 and Q21: a changed need recomputes the reservation (no double reservation, never above the need), a lower "
    "need releases what it no longer needs, a cancelled order releases all of it and its request is cut"
)
PREFIX = "e224"
CKN = "PLT-CKN"
ORDER = "MO-E224-1"
NEED_BY = "2026-12-05"
FIRST_QTY = "10"
# the ERP's second word on the same order: 60 pumps, but fewer impellers and much less copper wire than its own
# bill of materials first implied
CHANGED_QTY = "60"
CHANGED = {"RM-03": "20", "RM-08": "5"}
NEXT = "MO-E224-2"
NEXT_QTY = "20"
D = Decimal


def run(ctx: Any) -> Outcome:
    env.forget_tenants(PREFIX)
    try:
        return _run(ctx)
    finally:
        env.forget_tenants(PREFIX)


def _run(ctx: Any) -> Outcome:
    out = Outcome(True)
    check = b.Checker(out)
    lib.capture_mail()
    world = lib.build_world(PREFIX)
    try:
        _scenario(check, out, world)
    finally:
        world.db.close()
    out.metrics.update({"checks": check.done, "failed": len(check.failed)})
    return out


def _folder(qty: str, *, lines: dict[str, str] | None = None, status: str = "") -> Path:
    """The ERP's files for one order: its header, and its components unless only the header is sent."""
    folder = Path(tempfile.mkdtemp(prefix="e224-"))
    _write(folder / "production_order.csv", ["order_no", "product_code", "qty", "need_by", "status"],
           [[ORDER, "FG-01", qty, NEED_BY, status]])  # fmt: skip
    parts = (
        lines
        if lines is not None
        else {i: f"{n.normalize():f}" for i, n in replay.bom(lib.DATASET, "FG-01", qty).items()}
    )
    _write(
        folder / "production_order_line.csv",
        ["order_no", "item_code", "qty", "unit"],
        [[ORDER, item, need, _unit(item)] for item, need in sorted(parts.items())],
    )
    return folder


def _write(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def _unit(item: str) -> str:
    return next(r["base_uom"] for r in lib.rows("master", "item") if r["code"] == item)


def _held(db: Any) -> dict[str, Decimal]:
    return {
        str(r[0]): D(r[1])
        for r in db.execute(
            text(
                "select l.item_code, l.reserved_qty from material_request_line l join material_request m on m.no = l.mr_no "
                "where m.order_no = :o"
            ),
            {"o": ORDER},
        )
    }


def _buying(db: Any) -> dict[str, Decimal]:
    """What a request still asks for, per item, for this order's material request."""
    return {
        str(r[0]): D(r[1])
        for r in db.execute(
            text(
                "select rl.item_code, sum(rl.qty) from request_line rl join request r on r.no = rl.request_no "
                "join material_request m on m.no = r.source_ref where m.order_no = :o "
                "and r.status not in ('cancelled', 'rejected') and rl.status <> 'cancelled' group by rl.item_code"
            ),
            {"o": ORDER},
        )
    }


def _scenario(check: b.Checker, out: Outcome, world: lib.World) -> None:
    from p2p.platform.sod import user
    from p2p.requests import demand

    db, store = world.db, user(world.logins["Store"])
    free = replay.free(lib.DATASET, CKN)

    def by_item(needs: dict[str, str]) -> dict[str, Decimal]:
        return {item: replay.share([(ORDER, item, D(qty), date.fromisoformat(NEED_BY), 0)], free)[(ORDER, item)]
                for item, qty in needs.items()}  # fmt: skip

    # ---- the order arrives, and the storekeeper confirms what it needs ------------------------------------------
    first = {i: f"{n.normalize():f}" for i, n in replay.bom(lib.DATASET, "FG-01", FIRST_QTY).items()}
    report = demand.import_demand(db, _folder(FIRST_QTY), tenant=world.slug)
    check(not report.rejected, f"the order was refused: {report.rejected[:2]}")
    stuck = _confirm_all(db, store, world.slug)
    check(not stuck, f"the first check could not be confirmed: {stuck}")
    want = by_item(first)
    got = _held(db)
    check(got == {k: v for k, v in want.items() if k in got}, f"the first check set aside {got}, the oracle {want}")
    check(_buying(db) == {i: D(q) - want[i] for i, q in first.items() if D(q) > want[i]},
          f"the first shortfall request buys {_buying(db)}, the shelf leaves "
          f"{ {i: D(q) - want[i] for i, q in first.items() if D(q) > want[i]} }")  # fmt: skip

    # ---- the ERP asks for more of the same order, and for less of two materials --------------------------------
    changed = {**{i: f"{n.normalize():f}" for i, n in replay.bom(lib.DATASET, "FG-01", CHANGED_QTY).items()}, **CHANGED}
    report = demand.import_demand(db, _folder(CHANGED_QTY, lines=changed), tenant=world.slug)
    check(report.rows_changed >= len(changed), f"{report.rows_changed} rows changed, the ERP re-sent {len(changed)}")
    stuck = _confirm_all(db, store, world.slug)
    check(not stuck, f"the check the change proposed could not be confirmed: {stuck}")
    want = by_item(changed)
    got = _held(db)
    bought = _buying(db)
    for item, qty in changed.items():
        check(
            got.get(item) == want[item], f"after the change {item}: set aside {got.get(item)}, the oracle {want[item]}"
        )
        check(got.get(item, D(0)) <= D(qty), f"after the change {item}: {got.get(item)} set aside for a need of {qty}")
        check(got.get(item, D(0)) + bought.get(item, D(0)) <= D(qty), f"after the change {item}: set aside "
              f"{got.get(item)} plus {bought.get(item)} bought is above the need {qty}")  # fmt: skip
    check(got["RM-03"] > by_item(first)["RM-03"], "the increase did not take more of the impellers off the shelf")
    check(
        got["RM-08"] == D(CHANGED["RM-08"]) < by_item(first)["RM-08"], "the decrease did not give the copper wire back"
    )
    check(got["RM-06"] > by_item(first)["RM-06"], "the bigger order took no more bearings")

    # ---- the ERP cancels the order ------------------------------------------------------------------------------
    report = demand.import_demand(db, _folder(CHANGED_QTY, status="cancelled"), tenant=world.slug)
    check(report.rows_changed == 1, f"the cancel changed {report.rows_changed} rows, expected the order")
    held = _held(db)
    check(held == {} or all(v == 0 for v in held.values()), f"after the cancel {held} is still set aside")
    status = db.execute(text("select status from material_request m where m.order_no = :o"), {"o": ORDER}).scalar_one()
    check(status == "cancelled", f"after the cancel the material request is {status}")
    open_requests = db.execute(
        text(
            "select count(*) from request r join material_request m on m.no = r.source_ref "
            "where m.order_no = :o and r.status not in ('cancelled', 'rejected')"
        ),
        {"o": ORDER},
    ).scalar_one()
    check(int(open_requests) == 0, f"after the cancel {open_requests} purchase request(s) still live")

    # ---- the shelf the cancel freed goes to the next order, up to what it needs ----------------------------------
    parts = {i: f"{n.normalize():f}" for i, n in replay.bom(lib.DATASET, "FG-01", NEXT_QTY).items()}
    folder = Path(tempfile.mkdtemp(prefix="e224-"))
    _write(folder / "production_order.csv", ["order_no", "product_code", "qty", "need_by"],
           [[NEXT, "FG-01", NEXT_QTY, "2026-12-10"]])  # fmt: skip
    _write(folder / "production_order_line.csv", ["order_no", "item_code", "qty", "unit"],
           [[NEXT, item, need, _unit(item)] for item, need in sorted(parts.items())])  # fmt: skip
    report = demand.import_demand(db, folder, tenant=world.slug)
    check(not report.rejected, f"the next order was refused: {report.rejected[:2]}")
    stuck = _confirm_all(db, store, world.slug)
    check(not stuck, f"the next order's check could not be confirmed: {stuck}")
    want = {i: min(D(q), free[i]) for i, q in parts.items()}
    got = {
        str(r[0]): D(r[1])
        for r in db.execute(
            text(
                "select l.item_code, l.reserved_qty from material_request_line l join material_request m on m.no = l.mr_no "
                "where m.order_no = :o"
            ),
            {"o": NEXT},
        )
    }
    check(got == want, f"the next order holds {got}, the freed shelf gives {want}")

    out.metrics.update(
        {
            "components": len(first),
            "changed": len(CHANGED),
            "held after the change": str(sum(by_item(changed).values(), D(0))),
            "held after the cancel": str(sum(held.values(), D(0))) if held else "0",
        }
    )
    out.notes.append(
        "One order and one line per item, so what a line holds after a change is what its new need can take from the "
        "shelf it started with: the oracle needs no replay of the platform's own earlier allocation."
    )


def _confirm_all(db: Any, actor: Any, slug: str) -> list[str]:
    """Confirm every proposal waiting, as a storekeeper working the screen does. Returns what could not be confirmed."""
    from p2p.requests import stock_check

    stuck: list[str] = []
    for _ in range(10):
        waiting = stock_check.pending(db)
        if not waiting:
            return stuck
        for proposal in waiting:
            try:
                stock_check.confirm(db, actor, _id(db, str(proposal["no"])), tenant=slug)
            except stock_check.Stale:
                db.rollback()
            except stock_check.StockCheckError as exc:  # noqa: PERF203 - a refusal is worth reporting
                db.rollback()
                stuck.append(str(exc))
    return stuck or ["the proposals did not settle"]


def _id(db: Any, no: str) -> int:
    return int(db.execute(text("select id from stock_check where no = :n"), {"n": no}).scalar_one())
