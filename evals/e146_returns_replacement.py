"""E146: a return document takes blocked goods back to the supplier, and the replacement is received normally (block 9 R4).

Order B: SUP-002 (Gujarat) RM-06 500 NOS at 38.00, IGST 18%. The store receives 500 on 9 Dec; Quality accepts 490 and
rejects 10. The 10 blocked units leave only by a return document (RTN), the supplier is mailed, the buyer decides
"replace", and the 10 that arrive on 17 Dec are an ordinary receipt. The oracle is this eval's own fractions: 490 x 38 =
18,620.00 until the replacement, 500 x 38 = 19,000.00 after it, with IGST at 18%.

Mutations this eval must catch: blocked stock still counted on the line after the return was dispatched; the return
closing the order line instead of leaving it open for the replacement.
"""

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E146"
TITLE = "A return document takes blocked goods back and the replacement is received normally"
REQUIREMENT = (
    "Block 9 (4.3, D-21): blocked stock leaves only through a return with its challan and mail; a counted acceptance is "
    "untouched by it; the buyer decides replace or no replacement; a replacement is an ordinary receipt and inspection"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    price, rate = D("38.00"), D(18)
    first, rejected = D(490), D(10)
    out.metrics["after inspection / after replacement (budget)"] = (
        f"{b.paise(first * price)} / {b.paise(500 * price)}"
    )
    if not b.interface(
        out,
        "POST /api/purchase-orders/{no}/receive",
        "POST /api/receipts/{no}/inspect",
        "POST /api/returns",
        "POST /api/returns/{no}/dispatch",
        "POST /api/returns/{no}/outcome",
    ):
        return out
    out.notes.append("mutation it must catch: the returned blocked units are still counted after dispatch")
    out.notes.append("mutation it must catch: a return closes the order line, so the replacement has nowhere to go")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e146")
    db = world.db
    if not b.columns_present(out, db, "supplier_return", "no", "status"):
        return out
    client = TestClient(app)
    quality = b.ensure_org_user(world, "U11", "Swati Patil", "Quality")
    b.ensure_role(world, "Quality", "grn.inspect", "stock.view")

    po = b.plant_order(
        world, supplier_code="SUP-002", lines=[{"item": "RM-06", "qty": 500, "price": "38.00", "rate": 18}]
    )
    got = b.receive(client, world, po, [{"line": 1, "qty": 500}])
    if got.status_code != 200:
        out.find("high", f"the receipt of 500 was refused: {got.status_code} {got.text[:160]}")
        return out
    gr = got.json()["receipt"]
    done = b.inspect(client, world, gr, [{"line": 1, "qty": 490, "rejected": 10, "reason": "rough running"}], headers=quality)
    if done.status_code != 200:
        out.find("high", f"the inspection was refused: {done.status_code} {done.text[:160]}")
        return out
    db.expire_all()
    if D(b.one(world, "select received_qty from po_line where po_no = :p and line_no = 1", p=po)) != first:
        out.find("high", "the accepted 490 were not counted on the line")
    spent = D(b.one(world, "select coalesce(sum(amount), 0) from budget_actual where po_no = :p and source = 'receipt'", p=po))
    if spent != b.paise(first * price):
        out.find("high", f"the budget took {spent}; 490 at the order price is {b.paise(first * price)}")

    hold = b.hold_id(world, item="RM-06", quality="blocked", gr_no=gr)
    if hold is None:
        out.find("high", "the 10 rejected units have no blocked hold to return")
        return out
    made = client.post(
        "/api/returns",
        json={
            "reason": "rough running, not fit for use",
            "lines": [{"hold_id": hold, "qty": str(rejected), "gr_no": gr, "po_line_no": 1}],
        },
        headers=b.person(world, "Store"),
    )
    if made.status_code not in (200, 201):
        out.find("high", f"the return document was refused: {made.status_code} {made.text[:200]}")
        return out
    rtn = made.json().get("return_no")
    sent = client.post(
        f"/api/returns/{rtn}/dispatch",
        json={"challan": "RDC-11", "vehicle": "MH 14 XX 0000"},
        headers=b.person(world, "Store"),
    )
    if sent.status_code != 200:
        out.find("high", f"the return {rtn} could not be dispatched: {sent.status_code} {sent.text[:200]}")
        return out
    db.expire_all()
    left = D(b.one(world, "select left_qty from stock_hold where id = :i", i=hold))
    if left != 0:
        out.find("high", f"the hold still has {left} left after the return went out")
    if D(b.one(world, "select received_qty from po_line where po_no = :p and line_no = 1", p=po)) != first:
        out.find("high", "dispatching the return changed the accepted quantity of the line")
    mail = b.all_rows(
        world,
        "select to_addr, body_text from email_message where direction = 'out' and body_text ilike :t",
        t=f"%{rtn}%",
    )
    if not mail:
        out.find("high", f"the supplier was not mailed about {rtn}")
    else:
        to, body = mail[-1][0], mail[-1][1] or ""
        contact = [c["email"] for c in b.master("supplier_contact") if c["supplier_code"] == "SUP-002"]
        if contact and to not in contact:
            out.find("medium", f"the return mail went to {to}, not the supplier's contact {contact[0]}")
        if "returned" not in body.lower():
            out.find("medium", f"the return mail does not say what was returned: {body[:160]}")
    claims = b.all_rows(world, "select no from recovery_claim where po_no = :p", p=po)
    if claims:
        out.find("high", f"a blocked return raised a claim {claims}: those goods were never counted, so no claim is due")

    outcome = client.post(
        f"/api/returns/{rtn}/outcome", json={"lines": {"1": "replace"}}, headers=b.person(world, "Buyer")
    )
    if outcome.status_code != 200:
        out.find("high", f"the buyer could not say the goods will be replaced: {outcome.status_code} {outcome.text[:200]}")
    line_status = b.one(world, "select status from po_line where po_no = :p and line_no = 1", p=po)
    if line_status not in ("part_received", "open"):
        out.find("high", f"line 1 is {line_status} after a replace outcome: it must stay open for the replacement")

    # the replacement is an ordinary receipt and inspection
    again = b.receive(client, world, po, [{"line": 1, "qty": 10}])
    if again.status_code != 200:
        out.find("high", f"the replacement could not be received: {again.status_code} {again.text[:200]}")
        return out
    gr2 = again.json()["receipt"]
    second = b.inspect(client, world, gr2, [{"line": 1, "qty": 10}], headers=quality)
    if second.status_code != 200:
        out.find("high", f"the replacement could not be inspected: {second.status_code} {second.text[:160]}")
        return out
    db.expire_all()
    if D(b.one(world, "select received_qty from po_line where po_no = :p and line_no = 1", p=po)) != D(500):
        out.find("high", "after the replacement the line has not counted 500")
    if b.one(world, "select status from po where no = :p", p=po) != "received":
        out.find("high", "the order is not received once the replacement is in")
    spent = D(b.one(world, "select coalesce(sum(amount), 0) from budget_actual where po_no = :p and source = 'receipt'", p=po))
    if spent != b.paise(500 * price):
        out.find("high", f"the budget totals {spent}; 500 at the order price is {b.paise(500 * price)}")
    return out
