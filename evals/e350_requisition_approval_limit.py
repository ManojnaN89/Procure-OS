"""E350: who approves a purchase request (owner's decision, 9 December 2026), checked through the API on Apex.

The decision: a request made by the system (the ERP's MRP, a store check's shortfall, a reorder point, an ERP requisition)
needs no approval at any value. A request typed in by a person needs approval only above Rs 50,000; at exactly
Rs 50,000.00 it approves itself and at Rs 50,000.01 it waits for the Manager.

Oracle: written here from the decision and from the company's own `master/approval_rule.csv` (the request rows in force
on the business day, the department-specific rows ahead of the general ones), never from the platform's code. A person's
request is typed in through the form for a service item priced exactly at the boundary (a planted item, GST 0, so the
value is the same with or without tax and no store check is asked). The system's requests are made by the four channels
through their public endpoints (stock-level run, ERP requisition file, production order lines through the store check,
MRP release), each above the top approval band, and each must be approved with nobody asked.
"""

from datetime import date
from decimal import Decimal
from typing import Any

import g9
import lib
from g9 import Apex, paise
from lib import Outcome
from sqlalchemy import text

ID = "E350"
TITLE = "A person's request needs approval only above Rs 50,000; what the system makes needs none at any value"
REQUIREMENT = (
    "Owner, 9 Dec 2026: system-made requests (MRP, store-check shortfall, reorder, ERP requisition) need no approval at "
    "any value; a person's request is approved automatically up to and including Rs 50,000.00 and waits for the Manager "
    "from Rs 50,000.01"
)
PREFIX = "e350"
LIMIT = Decimal("50000.00")  # the owner's figure; the company's rows must say the same
BOUNDARY = ("49999.99", "50000.00", "50000.01", "100000.00", "100000.01")
TOP_BAND = Decimal(
    "100000.00"
)  # a system request is made above this, so no band could be the reason it passes


def in_force(row: dict[str, str], day: date) -> bool:
    start, end = row["effective_from"], row["effective_to"]
    return date.fromisoformat(start) <= day and (
        not end or day <= date.fromisoformat(end)
    )


def oracle(
    rules: list[dict[str, str]], department: str, value: Decimal, day: date
) -> str:
    """The chain the company's rows name for a person's request: 'auto' or the approver's role."""
    live = [r for r in rules if r["document"] == "request" and in_force(r, day)]
    for scope in (department, "ANY"):  # the department's own rows first
        hit = [
            r
            for r in live
            if r["department_code"] == scope
            and Decimal(r["min_value"]) <= value <= Decimal(r["max_value"])
        ]
        if hit:
            return max(hit, key=lambda r: int(r["version"]))["approver_chain"]
    return "?"


def plant_service(co: Apex, code: str, price: str) -> None:
    """A service item with a price to the paisa, no tax and no stock: the value of one unit is exactly `price`. Planted
    as the owner, the only way to a boundary value the dataset's own prices do not hit."""
    with lib.owner_session(co.slug) as s:
        s.execute(
            text(
                "insert into item (code, name, category_code, base_uom, purchase_uom, active, stocked, standard_price, "
                "gst_rate_before, gst_rate_after, default_gl, kind) values "
                "(:c, :n, 'SRV', 'OTH', 'OTH', true, false, :p, 0, 0, '5240', 'service')"
            ),
            {"c": code, "n": f"E350 service {price}", "p": price},
        )
        s.commit()


def request_state(co: Apex, who: str, no: str) -> tuple[str, list[dict[str, Any]]]:
    page = co.get(who, f"/api/requisitions/{no}")
    return str(page.get("status")), list(
        (page.get("approval") or {}).get("steps") or []
    )


def run(ctx: Any) -> Outcome:
    return g9.run_in_company(PREFIX, _run)


