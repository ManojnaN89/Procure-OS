"""E225: replenishment counts an open order for stock only by its stock part, and keeps every item's own plan.

Independence: written from the plan's section 1.5-D (reorder point, min/max, MOQ, multiples; incoming that is committed
to another order is not incoming for stock, DF-25) and the review's WP8. The shelf is the dataset's opening balance plus
its usable movement history, the store's set-aside is the earliest-need-first share of what is free (`stock_replay`), and
the restock is the item's own min/max plan from `master/item_location.csv` with its pack size and minimum order from
`master/item.csv`.

Scenario: a company built from the dataset with a production order the ERP sent for 30 pumps, its components including
25 V-belts and 30 seals (both planned min/max at Chakan). The storekeeper confirms the check, which sets the free stock
aside and asks to buy the rest for the order. Then replenishment runs: it must still restock both, because what the open
request buys is for the order and not for stock - the wrong answer (counting it as on its way) would restock nothing -
and the quantity is the plan's own: up to the maximum from the free stock, in whole packs, above the minimum order. A
second run asks for nothing more.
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

ID = "E225"
TITLE = "Replenishment counts an order for production for stock by nothing, and keeps each item's own plan"
REQUIREMENT = (
    "Plan 1.5-D and DF-25: reorder-point and min/max plans, MOQ and pack rounding; an open request or order counts as "
    "on the way for stock only by its stock part, so it neither blocks nor sizes the restock; a second run asks nothing"
)
PREFIX = "e225"
CKN = "PLT-CKN"
ORDER = "MO-E225-1"
NEED_BY = "2026-12-05"
NEED = {"SP-01": "25", "SP-02": "30"}  # the belts and seals the ERP says the order needs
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


def _plan(dataset: Path = lib.DATASET, location: str = CKN) -> dict[str, dict[str, str]]:
    """Each item's plan at the place, as the administrators set it."""
    return {
        r["item_code"]: r
        for r in lib.rows("master", "item_location", dataset)
        if r["location_code"] == location and r["reorder_policy"] not in ("", "none")
    }


def _item(dataset: Path = lib.DATASET) -> dict[str, dict[str, str]]:
    return {r["code"]: r for r in lib.rows("master", "item", dataset)}


def _restock(plan: dict[str, str], free_qty: Decimal, items: dict[str, dict[str, str]]) -> Decimal:
    """What the plan asks for: up to the maximum when the free stock is at or below the reorder point, in purchase units."""
    point = lib.D(plan["reorder_point"]) if plan["reorder_point"] else None
    maximum = lib.D(plan["max_qty"]) if plan["max_qty"] else None
    if point is None or maximum is None or free_qty > point:
        return D(0)
    need = max(maximum - free_qty, D(0))
    item = items[plan["item_code"]]
    return replay.purchase_units(need, lib.D(item["pack_size"]), lib.D(item["moq"]))


