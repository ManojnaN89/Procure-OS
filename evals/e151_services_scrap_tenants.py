"""E151: a service entry may be reversed, blocked stock may only be scrapped, and every block 9 list stays in its company
(block 9 R9, R10, R11).

A service entry is a receipt, not an approval (block 4 OP-19): the requester's confirmation stands for received quantity
until they reverse it; another person cannot. Scrap takes blocked stock only (a count needs no approval, OP-12). And each
company's receipts, returns and claims are invisible to the other.

Mutations this eval must catch: scrap taking usable stock; a Brightwave login reading an Apex receipt or claim.
"""

import uuid
from datetime import date

import blocks913 as b
import lib
from lib import D, Outcome
from sqlalchemy import text

ID = "E151"
TITLE = "Service reversal, scrap of blocked stock, and the company boundary"
REQUIREMENT = (
    "Block 9 (9.6, 9.7.6, OP-12, OP-21): a service entry is reversed by its confirmer or requester and counts nothing "
    "afterwards; only blocked stock is scrapped, with its value in the log; every new list and endpoint is scoped to its "
    "own company and the Quality role holds its own permissions"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(
        out,
        "POST /api/services/entries/{no}/reverse",
        "POST /api/inventory/holds/{id}/scrap",
        "GET /api/receipts/{no}",
        "GET /api/recovery-claims",
    ):
        return out
    out.notes.append("mutation it must catch: scrap posted against usable stock")
    out.notes.append("mutation it must catch: another company's receipt or claim read from this one")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(date(2026, 12, 7))
    world = lib.build_world("e151")
    db = world.db
    if not b.columns_present(out, db, "service_entry", "status", "reversed_on"):
        return out
    client = TestClient(app)

    # ---- R10: scrap of blocked stock, and only of blocked stock ----
    held = client.post(
        "/api/inventory/holds",
        json={"item_code": "RM-06", "location": "PLT-CKN", "qty": "8", "quality": "blocked", "reason": "rusted"},
        headers=b.person(world, "Store"),
    )
    if held.status_code not in (200, 201):
        out.find("high", f"holding 8 blocked was refused: {held.status_code} {held.text[:200]}")
    else:
        hold = b.hold_id(world, item="RM-06", quality="blocked")
        usable = b.stock(world).get(("RM-06", "PLT-CKN"), D(0))
        blocked = b.stock(world, "blocked").get(("RM-06", "PLT-CKN"), D(0))
        scrap = client.post(
            f"/api/inventory/holds/{hold}/scrap", json={"qty": "8", "reason": "rusted, not returnable"},
            headers=b.person(world, "Store"),
        )
        if scrap.status_code != 200:
            out.find("high", f"scrapping blocked stock was refused: {scrap.status_code} {scrap.text[:200]}")
        else:
            db.expire_all()
            if b.stock(world, "blocked").get(("RM-06", "PLT-CKN"), D(0)) != blocked - 8:
                out.find("high", "scrapping did not take the 8 blocked units out")
            if b.stock(world).get(("RM-06", "PLT-CKN"), D(0)) != usable:
                out.find("high", "scrap changed usable stock")
            if D(b.one(world, "select left_qty from stock_hold where id = :i", i=hold)) != 0:
                out.find("high", "the scrapped hold still holds stock")
            if b.audit_rows(world, "stock.scrap") < 1:
                out.find("high", "the scrap wrote no audit row")
        quarantine = client.post(
            "/api/inventory/holds",
            json={"item_code": "RM-06", "location": "PLT-CKN", "qty": "1", "quality": "quarantine",
                  "reason": "waiting for a decision"},
            headers=b.person(world, "Store"),
        )
        if quarantine.status_code in (200, 201):
            q_hold = b.hold_id(world, item="RM-06", quality="quarantine")
            wrong = client.post(
                f"/api/inventory/holds/{q_hold}/scrap", json={"qty": "1", "reason": "try"},
                headers=b.person(world, "Store"),
            )
            if wrong.status_code != 409:
                out.find("high", f"stock that is only quarantined was scrapped: {wrong.status_code}")

    # ---- the Quality role's permissions (the spec's own migration table) ----
    for action in ("grn.inspect", "stock.view", "stock.quality", "request.view"):
        have = db.execute(
            text("select 1 from role_permission where role = 'Quality' and action = :a"), {"a": action}
        ).scalar()
        if not have:
            out.find("high", f"the Quality role does not hold `{action}` (migration 0160's grants)")

    # ---- R9: a service entry counts until its own requester reverses it ----
    request_no = "EV-SRV-" + uuid.uuid4().hex[:6].upper()
    template = b.history("request")[0]
    b.insert(
        db,
        "request",
        template,
        {
            "no": request_no,
            "requester": "U01",
            "type": "service",
            "status": "closed",
            "total_value": D("12000.00"),
            "created_at": template["created_at"],
        },
    )
    b.insert(
        db,
        "request_line",
        b.history("request_line")[0],
        {
            "request_no": request_no,
            "line_no": 1,
            "item_code": "SV-01",
            "qty": D(1),
            "uom": "NOS",
            "est_price": D("12000.00"),
            "category_code": "SRV",
            "status": "ordered",
        },
    )
    db.commit()
    po = b.plant_order(
        world, supplier_code="SUP-001", request_no=request_no,
        lines=[{"item": "SV-01", "qty": 1, "price": "12000.00", "rate": 18}],
    )
    confirmed = client.post(
        "/api/services/confirm",
        json={"po_no": po, "line_no": 1, "basis": "pct", "value": "100"},
        headers=b.org_login(world, "U01", "Requester"),
    )
    if confirmed.status_code != 200:
        out.find("medium", f"the requester could not confirm a service (R9's setup): {confirmed.status_code} {confirmed.text[:200]}")
    else:
        entry = b.one(world, "select no from service_entry where po_no = :p order by created_at desc limit 1", p=po)
        stranger = client.post(f"/api/services/entries/{entry}/reverse", json={"reason": "not done"},
                               headers=b.person(world, "Store"))
        if stranger.status_code != 403:
            out.find("high", f"someone other than the requester reversed a service: {stranger.status_code}")
        done = client.post(f"/api/services/entries/{entry}/reverse", json={"reason": "work not done"},
                           headers=b.org_login(world, "U01", "Requester"))
        if done.status_code not in (200, 202):
            out.find("high", f"the requester could not reverse their own service entry: {done.status_code} {done.text[:200]}")
        else:
            db.expire_all()
            if b.one(world, "select status from service_entry where no = :e", e=entry) != "reversed":
                out.find("high", "the service entry is not reversed")
            if D(b.one(world, "select received_qty from po_line where po_no = :p and line_no = 1", p=po)) != 0:
                out.find("high", "a reversed service entry still counts as received")

    # ---- R11: the company boundary ----
    other = b.second_company(ctx)
    gr = b.one(world, "select no from goods_receipt order by created_at desc limit 1")
    if gr:
        resp = client.get(f"/api/receipts/{gr}", headers=b.person(other, "Store"))
        if resp.status_code != 404:
            out.find("high", f"another company opened receipt {gr}: {resp.status_code}")
    claims = client.get("/api/recovery-claims", headers=b.person(other, "AP"))
    if claims.status_code == 200 and claims.json():
        out.find("high", "another company's claims list is not empty")
    return out
