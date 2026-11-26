"""E177: a flag makes a small short-close a person's, and the goods still owed block the order's closure (block 13 SC4, AT-14).

Closing the last 20 NOS of a line at 650.00 costs 15,340.00 with GST - under the 25,000.00 floor - but the order carries a
paid advance on it, so the risk is high whatever the value: the purchase manager decides. After the balance is closed the
order still may not close, because the advance is not yet used or recovered: "advance <PAY>: <Rs> not yet used or
recovered".

Mutations this eval must catch: a short-close at any value running without a person once a flag is there; closure while an
advance is open.
"""

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E177"
TITLE = "A flagged short-close always needs a person, and an open advance keeps the order from closing"
REQUIREMENT = (
    "Block 13 (R1.2, R1.3, R2.3, SC4, AT-14, OP-2): unmet need, an open advance or goods in transit make a short-close "
    "high risk whatever its value; after execution the closure reports `advance_open` until the advance is used or recovered"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    value = b.line_amounts(20, "650.00", 18, True)
    total = value["taxable"] + value["cgst"] + value["sgst"]
    out.metrics["the balance's value"] = str(total)
    if total != D("15340.00"):
        out.find("high", "this eval's own value is wrong")
        return out
    if not b.interface(
        out,
        "POST /api/purchase-orders/{no}/close-balance",
        "POST /api/purchase-orders/{no}/advance",
        "GET /api/purchase-orders/{no}",
    ):
        return out
    out.notes.append("mutation it must catch: a flagged balance closed at once just because it is small")
    out.notes.append("mutation it must catch: an order closed while an advance is still open")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e177")
    db = world.db
    if not b.table_exists(db, "po_short_close"):
        out.find("high", "the po_short_close table is missing (migration 0200)")
        return out
    client = TestClient(app)
    terms = [r for r in b.master("payment_terms") if D(r["advance_pct"]) > 0]
    if not terms:
        out.find("high", "the short-close setup has no payment terms with an advance")
        return out
    po = b.plant_order(world, supplier_code="SUP-001", terms=terms[0]["code"], lines=[
        {"item": "RM-01", "qty": 50, "price": "650.00", "rate": 18},
    ])
    got = b.receive(client, world, po, [{"line": 1, "qty": 30}])
    if got.status_code != 200:
        out.find("high", f"the receipt was refused: {got.status_code} {got.text[:160]}")
        return out
    asked = client.post(f"/api/purchase-orders/{po}/advance", json={"pct": terms[0]["advance_pct"], "reason": "up front"},
                        headers=b.person(world, "Buyer"))
    if asked.status_code not in (200, 201):
        out.find("high", f"the advance was refused by the setup: {asked.status_code} {asked.text[:200]}")
        return out
    request = asked.json()
    proposal = request.get("proposal")
    if proposal is None:
        out.find("high", "the advance setup made no approval proposal")
        return out
    approved = client.post(f"/api/admin/proposals/{proposal}/approve", json={}, headers=b.org_login(world, "U08"))
    if approved.status_code != 200:
        out.find("high", f"the advance setup could not approve its proposal: {approved.status_code} {approved.text[:200]}")
        return out
    db.expire_all()
    advance = b.all_rows(
        world,
        "select status, gross, taxable from advance_request where id = :i",
        i=request["id"],
    )
    out.metrics["the advance"] = str(advance)
    if not advance or advance[0][0] not in ("approved", "in_run", "paid") or D(advance[0][1]) <= 0:
        out.find("high", f"the short-close setup left no open advance: {advance}")
        return out
    out.metrics["the advance is open before the short-close"] = str(advance[0])
    closed = client.post(f"/api/purchase-orders/{po}/close-balance",
                         json={"reason": "the rest will not come", "lines": [1]}, headers=b.person(world, "Buyer"))
    if closed.status_code not in (200, 201):
        out.find("high", f"the short-close was refused outright: {closed.status_code} {closed.text[:200]}")
        return out
    body = closed.json()
    out.metrics["risk / flags"] = f"{body.get('risk')} / {body.get('flags')}"
    flags = str(body.get("flags"))
    if body.get("risk") != "high":
        out.find("high", f"a balance below the limit but with a flag is {body.get('risk')}, not high")
    if terms and "advance" not in flags.lower():
        out.find("high", f"the advance on the order is not one of the flags: {flags}")
    order = client.get(f"/api/purchase-orders/{po}", headers=b.person(world, "Buyer"))
    if order.status_code == 200:
        closure = order.json().get("closure") or {}
        codes = [x.get("code") for x in closure.get("blockers", [])]
        out.metrics["closure blockers"] = codes
        if "advance_open" not in codes:
            out.find("high", f"the closure does not report the open advance: {codes}")
        if closure.get("settled"):
            out.find("high", "the order reports its money settled while an advance is open")
    return out
