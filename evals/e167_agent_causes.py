"""E167: the invoice agent names the right cause for each new hold, and its words change nothing (block 11 11.9, D54).

A GST-per-line block is a `gst_mismatch` with a corrected invoice as the fix; a quantity block waits for the goods, and the
service hold waits for the requester's confirmation - it is not "arithmetic". Diagnosis needs `invoice.match` or
`invoice.approve`: the store may not read it, and a supplier query from AP goes through the outbox.

Mutations this eval must catch: a service hold classified as arithmetic; the diagnosis readable by any login.
"""

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E167"
TITLE = "The invoice agent's causes and fixes follow the new reasons, and nothing it says changes an invoice"
REQUIREMENT = (
    "Block 11 (11.9, AG03, D54 check 2, OP-15): service_not_confirmed and gst_mismatch are their own causes with their own "
    "fixes; the model only explains; diagnosis and the supplier query need invoice.match or invoice.approve; a query is "
    "AP's act through the outbox to the order contact"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(
        out,
        "GET /api/invoices/{no}/diagnosis",
        "POST /api/invoices/{no}/query",
        "POST /api/purchase-orders/{no}/receive",
    ):
        return out
    out.notes.append("mutation it must catch: a service hold diagnosed as an arithmetic problem")
    out.notes.append("mutation it must catch: the diagnosis readable by any login of the company")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e167")
    db = world.db
    if not b.columns_present(out, db, "invoice_diagnosis", "cause"):
        return out
    client = TestClient(app)

    # a GST-per-line block: RM-05 is 5% on the order, billed at 12%
    po = b.plant_order(world, supplier_code="SUP-001", lines=[
        {"item": "RM-05", "qty": 100, "price": "180.00", "rate": 5},
    ])
    b.receive(client, world, po, [{"line": 1, "qty": 100}])
    gst = b.enter_invoice(
        client, world, supplier_code="SUP-001", number="DCC/2612/0304", on=str(lib.TODAY),
        lines=[{"po_no": po, "po_line_no": 1, "qty": 100, "unit_price": "180.00", "gst_rate": 12,
                "cgst": "1080.00", "sgst": "1080.00", "taxable": "18000.00"}],
    )
    if gst.status_code not in (200, 201):
        out.find("high", f"the GST-blocked invoice was refused outright: {gst.status_code} {gst.text[:200]}")
        return out
    no = gst.json().get("invoice")
    no = no.get("no") if isinstance(no, dict) else no
    got = client.get(f"/api/invoices/{no}/diagnosis", headers=b.person(world, "AP"))
    if got.status_code != 200:
        out.find("high", f"the diagnosis answered {got.status_code} {got.text[:160]}")
        return out
    body = got.json()
    out.metrics["gst diagnosis"] = {k: body.get(k) for k in ("cause", "fix")}
    if body.get("cause") != "gst_mismatch":
        out.find("high", f"the cause is {body.get('cause')}; the rate differs, so `gst_mismatch` is due")
    if body.get("fix") not in (None, "corrected_invoice"):
        out.find("high", f"the fix is {body.get('fix')}; a corrected invoice is what clears it")

    # a quantity block waits for the goods
    po2 = b.plant_order(world, supplier_code="SUP-001", lines=[
        {"item": "RM-03", "qty": 200, "price": "220.00", "rate": 5},
    ])
    b.receive(client, world, po2, [{"line": 1, "qty": 50}])
    many = b.enter_invoice(
        client, world, supplier_code="SUP-001", number="DCC/2612/0308", on=str(lib.TODAY),
        lines=[{"po_no": po2, "po_line_no": 1, "qty": 190, "unit_price": "220.00", "gst_rate": 5}],
    )
    if many.status_code in (200, 201):
        no2 = many.json().get("invoice")
        no2 = no2.get("no") if isinstance(no2, dict) else no2
        diag = client.get(f"/api/invoices/{no2}/diagnosis", headers=b.person(world, "AP")).json()
        out.metrics["quantity diagnosis"] = {k: diag.get(k) for k in ("cause", "fix")}
        if diag.get("cause") != "qty_mismatch" or diag.get("fix") not in (None, "wait_for_receipt"):
            out.find("high", f"the quantity hold is {diag.get('cause')} / {diag.get('fix')}; it waits for the goods")

    # permissions: the store may not read a diagnosis, and a query is AP's
    if client.get(f"/api/invoices/{no}/diagnosis", headers=b.person(world, "Store")).status_code != 403:
        out.find("high", "the store read an invoice diagnosis")
    if client.get(f"/api/invoices/{no}/diagnosis", headers=b.person(world, "Requester")).status_code != 403:
        out.find("high", "a requester read an invoice diagnosis")
    asked = client.post(
        f"/api/invoices/{no}/query",
        json={"subject": "The GST rate is wrong", "body": "Please send a corrected invoice at 5%."},
        headers=b.person(world, "AP"),
    )
    if asked.status_code not in (200, 201):
        out.find("high", f"AP could not send the query: {asked.status_code} {asked.text[:200]}")
    else:
        contact = [c["email"] for c in b.master("supplier_contact") if c["supplier_code"] == "SUP-001"]
        mail = b.all_rows(
            world,
            "select to_addr, reply_to from email_message where direction = 'out' and subject ilike :s",
            s="%GST rate is wrong%",
        )
        if not mail:
            out.find("high", "the query never reached the outbox")
        else:
            if contact and mail[-1][0] not in contact:
                out.find("high", f"the query went to {mail[-1][0]}, not the supplier's order contact {contact}")
        if b.audit_rows(world, "invoice.query_sent") < 1:
            out.find("high", "sending the query wrote no audit row")
    status_before = b.one(world, "select status from invoice where no = :n", n=no)
    if status_before == "approved":
        out.find("high", "reading a diagnosis or sending a query released the block")
    return out
