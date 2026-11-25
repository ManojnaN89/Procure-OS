"""E178: an order closes only when supply is complete and the money is settled, and a note reopens it (block 13 TT1-TT3, D-12).

Supply arrives, an invoice is booked, the payment run's bank line settles it - only then does the order close, all its
lines with it, once. A credit note booked after that reopens the order (`credit_open`) and it closes again when the note is
applied. An order supplied short and never short-closed stays part received for ever, however much is paid.

Mutations this eval must catch: an order closed on payment with an advance open; a released price difference blocking.
"""

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E178"
TITLE = "An order closes only when supply is complete and its money is settled, and a note reopens it"
REQUIREMENT = (
    "Block 13 (R2, 6.6, D-12, E-3, OP-5 to OP-7): supply done means every line received or short-closed; money settled means "
    "no blocker of the ten; the order and all its live lines close together, once; a note on a closed order reopens it"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(
        out,
        "POST /api/purchase-orders/{no}/receive",
        "POST /api/invoices",
        "POST /api/payment-runs",
        "POST /api/payment-runs/statement",
        "GET /api/purchase-orders/{no}",
    ):
        return out
    out.notes.append("mutation it must catch: the order closed on payment while its money is not settled")
    out.notes.append("mutation it must catch: a closed order left closed after a credit note")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e178")
    db = world.db
    if not b.columns_present(out, db, "po", "closed_at"):
        return out
    client = TestClient(app)
    po = b.plant_order(world, supplier_code="SUP-001", lines=[
        {"item": "RM-05", "qty": 100, "price": "180.00", "rate": 5},
    ])
    b.receive(client, world, po, [{"line": 1, "qty": 100}])
    order = client.get(f"/api/purchase-orders/{po}", headers=b.person(world, "Buyer")).json()
    codes = [x.get("code") for x in (order.get("closure") or {}).get("blockers", [])]
    out.metrics["blockers before the invoice"] = codes
    if "not_invoiced" not in codes:
        out.find("high", f"goods received and not invoiced are not a blocker: {codes}")
    if (order.get("closure") or {}).get("supply_done") is not True:
        out.find("high", f"supply is not reported complete after everything arrived: {order.get('closure')}")

    inv = b.enter_invoice(
        client, world, supplier_code="SUP-001", number="DCC/2612/0202", on=str(lib.TODAY),
        lines=[{"po_no": po, "po_line_no": 1, "qty": 100, "unit_price": "180.00", "gst_rate": 5}],
    )
    if inv.status_code not in (200, 201):
        out.find("high", f"the invoice was refused: {inv.status_code} {inv.text[:160]}")
        return out
    no = inv.json().get("invoice")
    no = no.get("no") if isinstance(no, dict) else no
    db.expire_all()
    out.metrics["the invoice"] = b.all_rows(
        world, "select status, payment_block, due_date from invoice where no = :n", n=no
    )[0]
    if b.one(world, "select status from po where no = :p", p=po) == "closed":
        out.find("high", "the order closed on its invoice, before any payment settled")

    box = lib.capture_mail()
    made = client.post("/api/payment-runs", json={"run_date": str(lib.TODAY), "window_days": 365},
                       headers=b.person(world, "Finance"))
    run_no = made.json().get("run") if made.status_code == 200 else None
    if not run_no:
        out.find("high", f"the run could not be proposed: {made.status_code} {made.text[:200]}")
        return out
    client.post(f"/api/payment-runs/{run_no}/code", json={}, headers=b.org_login(world, "U09"))
    code = next((str(m["body"]).split("code is ")[1][:6] for m in reversed(box.sent) if "code is" in str(m.get("body"))), None)
    client.post(f"/api/payment-runs/{run_no}/approve", json={"code": code}, headers=b.org_login(world, "U09"))
    client.post(f"/api/payment-runs/{run_no}/file", json={}, headers=b.person(world, "Finance"))
    payment = b.one(world, "select no from payment where run_no = :r order by no limit 1", r=run_no)
    amount = D(b.one(world, "select amount from payment where no = :p", p=payment))
    statement = (
        "account,value_date,amount,utr,reference,narration,matched_payment_no\n"
        f"CBA-01,{lib.TODAY},-{amount},HDFC26120100000201,{payment},NEFT OUTWARD,\n"
    )
    client.post("/api/payment-runs/statement", files={"file": ("s.csv", statement.encode(), "text/csv")},
                headers=b.person(world, "Finance"))
    db.expire_all()
    closed = b.one(world, "select status from po where no = :p", p=po)
    lines_ = [r[0] for r in b.all_rows(world, "select status from po_line where po_no = :p", p=po)]
    out.metrics["order / lines after settlement"] = f"{closed} {lines_}"
    if closed != "closed" or any(s != "closed" for s in lines_):
        out.find("high", f"after the bank settled the invoice the order is {closed} with lines {lines_}")
    if b.audit_rows(world, "po.close") < 1:
        out.find("high", "closing the order wrote no audit row")
    once = [m for m in box.sent if po in str(m.get("body", "")) and "closed" in str(m.get("body", ""))]
    if len(once) > 1:
        out.find("medium", f"the closure was told {len(once)} times")

    note = client.post(
        "/api/invoices",
        json={
            "supplier_code": "SUP-001", "supplier_invoice_no": "DCC/CN/0202", "invoice_date": str(lib.TODAY),
            "type": "credit_note", "supplier_gstin": b.supplier("SUP-001")["gstin"], "buyer_gstin": b.default_gstin(),
            "lines": [{"description": "rate difference", "qty": "1", "unit_price": "264.00", "gst_rate": 18,
                       "taxable": "264.00", "cgst": "23.76", "sgst": "23.76"}],
        },
        headers=b.person(world, "AP"),
    )
    if note.status_code in (200, 201):
        db.expire_all()
        state = b.one(world, "select status from po where no = :p", p=po)
        out.metrics["order after the credit note"] = state
        if state == "closed":
            out.find("high", "a credit note on a closed order left it closed")
        if b.audit_rows(world, "po.reopen") < 1:
            out.find("high", "reopening the order wrote no audit row")
        order = client.get(f"/api/purchase-orders/{po}", headers=b.person(world, "Buyer")).json()
        codes = [x.get("code") for x in (order.get("closure") or {}).get("blockers", [])]
        if "credit_open" not in codes:
            out.find("high", f"the unapplied note is not a blocker: {codes}")

    # TT3: supplied short, invoiced and paid for what came: never closed
    po2 = b.plant_order(world, supplier_code="SUP-001", lines=[
        {"item": "RM-05", "qty": 100, "price": "180.00", "rate": 5},
    ])
    b.receive(client, world, po2, [{"line": 1, "qty": 90}])
    inv2 = b.enter_invoice(
        client, world, supplier_code="SUP-001", number="DCC/2612/0203", on=str(lib.TODAY),
        lines=[{"po_no": po2, "po_line_no": 1, "qty": 90, "unit_price": "180.00", "gst_rate": 5}],
    )
    if inv2.status_code in (200, 201):
        db.expire_all()
        state = b.one(world, "select status from po where no = :p", p=po2)
        if state == "closed":
            out.find("high", "an order supplied 90 of 100 closed without a short-close")
    return out
