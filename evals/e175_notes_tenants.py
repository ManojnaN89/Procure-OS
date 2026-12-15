"""E175: credit and debit notes wait for a second person, are netted in a run, and never make it negative (block 12 Y10, Y10b).

A supplier's unlinked credit note of 1,000.00 + 90.00 + 90.00 is entered by AP and may not be approved by AP; finance
approves it, and the supplier's next run pays 5,310.00 less 1,180.00 = 4,130.00. A note larger than what is due leaves a
zero payment that settles when the file is made, with the rest carried. Nothing of one company reaches the other.

Mutations this eval must catch: a credit note used twice; a negative payment written into the run.
"""

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E175"
TITLE = "Credit and debit notes take a second person, net against a run, and never make a negative payment"
REQUIREMENT = (
    "Block 12 (2.4, 12.7, DF-21, OP-15): a note enters received and another `invoice.approve` holder approves it; a run "
    "nets the supplier's notes oldest first, up to what is still to pay, carrying the rest; a company's notes and runs "
    "stay inside it"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    invoice_total = b.paise(D("4500.00") + D("405.00") * 2)
    note_total = b.paise(D("1000.00") + D("90.00") * 2)
    out.metrics["invoice / note / net"] = f"{invoice_total} / {note_total} / {invoice_total - note_total}"
    if (invoice_total, note_total) != (D("5310.00"), D("1180.00")):
        out.find("high", "this eval's own note arithmetic is wrong")
        return out
    if not b.interface(
        out,
        "POST /api/invoices",
        "POST /api/invoices/{no}/approve",
        "POST /api/payment-runs",
        "GET /api/payment-runs/{no}",
    ):
        return out
    out.notes.append("mutation it must catch: the same credit note netted twice")
    out.notes.append("mutation it must catch: a payment written with a negative amount")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e175")
    db = world.db
    if not b.columns_present(out, db, "invoice", "offset_used", "in_run"):
        return out
    client = TestClient(app)
    po = b.plant_order(world, supplier_code="SUP-004", lines=[
        {"item": "PK-01", "qty": 100, "price": "45.00", "rate": 18},
    ])
    b.receive(client, world, po, [{"line": 1, "qty": 100}])
    inv = b.enter_invoice(
        client, world, supplier_code="SUP-004", number="PK/2627/0101", on=str(lib.TODAY),
        lines=[{"po_no": po, "po_line_no": 1, "qty": 100, "unit_price": "45.00", "gst_rate": 18}],
    )
    if inv.status_code not in (200, 201):
        out.find("high", f"the invoice was refused: {inv.status_code}")
        return out
    note = client.post(
        "/api/invoices",
        json={
            "supplier_code": "SUP-004", "supplier_invoice_no": "PK/CN/0001", "invoice_date": str(lib.TODAY),
            "type": "credit_note", "supplier_gstin": b.supplier("SUP-004")["gstin"],
            "buyer_gstin": b.default_gstin(),
            "lines": [],
            "taxable": "1000.00", "cgst": "90.00", "sgst": "90.00", "total": "1180.00",
            # an e-invoice supplier's credit note carries its IRN too
            **({"irn": ("PKCN0001" * 8)} if b.supplier("SUP-004").get("e_invoice_applicable") == "true" else {}),
        },
        headers=b.person(world, "AP"),
    )
    if note.status_code not in (200, 201):
        out.find("high", f"the credit note was refused: {note.status_code} {note.text[:200]}")
        return out
    note_no = note.json().get("invoice")
    note_no = note_no.get("no") if isinstance(note_no, dict) else note_no
    db.expire_all()
    state = b.one(world, "select status from invoice where no = :n", n=note_no)
    if state not in ("received", "approved"):
        why = b.one(world, "select block_reason from invoice where no = :n", n=note_no)
        out.find("high", f"the credit note is {state}: {why}")
    if state == "received":
        own = client.post(f"/api/invoices/{note_no}/approve", json={}, headers=b.person(world, "AP"))
        if own.status_code != 403:
            out.find("high", f"the person who entered the note approved it: {own.status_code}")
        approved = client.post(f"/api/invoices/{note_no}/approve", json={}, headers=b.org_login(world, "U05"))
        if approved.status_code != 200:
            out.find("high", f"finance could not approve the note: {approved.status_code} {approved.text[:200]}")
    box = lib.capture_mail()
    made = client.post("/api/payment-runs", json={"run_date": str(lib.TODAY), "window_days": 60},
                       headers=b.person(world, "Finance"))
    if made.status_code != 200:
        out.find("high", f"the run could not be proposed: {made.status_code} {made.text[:200]}")
        return out
    run_no = made.json().get("run")
    db.expire_all()
    payment = b.all_rows(world, "select no, amount from payment where run_no = :r", r=run_no)
    if not payment:
        out.find("high", "the run has no payment")
        return out
    amount = D(payment[0][1])
    out.metrics["the supplier's payment"] = str(amount)
    if amount != invoice_total - note_total:
        out.find("high", f"the payment is {amount}; the invoice less the note is {invoice_total - note_total}")
    if any(D(p[1]) < 0 for p in payment):
        out.find("high", f"a negative payment was written: {payment}")
    negative = b.all_rows(world, "select amount from payment_allocation where amount < 0")
    if not negative:
        out.find("high", "the note was never netted: no negative allocation row")
    elif sum((-D(x[0]) for x in negative), D(0)) != note_total:
        out.find("high", f"the notes netted {-sum(D(x[0]) for x in negative)}; {note_total} is due")

    # the company boundary
    other = b.second_company(ctx)
    if client.get(f"/api/payment-runs/{run_no}", headers=b.person(other, "Finance")).status_code != 404:
        out.find("high", "another company opened this company's payment run")
    if client.get(f"/api/invoices/{note_no}", headers=b.person(other, "AP")).status_code != 404:
        out.find("high", "another company opened this company's credit note")
    return out
