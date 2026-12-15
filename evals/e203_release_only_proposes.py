"""E203: releasing an MRP run asks the store to look; it never reserves stock and never buys by itself.

Independence: the expected rows are the design's, not the code's. `erp/mrp_expected.csv` (the generator's hand-worked
answer, not the platform's arithmetic) says 13 bought items are short; the release must write exactly one net requirement
per item, at the line's need date and planned quantity. The stock check it proposes must be `proposed`, not confirmed,
and every material request line's `reserved_qty` must still be 0. No stock movement may be posted by the release.

When the planner releases MRP on the demo company, then every requirement is `basis='net'` (the plan has already netted),
the store check waits for the storekeeper, and neither the shelf nor the reservation changed.
"""

from decimal import Decimal
from typing import Any

import flow_mrp
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E203"
TITLE = "An MRP release only asks the store: net requirements, nothing reserved, a proposed check"
REQUIREMENT = (
    "ERP -> MRP -> store check: release writes basis='net' requirements and one draft check with status proposed; "
    "reserved_qty stays 0 and no stock moves until the storekeeper confirms"
)
PREFIX = "e203"


def run(ctx: Any) -> Outcome:
    out = Outcome(True)
    why = flow_mrp.missing_erp()
    if why:
        return flow_mrp.skip(out, why)
    company = flow_mrp.make(PREFIX, with_mrp=True)
    try:
        _run(out, company)
    finally:
        company.close()
    return out


