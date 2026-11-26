"""E144: goods above the order are held in quarantine, then accepted by the band's approver or returned (block 9 R1, R2, R2b).

Order A of the block 9 spec: one line to SUP-001 for RM-03 200 NOS at 220.00, GST 5% (CGST 2.5% + SGST 2.5%), sent.
The store receives 210 and rejects 3 at the gate. The room from the dataset's own `receipt_over_pct` is 200 x 1.02 = 204,
so 3 units are excess: they must be held in quarantine, never counted, never set aside. The oracle is this eval's own
arithmetic from the raw item, supplier, tolerance and approval-rule rows.

Mutations this eval must catch: the excess counted on the order line at once (nothing held for the buyer); the buyer
approving the acceptance himself (makers of the order never decide it).
"""

from decimal import Decimal

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E144"
TITLE = "Goods above the order are held, then accepted by the band's approver or returned"
REQUIREMENT = (
    "Block 9 (3.8, 4.2, C3, DF-31): over-delivery within a receipt is not refused but held in quarantine, a task goes to "
    "the buyer, only the person the `po` band names (never a maker) may accept it by revision, and the return path "
    "leaves the line untouched"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(
        out,
        "POST /api/purchase-orders/{no}/receive",
        "GET /api/receipts/{no}",
        "GET /api/receipt-excess",
        "POST /api/receipt-excess/{id}/accept",
        "POST /api/receipt-excess/{id}/return",
        "POST /api/returns/{no}/dispatch",
    ):
        return out
    out.notes.append("mutation it must catch: the excess counted on the order line at once, nothing held")
    out.notes.append("mutation it must catch: the buyer (a maker of the order) approving the acceptance")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e144")
    db = world.db
    if not b.columns_present(out, db, "goods_receipt", "status", "source", "inspected_by"):
        return out
    client = TestClient(app)
    buyer = b.org_login(world, "U03", "Buyer")  # the order's own buyer (U03) is who decides its excess

    # the oracle: order A's own figures
    rate = D(b.item("RM-03")["gst_rate_before"] or 18)
    pct = b.tolerance("receipt_over_pct", "RAW")
    ordered, price = D(200), D("220.00")
    room = b.units(ordered * (100 + pct) / 100)
    line = b.line_amounts(ordered, price, rate, b.is_intra("SUP-001"))
    want = {
        "room": room,
        "counted": room,
        "excess": D(207) - room,
        "line_total": line["taxable"] + line["cgst"] + line["sgst"] + line["igst"],
        "budget": b.paise(room * price),
    }
    out.metrics["room from the dataset's tolerance"] = str(want["room"])
    if want["excess"] != 3:
        out.find("high", f"the dataset's tolerance gives {want['room']}, not the spec's 204: check the tolerance rows")

    usable_before = b.stock(world).get(("RM-03", "PLT-CKN"), D(0))
    quarantine_before = b.stock(world, "quarantine").get(("RM-03", "PLT-CKN"), D(0))

    po = b.plant_order(
        world, supplier_code="SUP-001", lines=[{"item": "RM-03", "qty": 200, "price": "220.00", "rate": rate}]
    )
    resp = b.receive(client, world, po, [{"line": 1, "qty": 210, "rejected": 3, "reason": "chipped vane"}])
    if resp.status_code != 200:
        out.find("high", f"a delivery with 3 gate rejections and 3 above the order was refused: {resp.status_code} {resp.text[:200]}")
        return out
    body = resp.json()
    db.expire_all()
    got_counted = D(b.one(world, "select received_qty from po_line where po_no = :p and line_no = 1", p=po))
    out.metrics["counted on the line"] = str(got_counted)
    if got_counted != want["counted"]:
        out.find("high", f"the line counted {got_counted}; the room is {want['counted']}")
    if D(body.get("excess", {}).get("1", 0)) != want["excess"]:
        out.find("high", f"the receipt response names excess {body.get('excess')}; the oracle says line 1: {want['excess']}")
    if not body.get("return_no"):
        out.find("high", "a gate rejection made no return document (R1 expects one RTN, dispatched that day)")

    usable = b.stock(world).get(("RM-03", "PLT-CKN"), D(0)) - usable_before
    quarantine = b.stock(world, "quarantine").get(("RM-03", "PLT-CKN"), D(0)) - quarantine_before
    out.metrics["usable / quarantine after the receipt"] = f"{usable} / {quarantine}"
    if usable != want["counted"]:
        out.find("high", f"usable stock rose by {usable}; only the {want['counted']} counted may enter stock")
    if quarantine != want["excess"]:
        out.find("high", f"quarantine rose by {quarantine}; the {want['excess']} above the order must wait there")
    spent = D(
        b.one(
            world,
            "select coalesce(sum(amount), 0) from budget_actual where po_no = :p and source = 'receipt'",
            p=po,
        )
    )
    if spent != want["budget"]:
        out.find("high", f"the budget took {spent} at the order price; the counted goods are worth {want['budget']}")

    status = b.one(world, "select status from po where no = :p", p=po)
    line_status = b.one(world, "select status from po_line where po_no = :p and line_no = 1", p=po)
    if (line_status, status) != ("received", "received"):
        out.find("high", f"after the receipt the line is {line_status} and the order {status}; both are received")
    excess = b.all_rows(
        world, "select id, qty, status from receipt_excess where po_no = :p order by id", p=po
    )
    if len(excess) != 1 or D(excess[0][1]) != want["excess"] or excess[0][2] != "waiting":
        out.find("high", f"the excess rows are {excess}; one waiting row of {want['excess']} is due")
    tasks = b.all_rows(world, "select kind, assignee from task where kind in ('receipt_excess', 'return_outcome')")
    if not [t for t in tasks if t[0] == "receipt_excess"]:
        out.find("high", "nobody was asked to decide the excess (no `receipt_excess` task)")

    # ---- R2: accept by revision, decided by the band's approver for the new total ----
    if not excess:
        return out
    open_list = client.get("/api/receipt-excess?open=true", headers=buyer)
    ids = [x["id"] for x in open_list.json()] if open_list.status_code == 200 else []
    if excess[0][0] not in ids:
        out.find("high", f"the open excess list is {open_list.status_code} {open_list.text[:120]}; the waiting one is missing")
    asked = client.post(
        f"/api/receipt-excess/{excess[0][0]}/accept",
        json={"version": 1, "reason": "the extra castings are usable"},
        headers=buyer,
    )
    if asked.status_code not in (200, 201, 202):
        out.find("high", f"the buyer could not ask to accept the excess: {asked.status_code} {asked.text[:200]}")
        return out
    body = asked.json()
    proposal_id = body.get("proposal_id")
    new_total = D(body.get("new_total", 0))
    new_line = b.line_amounts(207, price, rate, b.is_intra("SUP-001"))
    want_total = new_line["taxable"] + new_line["cgst"] + new_line["sgst"] + new_line["igst"]
    out.metrics["new line / order total"] = f"{new_line['taxable']} / {want_total}"
    if new_total != want_total:
        out.find("high", f"the proposal shows a new total of {new_total}; 207 NOS make {want_total}")
    # PO-02 (100,000.01 to 500,000) names the purchase manager U08; PO-01 is automatic, so the total moves up
    if body.get("approver") != "U08":
        out.find("high", f"the acceptance waits for {body.get('approver')}; the po band's person for {want_total} is U08")

    for role, code in (("Buyer", "U03"), ("Store", "U02")):
        refused = client.post(
            f"/api/admin/proposals/{proposal_id}/approve",
            json={},
            headers=b.org_login(world, code, role),
        )
        if refused.status_code != 403:
            out.find("high", f"{code} ({role}) approved the excess: {refused.status_code} (makers of the order never do)")
    approved = client.post(
        f"/api/admin/proposals/{proposal_id}/approve", json={}, headers=b.org_login(world, "U08")
    )
    if approved.status_code != 200:
        out.find("high", f"the purchase manager could not approve the acceptance: {approved.status_code} {approved.text[:200]}")
        return out
    db.expire_all()
    qty = D(b.one(world, "select qty from po_line where po_no = :p and line_no = 1", p=po))
    total = D(b.one(world, "select total from po where no = :p", p=po))
    received = D(b.one(world, "select received_qty from po_line where po_no = :p and line_no = 1", p=po))
    quarantine_now = b.stock(world, "quarantine").get(("RM-03", "PLT-CKN"), D(0)) - quarantine_before
    spent_now = D(
        b.one(
            world,
            "select coalesce(sum(amount), 0) from budget_actual where po_no = :p and source = 'receipt'",
            p=po,
        )
    )
    if (qty, total, received) != (D(207), want_total, D(207)):
        out.find("high", f"after the acceptance the line is {qty} for {total}, received {received}; 207 / {want_total} / 207 was due")
    if quarantine_now != 0:
        out.find("high", f"{quarantine_now} is still in quarantine: the accepted excess moves to usable stock")
    if spent_now != b.paise(207 * price):
        out.find("high", f"the budget holds {spent_now}; the accepted 207 NOS are {b.paise(207 * price)}")
    version = b.one(world, "select version from po where no = :p", p=po)
    if int(version) < 2:
        out.find("high", "the acceptance made no new order version (Q19)")
    if b.audit_rows(world, "receipt.excess_accept") < 1:
        out.find("high", "accepting the excess wrote no audit row")

    # ---- R2b: return instead leaves the line untouched ----
    po_b = b.plant_order(
        world, supplier_code="SUP-001", lines=[{"item": "RM-03", "qty": 200, "price": "220.00", "rate": rate}]
    )
    got = b.receive(client, world, po_b, [{"line": 1, "qty": 210, "rejected": 3, "reason": "chipped vane"}])
    open_b = client.get("/api/receipt-excess?open=true", headers=buyer).json()
    mine = [x for x in open_b if x.get("po_no") == po_b]
    if got.status_code != 200 or not mine:
        out.find("high", f"the second receipt's excess is not waiting: {got.status_code}, {mine}")
        return out
    sent_back = client.post(
        f"/api/receipt-excess/{mine[0]['id']}/return",
        json={"reason": "not ordered"},
        headers=buyer,
    )
    if sent_back.status_code not in (200, 201):
        out.find("high", f"the buyer could not return the excess: {sent_back.status_code} {sent_back.text[:200]}")
        return out
    rtn = sent_back.json().get("return_no")
    dispatched = client.post(
        f"/api/returns/{rtn}/dispatch",
        json={"challan": "RDC-11", "vehicle": "MH 14 XX 0000"},
        headers=b.person(world, "Store"),
    )
    if dispatched.status_code != 200:
        out.find("high", f"the return {rtn} could not be dispatched: {dispatched.status_code} {dispatched.text[:200]}")
    db.expire_all()
    if D(b.one(world, "select received_qty from po_line where po_no = :p and line_no = 1", p=po_b)) != want["counted"]:
        out.find("high", "returning the excess changed what was counted on the line")
    state = b.one(world, "select status from receipt_excess where id = :i", i=mine[0]["id"])
    if state != "returned":
        out.find("high", f"the returned excess is {state}, not returned")
    claims = b.all_rows(world, "select no from recovery_claim where po_no = :p", p=po_b)
    if claims:
        out.find("high", f"a return of excess raised a recovery claim {claims}: excess was never counted, so no claim is due")
    return out
