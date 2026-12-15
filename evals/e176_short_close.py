"""E176: a short-close below the limit is the buyer's, above it a person's, and the balance is re-read (block 13 SC1, SC2, SC2b).

Order P: RM-02 100 at 480.00 (18%), RM-03 200 at 220.00 (5%), RM-05 150 at 180.00 (5%); 40, 120 and 150 arrive. Closing
line 2's 80 costs 18,480.00 with GST and is below the 25,000.00 floor, so the buyer's own request does it; line 1's 60 costs
33,984.00 and goes to the purchase manager (SC-02), and nothing changes until that person decides. Goods arriving while it
waits make the decision stale.

Mutations this eval must catch: the value compared without GST; an approval executed on the balance it was asked for.
"""

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E176"
TITLE = "A short-close is the buyer's below the limit, a named person's above it, and stale if goods arrive"
REQUIREMENT = (
    "Block 13 (R1, 6.6, D-13, DF-26, AT-14, OP-1 to OP-4): value = balance x price plus GST at the line's rate; the "
    "`short_close` band decides; low risk runs at once, high risk waits for the named person who is no maker; a changed "
    "balance fails the approval and is asked again"
)


def approver_of(value):  # type: ignore[no-untyped-def]
    """Who decides a short-close of this value: the person of the role the `short_close` band names (raw rule table)."""
    rule = next(
        r for r in lib.rows("master", "approval_rule")
        if r["document"] == "short_close" and D(r["min_value"]) <= value <= D(r["max_value"])
    )  # fmt: skip
    role = rule["approver_chain"].split(">")[0].lstrip("+")
    source, held = next((s, v) for r, s, v in lib.demo_company().approver_roles if r == role)
    return next(u["code"] for u in lib.rows("master", "user") if u[source] == held)


def run(ctx) -> Outcome:
    out = Outcome(True)
    sc1 = b.line_amounts(80, "220.00", 5, True)
    sc2 = b.line_amounts(60, "480.00", 18, True)
    v1 = sc1["taxable"] + sc1["cgst"] + sc1["sgst"]
    v2 = sc2["taxable"] + sc2["cgst"] + sc2["sgst"]
    out.metrics["SC1 / SC2 value"] = f"{v1} / {v2}"
    if (v1, v2) != (D("18480.00"), D("33984.00")):
        out.find("high", "this eval's own short-close values are wrong")
        return out
    if not b.interface(
        out,
        "GET /api/purchase-orders/{no}/close-balance/preview",
        "POST /api/purchase-orders/{no}/close-balance",
        "GET /api/purchase-orders/{no}",
    ):
        return out
    out.notes.append("mutation it must catch: the short-close value compared without GST")
    out.notes.append("mutation it must catch: the approval executed on the old balance")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e176")
    db = world.db
    if not b.columns_present(out, db, "po_line", "short_closed_qty"):
        return out
    client = TestClient(app)
    po = b.plant_order(world, supplier_code="SUP-001", lines=[
        {"item": "RM-02", "qty": 100, "price": "480.00", "rate": 18},
        {"item": "RM-03", "qty": 200, "price": "220.00", "rate": 5},
        {"item": "RM-05", "qty": 150, "price": "180.00", "rate": 5},
    ])
    got = b.receive(client, world, po, [{"line": 1, "qty": 40}, {"line": 2, "qty": 120}, {"line": 3, "qty": 150}])
    if got.status_code != 200:
        out.find("high", f"the receipt was refused: {got.status_code} {got.text[:200]}")
        return out
    preview = client.get(f"/api/purchase-orders/{po}/close-balance/preview", headers=b.person(world, "Buyer"))
    if preview.status_code != 200:
        out.find("high", f"the preview answered {preview.status_code} {preview.text[:160]}")
    else:
        body = preview.json()
        lines_ = {int(x["line"]): x for x in body.get("lines", [])}
        if 1 in lines_ and D(lines_[1]["value"]) != v2:
            out.find("high", f"the preview values line 1 at {lines_[1]['value']}; {v2} with GST is due")

    cheap = client.post(f"/api/purchase-orders/{po}/close-balance",
                        json={"reason": "the rest is not needed", "lines": [2]}, headers=b.person(world, "Buyer"))
    if cheap.status_code not in (200, 201):
        out.find("high", f"the buyer's own short-close of {v1} was refused: {cheap.status_code} {cheap.text[:200]}")
    else:
        db.expire_all()
        status = b.one(world, "select status from po_line where po_no = :p and line_no = 2", p=po)
        qty = D(b.one(world, "select short_closed_qty from po_line where po_no = :p and line_no = 2", p=po))
        if status != "short_closed" or qty != 80:
            out.find("high", f"line 2 is {status} with {qty} short-closed; short_closed 80 is due")
        if b.all_rows(world, "select 1 from proposal where action = 'po.short_close'"):
            out.find("high", "a short-close below the limit was sent for approval")

    dear = client.post(f"/api/purchase-orders/{po}/close-balance",
                       json={"reason": "the balance will not come", "lines": [1]}, headers=b.person(world, "Buyer"))
    if dear.status_code not in (200, 201):
        out.find("high", f"the buyer could not ask to close {v2}: {dear.status_code} {dear.text[:200]}")
        return out
    body = dear.json()
    out.metrics["the high-risk answer"] = {k: body.get(k) for k in ("status", "risk", "value", "approver")}
    if body.get("status") != "waiting_approval" or body.get("risk") != "high":
        out.find("high", f"a short-close of {v2} is {body.get('status')} / {body.get('risk')}; it waits for a person")
    if D(body.get("value", 0)) != v2:
        out.find("high", f"the value asked is {body.get('value')}; {v2} is due")
    db.expire_all()
    if b.one(world, "select status from po_line where po_no = :p and line_no = 1", p=po) != "part_received":
        out.find("high", "line 1 changed while its short-close waits")
    if b.all_rows(world, "select 1 from email_message where direction = 'out' and body_text ilike '%balance closed%'"):
        out.find("high", "the supplier was told the balance closed before anyone decided")
    proposal = b.one(world, "select proposal_id from po_short_close where po_no = :p order by id desc limit 1", p=po)
    if proposal and body.get("approver"):
        refused = client.post(f"/api/admin/proposals/{proposal}/approve", json={}, headers=b.person(world, "Buyer"))
        if refused.status_code != 403:
            out.find("high", f"the buyer approved his own short-close: {refused.status_code}")
    # goods arriving now make the decision stale
    b.receive(client, world, po, [{"line": 1, "qty": 10}])
    if proposal:
        stale = client.post(f"/api/admin/proposals/{proposal}/approve", json={}, headers=b.org_login(world, approver_of(v2)))
        if stale.status_code not in (409, 200):
            out.find("high", f"the stale decision answered {stale.status_code}")
        db.expire_all()
        if stale.status_code == 409 and "changed" not in stale.text.lower():
            out.find("medium", f"the refusal does not say the balance changed: {stale.text[:160]}")
    return out
