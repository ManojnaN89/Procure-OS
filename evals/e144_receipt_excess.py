"""E144: goods above the order's room are refused at the dock, never counted, stocked or held (block 9 R1, as changed on 15 Dec).

Order A of the block 9 spec: one line to SUP-001 for RM-03 200 NOS at 220.00, GST 5% (CGST 2.5% + SGST 2.5%), sent.
210 arrive. The room from the dataset's own `receipt_over_pct` is 200 x 1.02 = 204: a receipt of all 210 is refused (422,
the room in words); the store takes in 204 (3 rejected at the gate, so 201 counted) and records the 6 above the room as
refused at the dock with their reason. The oracle is this eval's own arithmetic from the raw item, supplier and tolerance.
Accepting such goods by revising the order, or returning them, is no longer a path of a new receipt (the order revision
flows are E105-E109).

Mutations this eval must catch: goods above the room counted on the order line; goods above the room held in quarantine.
"""

from decimal import Decimal

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E144"
TITLE = "Goods above the order's room are refused at the dock, never counted or held"
REQUIREMENT = (
    "Block 9 (3.8, 4.2, C3, DF-31), as changed on 15 Dec: a receipt takes in no more than the order's room (the "
    "tolerance); a delivery above it is refused with the room in words, and the units above it left on the dock are "
    "recorded as refused with their reason, never counted, stocked or held"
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
    # a delivery of 210 is more than the order's room: the receipt is refused, never taken in whole
    over = b.receive(client, world, po, [{"line": 1, "qty": 210, "rejected": 3, "reason": "chipped vane"}])
    words = f"At most {want['room']} NOS can be received. 200 ordered plus {format(D(pct).normalize(), 'f')}% tolerance, 0 received so far."
    if over.status_code != 422 or words not in over.text:
        out.find("high", f"210 delivered against a room of {want['room']} answered {over.status_code} {over.text[:200]}; 422 with '{words}' is due")
    # the store takes in the room (3 of them rejected at the gate) and leaves the 6 above it on the dock, with a reason
    on_dock = D(210) - want["room"]
    resp = b.receive(client, world, po, [{"line": 1, "qty": int(want["room"]), "rejected": 3, "reason": "chipped vane",
                                          "refused": int(on_dock), "refused_reason": "above the order and its tolerance"}])
    if resp.status_code != 200:
        out.find("high", f"the room taken in with 3 gate rejections and {on_dock} refused at the dock was not accepted: {resp.status_code} {resp.text[:200]}")
        return out
    body = resp.json()
    db.expire_all()
    counted = want["room"] - 3
    got_counted = D(b.one(world, "select received_qty from po_line where po_no = :p and line_no = 1", p=po))
    out.metrics["counted on the line"] = str(got_counted)
    if got_counted != counted:
        out.find("high", f"the line counted {got_counted}; {want['room']} taken in less 3 rejected is {counted}")
    dock = b.all_rows(world, "select qty_refused, refused_reason from gr_line where po_no = :p", p=po)
    if not dock or D(dock[0][0]) != on_dock or not dock[0][1]:
        out.find("high", f"the {on_dock} left on the dock are recorded as {dock}, with their reason")
    if D(body.get("refused", {}).get("1", 0)) != on_dock:
        out.find("high", f"the receipt response names refused {body.get('refused')}; line 1: {on_dock}")
    if not body.get("return_no"):
        out.find("high", "a gate rejection made no return document (R1 expects one RTN, dispatched that day)")

    usable = b.stock(world).get(("RM-03", "PLT-CKN"), D(0)) - usable_before
    quarantine = b.stock(world, "quarantine").get(("RM-03", "PLT-CKN"), D(0)) - quarantine_before
    out.metrics["usable / quarantine after the receipt"] = f"{usable} / {quarantine}"
    if usable != counted:
        out.find("high", f"usable stock rose by {usable}; only the {counted} counted may enter stock")
    if quarantine != 0:
        out.find("high", f"quarantine rose by {quarantine}; nothing above the order is held any more, it stays on the dock")
    spent = D(
        b.one(
            world,
            "select coalesce(sum(amount), 0) from budget_actual where po_no = :p and source = 'receipt'",
            p=po,
        )
    )
    if spent != b.paise(counted * price):
        out.find("high", f"the budget took {spent} at the order price; the counted goods are worth {b.paise(counted * price)}")
    status = b.one(world, "select status from po where no = :p", p=po)
    line_status = b.one(world, "select status from po_line where po_no = :p and line_no = 1", p=po)
    if (line_status, status) != ("received", "received"):
        out.find("high", f"after the receipt the line is {line_status} and the order {status}; both are received")
    if b.all_rows(world, "select id from receipt_excess where po_no = :p", p=po):
        out.find("high", "goods above the tolerance were held as excess; since 15 Dec they stay on the dock")
    # the excess held on earlier receipts (accept by revision, or return) can no longer arise from a new receipt: the
    # order revision flows are the evals of block 7 (E105-E109)
    return out