def _run(co: Apex, out: Outcome, check: g9.Check, box: Any) -> None:
    ops, buyer = co.who("Operations"), co.who("Buyer")
    rules = co.rows("master", "approval_rule")
    department = co.people[ops]["department_code"]
    place = co.rows("master", "location")[0]["code"]
    nobody: list[str] = []

    # the company's own rows say what the owner decided (else this eval would test the wrong company)
    check(
        oracle(rules, department, LIMIT, g9.TODAY) == "auto"
        and oracle(rules, department, LIMIT + g9.CENT, g9.TODAY) == "manager",
        "the company's approval rows do not say auto at 50,000.00 and manager at 50,000.01 for a request on the pinned day",
    )

    # ---- the system's requests first: the MRP needs the plant's stock as it starts --------------------------------
    before = {r[0] for r in co.q("select no from request")}
    co.call(
        ops,
        "POST",
        "/api/demand/import/production_order",
        files={
            "file": (
                "po.csv",
                b"order_no,product_code,qty,need_by,reason,location_code,status\nPRO-E350-M,FG-01,600,2026-12-30,eval,PLT-CKN,\n",
                "text/csv",
            )
        },
    )
    run_no = co.call(ops, "POST", "/api/mrp/run", {}).json().get("no")
    r = co.call(ops, "POST", f"/api/mrp/runs/{run_no}/release", {})
    check(
        r.status_code == 200,
        f"releasing the MRP run {run_no} answered {r.status_code} {r.text[:200]}",
    )
    confirm_store_checks(co, ops)
    mrp = new_requests(co, before)
    channels: dict[str, list[str]] = {"MRP release": mrp}

    before = {r[0] for r in co.q("select no from request")}
    erp = b"pr_no,line_no,item_code,qty,unit,need_by,location_code,basis,status\nPRX-E350,10,RM-08,400,KGS,2026-12-18,PLT-CKN,gross,\n"
    r = co.call(
        ops,
        "POST",
        "/api/demand/import/erp_pr",
        files={"file": ("erp_pr.csv", erp, "text/csv")},
    )
    check(
        r.status_code == 200,
        f"the ERP requisition file answered {r.status_code} {r.text[:200]}",
    )
    confirm_store_checks(co, ops)
    channels["ERP requisition"] = new_requests(co, before)

    before = {r[0] for r in co.q("select no from request")}
    lines = b"order_no,item_code,qty\nPRO-E350-S,RM-01,600\n"
    head = b"order_no,product_code,qty,need_by,reason,location_code,status\nPRO-E350-S,FG-01,10,2026-12-30,eval,PLT-CKN,\n"
    co.call(
        ops,
        "POST",
        "/api/demand/import/production_order",
        files={"file": ("po.csv", head, "text/csv")},
    )
    co.call(
        ops,
        "POST",
        "/api/demand/import/production_order_line",
        files={"file": ("pol.csv", lines, "text/csv")},
    )
    confirm_store_checks(co, ops)
    channels["store check shortfall"] = new_requests(co, before)

    before = {r[0] for r in co.q("select no from request")}
    with (
        lib.owner_session(co.slug) as s
    ):  # a plan that reorders a lot: the shelf of the V-belt is low, its maximum high
        s.execute(
            text("update item_location set max_qty = 1000 where item_code = 'SP-01'")
        )
        s.commit()
    r = co.call(buyer, "POST", "/api/replenishment/run", {"dry_run": False})
    check(
        r.status_code == 200,
        f"the stock-level run answered {r.status_code} {r.text[:200]}",
    )
    co.work()
    channels["reorder point"] = new_requests(co, before)

    for channel, made in channels.items():
        if not check(
            bool(made), f"the {channel} made no purchase request (nothing to judge)"
        ):
            continue
        for no in made:
            status, steps = request_state(co, buyer, no)
            value = paise(co.one("select total_value from request where no = :n", n=no))
            if value <= TOP_BAND:
                continue  # below the top band a person's request would also have been fast: not the proof wanted
            nobody.append(no)
            check(
                # approved with nobody asked; the demo company's Autopilot may already have bought it
                status in ("approved", "sourcing", "ordered") and not steps,
                f"{channel}: {no} of Rs {value} is '{status}' with approval steps {[s.get('name') for s in steps]}; "
                "a system request needs no approval at any value",
            )
    out.metrics["system requests above Rs 1,00,000"] = {
        c: [n for n in m if n in nobody] for c, m in channels.items()
    }
    check(
        all(any(n in nobody for n in made) for made in channels.values()),
        f"a channel made no request above the top band: { {c: [n for n in m if n in nobody] for c, m in channels.items()} }",
    )

    # ---- a person's request, on and around the limit ---------------------------------------------------------------
    for price in BOUNDARY:
        plant_service(co, f"E350-{price}", price)
    for price in BOUNDARY:
        value = Decimal(price)
        r = co.call(ops, "POST", "/api/requisitions", {
            "lines": [{"item_code": f"E350-{price}", "qty": "1"}], "need_by": "2026-12-15", "location": place,
            "reason": f"E350 {price}"})  # fmt: skip
        no = (r.json() or {}).get("id") or ""
        if not check(
            bool(no),
            f"the request for {price} was not made: {r.status_code} {r.text[:200]}",
        ):
            continue
        sub = co.call(ops, "POST", f"/api/requisitions/{no}/submit", {})
        check(
            sub.status_code == 200,
            f"submitting {no} ({price}) answered {sub.status_code} {sub.text[:200]}",
        )
        status, steps = request_state(co, ops, no)
        want = oracle(rules, department, value, g9.TODAY)
        stored = paise(co.one("select total_value from request where no = :n", n=no))
        check(
            stored == value,
            f"{no}: the request is worth {stored}, the line is priced {price}",
        )
        if want == "auto":
            check(
                status == "approved" and not steps,
                f"a person's request of Rs {price} should approve itself (limit Rs 50,000.00); {no} is '{status}' "
                f"waiting for {[s.get('name') for s in steps]}",
            )
        else:
            names = [(s.get("designation"), s.get("status")) for s in steps]
            check(
                status != "approved" and names == [("Manager", "pending")],
                f"a person's request of Rs {price} must wait for the Manager only; {no} is '{status}' with steps {names}",
            )
        out.metrics[f"person's request of Rs {price}"] = (
            f"{status}; steps {[s.get('designation') for s in steps]}"
        )
    out.metrics["checks"] = check.done
    out.notes.append(
        "Person's requests are typed in for planted service items (GST 0, not stocked) priced at the boundary; planting is "
        "done as the owner and is the only direct write. The reorder channel is given a plan that orders more than "
        "Rs 1,00,000 (V-belt maximum raised as the owner)."
    )


def new_requests(co: Apex, before: set[str]) -> list[str]:
    """Purchase requests the platform made since `before`, in the order made, by whichever channel."""
    co.work()
    return sorted(r[0] for r in co.q("select no from request") if r[0] not in before)


def confirm_store_checks(co: Apex, store: str) -> None:
    """The storekeeper confirms the store checks waiting (an automatic confirmation leaves none), then the worker runs."""
    co.work()
    for chk in co.get(store, "/api/store-checks") or []:
        if chk.get("status") == "proposed" and chk.get("order_no", "").startswith(
            ("PRO-E350", "PRX-E350")
        ):
            co.call(store, "POST", f"/api/store-checks/{chk['no']}/confirm", {})
    co.work()