def _scenario(check: b.Checker, out: Outcome, world: lib.World) -> None:
    from p2p.platform.sod import user
    from p2p.requests import demand, replenishment

    db, store = world.db, user(world.logins["Store"])
    folder = Path(tempfile.mkdtemp(prefix="e225-"))
    _write(folder / "production_order.csv", ["order_no", "product_code", "qty", "need_by"],
           [[ORDER, "FG-01", "30", NEED_BY]])  # fmt: skip
    _write(folder / "production_order_line.csv", ["order_no", "item_code", "qty", "unit"],
           [[ORDER, item, qty, _unit(item)] for item, qty in sorted(NEED.items())])  # fmt: skip
    report = demand.import_demand(db, folder, tenant=world.slug)
    check(not report.rejected and len(report.material_requests) == 1, f"the order loaded as {report.material_requests}")

    # the storekeeper confirms what the shelf can give the order
    stuck = _confirm_all(db, store, world.slug)
    check(not stuck, f"the check could not be confirmed: {stuck}")
    free_from = replay.free(lib.DATASET, CKN)
    share = replay.share(
        [(ORDER, item, D(qty), date.fromisoformat(NEED_BY), 0) for item, qty in NEED.items()], free_from
    )
    held = {
        str(r[0]): D(r[1])
        for r in db.execute(
            text(
                "select l.item_code, l.reserved_qty from material_request_line l join material_request m on m.no = l.mr_no "
                "where m.order_no = :o"
            ),
            {"o": ORDER},
        )
    }
    check(held == {i: share[(ORDER, i)] for i in NEED}, f"the check set aside {held}, the oracle says "
          f"{ {i: share[(ORDER, i)] for i in NEED} }")  # fmt: skip
    for item, qty in NEED.items():
        bought = db.execute(
            text(
                "select coalesce(sum(rl.qty), 0) from request_line rl join request r on r.no = rl.request_no "
                "join material_request m on m.no = r.source_ref where m.order_no = :o and rl.item_code = :i"
            ),
            {"o": ORDER, "i": item},
        ).scalar_one()
        check(D(bought) == D(qty) - share[(ORDER, item)], f"{item}: the order's request buys {bought}, the shelf "
              f"leaves {D(qty) - share[(ORDER, item)]}")  # fmt: skip

    # what the plan says the shelf needs, with the order's own cover left out of it (DF-25). The position a min/max plan
    # is measured from is the stock on hand less what is set aside; the safety stock guards what may be issued and makes
    # the restock urgent, it does not change the quantity.
    shelf = replay.usable(lib.DATASET, CKN)
    plan, items = _plan(), _item()
    want: dict[str, Decimal] = {}
    wrong: dict[str, Decimal] = {}
    for_need: dict[str, Decimal] = {}
    for item, row in plan.items():
        left = max(shelf.get(item, D(0)) - share.get((ORDER, item), D(0)), D(0))
        for_need[item] = (
            max(lib.D(plan[item]["max_qty"]) - left, D(0)) if left <= lib.D(plan[item]["reorder_point"]) else D(0)
        )
        want[item] = _restock({**row, "item_code": item}, left, items)
        for_production = D(NEED.get(item, "0")) - share.get((ORDER, item), D(0))
        wrong[item] = _restock({**row, "item_code": item}, left + for_production, items)
    check(want != wrong, f"mutation: counting the order's cover as on the way gives the same answer {want}")

    result = replenishment.run(db, as_of=lib.TODAY, dry_run=True)
    made = {ln.item_code: ln for r in result.requests for ln in r.lines}
    for item in sorted(plan):
        if want[item] <= 0:
            check(item not in made, f"{item}: planned nothing, replenishment asked for {made.get(item)}")
            continue
        line = made.get(item)
        check(line is not None, f"{item}: nothing restocked, the plan asks for {want[item]}")
        if line is not None:
            check(line.qty == want[item], f"{item}: restocked {line.qty}, the plan and the free stock say {want[item]}")
            check(line.stock_qty == for_need[item], f"{item}: the restock line says {line.stock_qty} is for stock, "
                  f"the plan asks for {for_need[item]}")  # fmt: skip
    for item in NEED:
        if want[item] > 0:
            check(
                item in made, f"{item}: the order needed it and the plan asks for {want[item]}, nothing was restocked"
            )

    # what the restock asks for is for stock alone: no material request points at it
    replenishment.run(db, as_of=lib.TODAY)  # for real this time: the restock requests are made
    for (no,) in db.execute(text("select no from request where source_ref like 'replenishment:%' order by no")):
        links = db.execute(
            text("select count(*) from material_request_buy where request_no = :n"), {"n": no}
        ).scalar_one()
        check(int(links) == 0, f"restock request {no} is linked to a material request ({links} links)")

    # and a run right after it asks for nothing more: the restock itself is on its way
    again = replenishment.run(db, as_of=lib.TODAY, dry_run=True)
    twice = {ln.item_code for r in again.requests for ln in r.lines}
    check(not (twice & {i for i in plan if want[i] > 0}), f"the second run asked for {twice & set(plan)} again")

    out.metrics.update(
        {
            "planned items": len(plan),
            "items restocked": len([i for i in plan if want[i] > 0]),
            "set aside for the order": str(sum(share.values(), D(0))),
            "quantity restocked": str(sum(want.values(), D(0))),
            "quantity the wrong answer restocks": str(sum(wrong.values(), D(0))),
        }
    )
    out.notes.append(
        "The wrong answer counts the order's request as cover on its way (the pre-DF-25 behaviour): it restocks nothing "
        "for the belts and seals, which is what this eval tells apart."
    )


def _write(path: Path, header: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def _unit(item: str) -> str:
    return next(r["base_uom"] for r in lib.rows("master", "item") if r["code"] == item)


def _requests(db: Any) -> list[str]:
    return [str(r[0]) for r in db.execute(text("select no from request order by no"))]


def _lines_of(db: Any, no: str) -> list[str]:
    return [str(r[0]) for r in db.execute(text("select item_code from request_line where request_no = :n"), {"n": no})]


def _confirm_all(db: Any, actor: Any, slug: str) -> list[str]:
    from p2p.requests import stock_check

    stuck: list[str] = []
    for _ in range(10):
        waiting = stock_check.pending(db)
        if not waiting:
            return stuck
        for proposal in waiting:
            try:
                stock_check.confirm(db, actor, int(_id(db, str(proposal["no"]))), tenant=slug)
            except stock_check.Stale:
                db.rollback()
            except stock_check.StockCheckError as exc:  # noqa: PERF203 - a refusal is worth reporting
                db.rollback()
                stuck.append(str(exc))
    return stuck or ["the proposals did not settle"]


def _id(db: Any, no: str) -> int:
    return int(db.execute(text("select id from stock_check where no = :n"), {"n": no}).scalar_one())
