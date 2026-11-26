"""E158: invoice mail and drafts — the sender's verdict, the received date and the locked gate (block 10 M1, M2, A1, P1).

An e-invoice read from its QR code needs no model and enters nothing until AP confirms it (D54: the platform never books
an invoice by itself). The date the document arrived is the date AP's confirmation keeps, not the day AP got to it. The
automation gate cannot be set to act alone (422). Only the people of 10.11 may list drafts.

Mutations this eval must catch: the received date taken as the day AP confirmed; a clean reading entered without AP.
"""

import sys
from datetime import date

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E158"
TITLE = "A read invoice waits for AP, keeps the day it arrived, and the gate can never act alone"
REQUIREMENT = (
    "Block 10 (10.8, 10.9, 10.10, D54, OP-12, OP-13): a QR e-invoice is read by code with no model call into a draft; AP "
    "confirms and the draft's own received date is kept; the automation gate is locked; drafts are not readable by everyone"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(
        out,
        "POST /api/invoice-drafts/upload",
        "POST /api/invoice-drafts/{draft_id}/confirm",
        "GET /api/invoice-drafts",
        "PUT /api/setup/automation/{decision_type}",
    ):
        return out
    out.notes.append("mutation it must catch: the invoice dated the day AP confirmed it")
    out.notes.append("mutation it must catch: a clean reading entered without a person")
    sys.path.insert(0, str(lib.ROOT / "tests"))
    import invoice_documents as docs  # noqa: E402
    from fastapi.testclient import TestClient

    from p2p.invoices import einvoice
    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e158")
    db = world.db
    if not b.table_exists(db, "invoice_draft"):
        out.find("high", "the invoice_draft table is missing")
        return out
    client = TestClient(app)
    b.load_history_orders(world)

    # an e-invoice supplier's invoice on a line that has goods: SUP-003/SUP-004 are e-invoice suppliers
    e_suppliers = {s["code"] for s in b.master("supplier") if s["e_invoice_applicable"] == "true"}
    invoices = {r["no"]: r for r in b.history("invoice") if r["type"] == "invoice" and r["irn"]}
    lines: dict[str, list[dict[str, str]]] = {}
    for r in b.history("invoice_line"):
        lines.setdefault(r["invoice_no"], []).append(r)
    pick = next(
        (r for r in invoices.values() if r["supplier_code"] in e_suppliers and lines.get(r["no"])),
        None,
    )
    if pick is None:
        out.find("medium", "the dataset has no e-invoice to print")
        return out
    rows_ = lines[pick["no"]]
    sup = b.supplier(pick["supplier_code"])
    text = [
        "TAX INVOICE", sup["legal_name"], f"GSTIN: {pick['supplier_gstin']}",
        f"Invoice No: {pick['supplier_invoice_no']}", f"Date: {pick['invoice_date']}",
        f"Bill to GSTIN: {pick['buyer_gstin']}",
    ] + [
        f"{i} {ln['po_no']}/{ln['po_line_no']} {ln['description']} {ln['qty']} {ln['unit_price']} {ln['taxable']} {ln['gst_rate']}"
        for i, ln in enumerate(rows_, 1)
    ] + [f"Taxable {pick['taxable']}", f"Total {pick['total']}", f"IRN: {pick['irn']}"]
    on = lib.TODAY
    printed_on = date.fromisoformat(pick["invoice_date"])
    qr = docs.qr_array(
        einvoice.make_qr_text(
            irn=pick["irn"],
            seller_gstin=pick["supplier_gstin"],
            buyer_gstin=pick["buyer_gstin"],
            doc_no=pick["supplier_invoice_no"],
            doc_type="INV",
            doc_date=printed_on,
            total=D(pick["total"]),
            item_count=len(rows_),
            hsn="",
        )
    )
    pdf = docs.pdf(text, qr)

    calls_before = int(b.one(world, "select count(*) from model_call"))
    uploaded = client.post(
        "/api/invoice-drafts/upload",
        files={"file": ("e-invoice.pdf", pdf, "application/pdf")},
        headers=b.person(world, "AP"),
    )
    if uploaded.status_code not in (200, 201):
        out.find("high", f"the e-invoice upload was refused: {uploaded.status_code} {uploaded.text[:200]}")
        return out
    draft_id = (uploaded.json() or {}).get("id") or (uploaded.json() or {}).get("draft_id")
    if int(b.one(world, "select count(*) from model_call")) != calls_before:
        out.find("high", "reading a valid e-invoice called a model")
    draft = b.all_rows(world, "select status, path from invoice_draft where id = :i", i=draft_id)
    out.metrics["draft after the upload"] = draft[0] if draft else None
    if not draft or draft[0][0] != "pending":
        out.find("high", f"the draft is {draft}, not waiting for AP")
    if draft and draft[0][1] != "qr":
        out.find("high", f"the draft was read by {draft[0][1]}, not by its QR code")

    locked = client.put("/api/setup/automation/invoice.read", json={"level": "auto", "reason": "the eval tries to set the gate to act alone"},
        headers=b.person(world, "Admin"),
    )
    if locked.status_code != 422:
        out.find("high", f"the invoice-reading gate was set to act alone: {locked.status_code} {locked.text[:160]}")
    elif "person" not in locked.text.lower():
        out.find("medium", f"the refusal does not say a person decides: {locked.text[:160]}")

    for role in ("Requester", "Store"):
        if client.get("/api/invoice-drafts", headers=b.person(world, role)).status_code != 403:
            out.find("high", f"{role} can list invoice drafts")
    if client.get("/api/invoice-drafts", headers=b.person(world, "AP")).status_code != 200:
        out.find("high", "AP cannot list invoice drafts")

    # AP confirms three days later: the invoice keeps the day the document was uploaded
    b.at(lib.TODAY + __import__("datetime").timedelta(days=3))
    confirmed = client.post(
        f"/api/invoice-drafts/{draft_id}/confirm",
        json={"edits": {}},
        headers=b.person(world, "AP"),
    )
    if confirmed.status_code not in (200, 201):
        out.find("high", f"AP could not confirm the draft: {confirmed.status_code} {confirmed.text[:200]}")
        return out
    db.expire_all()
    no = (confirmed.json() or {}).get("invoice")
    no = no.get("no") if isinstance(no, dict) else no
    got = b.all_rows(world, "select received_on, supplier_invoice_no from invoice where no = :n", n=no)
    if not got:
        out.find("high", "the confirmed draft made no invoice")
    elif str(got[0][0]) != str(on):
        out.find("high", f"the invoice is received on {got[0][0]}; the document arrived on {on}")
    return out
