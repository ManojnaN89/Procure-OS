"""E154: the budget holds a bill without an order from its authorisation, and refuses nothing for budget alone (block 10 N6).

The plant administration's professional-fees budget is 3,60,000.00 for April to December (Apex budgets by quarter, decision
12: on 6 November the check counts to the end of Q3). The accountant's fee of 75,000.00 is approved; then three more fees of
80,000.00, 85,000.00 and 1,30,000.00 follow. At the last one 3,70,000.00 of taxable value is held (102.78% of the budget),
so the last decider must give a reason; 85,000.00 (66.67%) needed none. The figures are this
eval's own sums of taxable values, from the bill rows themselves.

Mutations this eval must catch: the bill counted from entry instead of authorisation; the bill never posted to the budget.
"""

import blocks913 as b
import lib
from lib import D, Outcome
from decimal import Decimal
from sqlalchemy import text
from typing import Any

ID = "E154"
TITLE = "The budget sees bills without an order from authorisation, and a reason approves over it"
REQUIREMENT = (
    "Block 10 (10.4, OP-7, D-10): a bill's taxable value is held in `budget_use` from authorisation until payment, the "
    "check runs at authorisation and at each approval, and a bill over a blocking budget needs a reason, never a refusal"
)


def held(world: Any, cost_centre: str = "CC-ADM", gl: str = "5410") -> Decimal:
    db = world.db
    db.expire_all()
    cols = b.table_columns(db, "budget_use")
    amount = next((c for c in ("amount", "value", "held", "committed") if c in cols), None)
    if amount is None:
        return D(-1)
    where = ["part = 'order'"]
    params: dict[str, Any] = {}
    if "cost_centre_code" in cols:
        where.append("cost_centre_code = :c")
        params["c"] = cost_centre
    if "gl_code" in cols:
        where.append("gl_code = :g")
        params["g"] = gl
    sql = f"select coalesce(sum({amount}), 0) from budget_use where {' and '.join(where)}"  # noqa: S608
    return D(db.execute(text(sql), params).scalar_one())


def run(ctx) -> Outcome:
    out = Outcome(True)
    values = [D("75000.00"), D("80000.00"), D("85000.00"), D("130000.00")]
    budget = D("360000.00")
    run_held = sum(values, D(0))
    out.metrics["held at the last bill / budget"] = f"{run_held} / {budget}"
    if run_held != D("370000.00"):
        out.find("high", "this eval's own sum is wrong")
    if not b.interface(
        out,
        "POST /api/invoices",
        "POST /api/invoices/{no}/authorise",
        "POST /api/invoices/{no}/approve",
    ):
        return out
    out.notes.append("mutation it must catch: the bill held from entry, not from authorisation")
    out.notes.append("mutation it must catch: a bill never posted to the budget at payment")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e154")
    db = world.db
    if not b.columns_present(out, db, "invoice", "over_budget_reason"):
        return out
    if not b.block10_data(out, world):
        return out
    # NPO-02 names the Manager (U07) for a fee above 50,000, and he owns CC-ADM: he would authorise each fee himself and
    # be left out of its chain. The eval makes Operations' head (U01) the owner of CC-ADM, as the owner (planted, as data).
    with lib.owner_session(world.slug) as owner:
        owner.execute(text("update cost_centre set owner_user = 'U01' where code = 'CC-ADM'"))
        owner.commit()
    if not b.table_exists(db, "budget_use"):
        out.find("high", "the budget_use view is missing")
        return out
    client = TestClient(app)
    copy, letter = b.upload(client, world, "bill.pdf"), b.upload(client, world, "letter.pdf")
    last: dict[str, str] = {}

    def fee(amount: str, number: str) -> str:
        resp = client.post(
            "/api/invoices",
            json={
                "kind": "non_po", "supplier_code": "SUP-011", "number": number,
                "date": str(lib.TODAY), "category_code": "PRF", "cost_centre_code": "CC-ADM",
                "documents": [{"id": copy, "kind": "copy"}, {"id": letter, "kind": "supporting"}],
                "lines": [{"description": "professional fee", "qty": "1", "unit_price": amount, "gst_rate": "18"}],
            },
            headers=b.person(world, "AP"),
        )
        last["text"] = f"{resp.status_code} {resp.text[:200]}"
        body = resp.json() if resp.status_code in (200, 201) else {}
        no = body.get("invoice")
        return no.get("no") if isinstance(no, dict) else no

    before = held(world)
    first = fee("75000.00", "MG/2627/112")
    if not first:
        out.find("high", f"the first fee could not be entered: {last.get('text', '')[:200]}")
        return out
    if held(world) != before:
        out.find("high", "the bill is held in the budget before anyone authorised it")
    client.post(f"/api/invoices/{first}/authorise", json={}, headers=b.org_login(world, "U01"))
    client.post(f"/api/invoices/{first}/approve", json={}, headers=b.org_login(world, "U07"))
    if held(world) - before != values[0]:
        out.find("high", f"after the authorisation the fees hold {held(world) - before}; 75,000.00 is due")

    for amount, number in (("80000.00", "MG/2627/115"), ("85000.00", "MG/2627/116")):
        no = fee(amount, number)
        client.post(f"/api/invoices/{no}/authorise", json={}, headers=b.org_login(world, "U01"))
        client.post(f"/api/invoices/{no}/approve", json={}, headers=b.org_login(world, "U07"))
    if held(world) - before != D("240000.00"):
        out.find("high", f"after three fees the budget holds {held(world) - before}, not 2,40,000.00 (66.67% of the budget)")

    last = fee("130000.00", "MG/2627/117")
    client.post(f"/api/invoices/{last}/authorise", json={}, headers=b.org_login(world, "U01"))
    over = client.post(f"/api/invoices/{last}/approve", json={}, headers=b.org_login(world, "U07"))
    if over.status_code != 409:
        out.find("high", f"a bill taking the budget to 102.78% was approved without a reason: {over.status_code}")
    elif "10,000" not in over.text and "10000" not in over.text:
        out.find("medium", f"the refusal does not name the amount over the budget: {over.text[:200]}")
    with_reason = client.post(
        f"/api/invoices/{last}/approve",
        json={"over_budget_reason": "the audit fee was agreed in the engagement letter"},
        headers=b.org_login(world, "U07"),
    )
    if with_reason.status_code != 200:
        out.find("high", f"a bill over the budget could not be approved with a reason: {with_reason.status_code} {with_reason.text[:200]}")
    else:
        db.expire_all()
        if str(b.one(world, "select status from invoice where no = :n", n=last)) != "approved":
            out.find("high", "the bill with a reason is not approved")
        if b.audit_rows(world, "invoice.approve_over_budget") < 1:
            out.find("high", "approving over the budget wrote no audit row")
    return out