def _run(out: Outcome, company: flow_mrp.Company) -> None:
    db = company.db
    expected = {
        r["item_code"]: (lib.D(r["planned_qty"]), r["need_date"], r["uom"])
        for r in flow_mrp.erp_rows("mrp_expected")
        if r["make_or_buy"] == "buy" and lib.D(r["planned_qty"]) > 0 and lib.D(r["net"]) > 0
    }
    flow_mrp.check(
        out, len(expected) == 13, f"the answer key has {len(expected)} short bought items, this eval expects 13"
    )

    # ---- given: the run, and nothing released or reserved -----------------------------------------------------
    run = flow_mrp.run_mrp(company)
    # The demo company starts with its own opening request (the seals for PRO-CKN-2627-00002, already checked and bought), so the
    # release is judged on what it adds: every row below is one the release wrote, the opening ones are set aside.
    old_req = [int(i) for (i,) in db.execute(text("select id from material_requirement"))]
    old_check = [int(i) for (i,) in db.execute(text("select id from stock_check"))]
    old_request = [str(n) for (n,) in db.execute(text("select no from request"))]
    flow_mrp.check(out, not [i for (i,) in db.execute(text("select id from material_requirement where source_kind = 'mrp'"))],
                   "running MRP wrote a material requirement")  # fmt: skip
    stock_before = int(db.execute(text("select count(*) from stock_movement")).scalar_one())

    # ---- when the planner releases it -------------------------------------------------------------------------
    released = flow_mrp.release(company, str(run["no"]))

    # one requirement per item and production order (each in its own need-by day), so an item has several rows
    found: dict[str, list[tuple[str, Decimal, str, Any]]] = {}
    for r in db.execute(
        text(
            "select item_code, basis, qty, need_by, mrp_run_id from material_requirement "
            "where id <> all(:old) order by item_code, need_by"
        ),
        {"old": old_req},
    ).mappings():
        found.setdefault(str(r["item_code"]), []).append(
            (str(r["basis"]), Decimal(r["qty"]), r["need_by"].isoformat(), r["mrp_run_id"])
        )
    flow_mrp.check(
        out,
        set(found) == set(expected),
        f"the requirements are for {sorted(found)}, the answer key's short bought items are {sorted(expected)}",
    )
    for item, parts in found.items():
        want_qty, want_need, uom = expected.get(item, (Decimal(0), "", "NOS"))
        flow_mrp.check(
            out,
            all(basis == "net" for basis, *_ in parts)
            and flow_mrp.key_quantity_ok(want_qty, uom, [qty for _, qty, *_ in parts])
            and all(need >= want_need for _, _, need, _ in parts),
            f"{item}: the requirements are {[(basis, str(qty), need) for basis, qty, need, _ in parts]}; the oracle is "
            f"net {want_qty} ({uom}) needed from {want_need}",
        )
        flow_mrp.check(out, all(run_id is not None for *_, run_id in parts), f"{item}: a requirement does not name its MRP run")
    requirements = found

    # the store has a proposal to look at, not a confirmation
    checks = (
        db.execute(
            text(
                "select no, mr_no, status, confirmed_by, confirmed_at from stock_check where id <> all(:old) order by id"
            ),
            {"old": old_check},
        )
        .mappings()
        .all()
    )
    flow_mrp.check(out, len(checks) == 1, f"the release left {len(checks)} store checks, the design has one")
    if checks:
        one = checks[0]
        flow_mrp.check(
            out,
            str(one["status"]) == "proposed" and one["confirmed_by"] is None and one["confirmed_at"] is None,
            f"the store check is {one['status']} confirmed_by {one['confirmed_by']}, not a proposal",
        )
        flow_mrp.check(
            out,
            len(released["checks"]) == 1 and str(released["checks"][0]) == str(one["no"]),
            f"the release reports {released['checks']}, the company's check is {one['no']}",
        )

    # nothing was set aside, nothing was bought
    lines = (
        db.execute(
            text(
                "select l.item_code, l.need_qty, l.reserved_qty, l.issued_qty from material_request_line l "
                "join material_requirement q on q.id = l.requirement_id where q.id <> all(:old) order by l.item_code"
            ),
            {"old": old_req},
        )
        .mappings()
        .all()
    )
    flow_mrp.check(
        out,
        len(lines) == sum(len(parts) for parts in requirements.values()),
        f"the request has {len(lines)} lines, the requirements are {sum(len(p) for p in requirements.values())}",
    )
    for line in lines:
        flow_mrp.check(
            out,
            Decimal(line["reserved_qty"]) == 0 and Decimal(line["issued_qty"]) == 0,
            f"{line['item_code']}: the release reserved {line['reserved_qty']} or issued {line['issued_qty']}",
        )
    for item in expected:
        asked = [Decimal(line["need_qty"]) for line in lines if str(line["item_code"]) == item]
        flow_mrp.check(
            out,
            flow_mrp.key_quantity_ok(expected[item][0], expected[item][2], asked),
            f"{item}: the request lines ask {[str(q) for q in asked]}, the answer key {expected[item][0]}",
        )
    flow_mrp.check(
        out,
        int(db.execute(text("select count(*) from stock_movement")).scalar_one()) == stock_before,
        "the release posted a stock movement",
    )
    # a net line takes no free stock in place of buying
    taken = db.execute(
        text(
            "select coalesce(sum(l.from_stock), 0) from stock_check_line l "
            "join stock_check c on c.id = l.check_id where c.id <> all(:old)"
        ),
        {"old": old_check},
    ).scalar_one()
    flow_mrp.check(out, Decimal(taken) == 0, f"the net check sets {taken} units of free stock aside")
    # and no purchase request: the storekeeper has not confirmed the shortage yet
    flow_mrp.check(
        out,
        int(
            db.execute(
                text("select count(*) from request where status = 'draft' and no <> all(:old)"), {"old": old_request}
            ).scalar_one()
        )
        == 0,
        "the release made a draft purchase request before the storekeeper confirmed anything",
    )

    out.metrics = {
        "short bought items": len(expected),
        "requirements": sum(len(parts) for parts in requirements.values()),
        "request lines": len(lines),
        "checks": len(checks),
        "check status": str(checks[0]["status"]) if checks else None,
        "reserved": str(sum(Decimal(line["reserved_qty"]) for line in lines)),
        "free stock taken": str(taken),
        "stock movements added": int(db.execute(text("select count(*) from stock_movement")).scalar_one())
        - stock_before,
    }
    out.notes.append(
        "The 13 short bought items are the answer key's buy lines with a net above zero: CA-01, FA-01, PK-01, RM-01, "
        "RM-03, RM-05, RM-06, RM-07, RM-08, RM-09, RM-10, RM-11 and RM-12."
    )
