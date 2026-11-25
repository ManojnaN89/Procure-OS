"""E157 rewritten: GST heads are tested on invoices with an order (any supplier), bills on a bill-enabled category.

The head rule is about the two states, not about how the document arrived: a Gujarat supplier's CGST/SGST and a Maharashtra
supplier's IGST are both the wrong head on an invoice with an order, and a zero-tax line passes. The bill-only checks (a
GSTIN whose check character is wrong, a buyer GSTIN of another state) use Sahyadri, which is approved for UTL. A credit
note names the invoice it corrects and is judged on the same head rule.

Mutations this eval must catch: IGST or CGST/SGST accepted whatever the two states; a credit note approved with a wrong head.
"""

import blocks913 as b
import lib
from lib import D, Outcome
from typing import Any

ID = "E157"
TITLE = "GST heads must fit the two states, GSTINs are checked, and notes follow the same rules"
REQUIREMENT = (
    "Block 10 (10.7, G1-G3, N-2, N-6): an intra-state supply may only carry CGST and SGST and an inter-state one only "
    "IGST; a GSTIN that fails its own check is refused 422; the buyer GSTIN must be the bill's place; notes are checked too"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    plant_gstin, gujarat = "27APXCA0000P1ZL", "24APXCA0000P1ZR"
    out.metrics["states"] = f"plant {plant_gstin[:2]}, SUP-002 {b.supplier('SUP-002')['state_code']}"
    if not b.interface(out, "POST /api/invoices", "GET /api/invoices/{no}"):
        return out
    out.notes.append("mutation it must catch: IGST or CGST/SGST accepted whatever the two states")
    out.notes.append("mutation it must catch: a credit note approved with a GSTIN that is not on file")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e157")
    db = world.db
    if not b.columns_present(out, db, "invoice", "kind", "payment_block", "block_reason"):
        return out
    if not b.block10_data(out, world):
        return out
    client = TestClient(app)
    quality = b.ensure_org_user(world, "U11", "Swati Patil", "Quality")
    b.ensure_role(world, "Quality", "grn.inspect", "stock.view")
    copy = b.upload(client, world, "bill.pdf")

    def blocked_for(resp: Any) -> str:
        if resp.status_code not in (200, 201):
            return f"status {resp.status_code} {resp.text[:120]}"
        db.expire_all()
        no = resp.json().get("invoice")
        no = no.get("no") if isinstance(no, dict) else no
        row = b.all_rows(world, "select status, payment_block, block_reason from invoice where no = :n", n=no)[0]
        codes = [
            str(c)
            for (c,) in b.all_rows(world, "select reason_codes from match_result where invoice_no = :n", n=no)
            if c
        ]
        return f"{row[0]}/{row[1]}/{row[2] or ''}/{' '.join(codes)}"

    # ---- an invoice with an order: the head is judged whatever the supplier bills ----
    def with_order(supplier_code: str, item: str, price: str, rate: int, qty: int = 100) -> str:
        po = b.plant_order(world, supplier_code=supplier_code, lines=[
            {"item": item, "qty": qty, "price": price, "rate": rate},
        ])
        got = b.receive(client, world, po, [{"line": 1, "qty": qty}])
        if got.status_code != 200:
            out.find("high", f"the receipt for {supplier_code} was refused: {got.status_code} {got.text[:160]}")
            return po
        if 1 in (got.json().get("pending_inspection") or []):
            checked = b.inspect(
                client, world, got.json()["receipt"], [{"line": 1, "qty": qty}], headers=quality
            )
            if checked.status_code != 200:
                out.find("high", f"the inspection for {supplier_code} was refused: {checked.status_code} {checked.text[:160]}")
        return po

    def po_invoice(po: str, supplier_code: str, number: str, qty: int, price: str, rate: int,
                   cgst: str | None = None, sgst: str | None = None, igst: str | None = None) -> Any:
        line: dict = {"po_no": po, "po_line_no": 1, "qty": qty, "unit_price": price, "gst_rate": rate}
        taxable = b.paise(D(qty) * D(price))
        line["taxable"] = str(taxable)
        if cgst is not None:
            line["cgst"], line["sgst"] = cgst, sgst or "0"
        if igst is not None:
            line["igst"] = igst
        return b.enter_invoice(
            client, world, supplier_code=supplier_code, number=number, on=str(lib.TODAY), lines=[line]
        )

    po_gj = with_order("SUP-002", "RM-06", "38.00", 18)
    wrong_inter = po_invoice(po_gj, "SUP-002", "GJB/T/1", 100, "38.00", 18, cgst="342.00", sgst="342.00")
    text_ = blocked_for(wrong_inter)
    if "cgst and sgst are due" not in text_.lower():
        out.find("high", f"CGST and SGST on a Gujarat supplier's invoice are {text_}; the spec's head-rule refusal is due")

    po_mh = with_order("SUP-001", "RM-05", "180.00", 5)
    wrong_intra = po_invoice(po_mh, "SUP-001", "DCC/T/2", 100, "180.00", 5, igst="900.00")
    text_ = blocked_for(wrong_intra)
    if "igst is due" not in text_.lower():
        out.find("high", f"IGST within Maharashtra is {text_}; the spec's head-rule refusal is due")

    zero = po_invoice(po_gj, "SUP-002", "GJB/T/3", 10, "38.00", 0)
    if zero.status_code not in (200, 201):
        out.find("high", f"a zero-tax invoice was refused: {zero.status_code} {zero.text[:160]}")
    elif "due" in blocked_for(zero).lower() and "cgst" in blocked_for(zero).lower():
        out.find("high", f"a zero-tax invoice was blocked for its tax head: {blocked_for(zero)}")

    # ---- a bill: the GSTIN itself and the buyer's place ----
    def bill(*, number: str, supplier_gstin: str, buyer_gstin: str, cgst: str = "0", sgst: str = "0",
             taxable: str = "1000.00") -> Any:
        irn = b.irn_for("SUP-010", number, lib.TODAY)
        body: dict = {
            "kind": "non_po", "supplier_code": "SUP-010", "number": number, "date": str(lib.TODAY),
            "category_code": "UTL", "cost_centre_code": "CC-ADM",
            "supplier_gstin": supplier_gstin, "buyer_gstin": buyer_gstin,
            "documents": [{"id": copy, "kind": "copy"}],
            "lines": [{"description": "service", "qty": "1", "unit_price": taxable, "gst_rate": 18,
                       "cgst": cgst, "sgst": sgst, "taxable": taxable}],
        }
        if irn:
            body["irn"] = irn
        return client.post("/api/invoices", json=body, headers=b.person(world, "AP"))

    bad_gstin = bill(number="SNL/T/4", supplier_gstin=b.supplier("SUP-010")["gstin"][:-1] + "X",
                     buyer_gstin=plant_gstin, cgst="90.00", sgst="90.00")
    if bad_gstin.status_code != 422:
        out.find("high", f"a supplier GSTIN with a wrong check character answered {bad_gstin.status_code} (422 is due)")
    wrong_place = bill(number="SNL/2627/0470", supplier_gstin=b.supplier("SUP-010")["gstin"],
                       buyer_gstin=gujarat, cgst="1350.00", sgst="1350.00", taxable="15000.00")
    text_ = blocked_for(wrong_place)
    if "does not match the supplier" not in text_.lower() and "gstin_mismatch" not in text_.lower():
        out.find("high", f"a bill addressed to another state's GSTIN is {text_}; `gstin_mismatch` is due")

    # ---- notes: linked to the invoice they correct, judged on the same heads ----
    def note(number: str, ref: str, *, igst: str = "0", cgst: str = "0", sgst: str = "0") -> Any:
        body: dict = {
            "supplier_code": "SUP-001", "number": number, "date": str(lib.TODAY), "type": "credit_note",
            "supplier_gstin": b.supplier("SUP-001")["gstin"], "buyer_gstin": plant_gstin,
            "ref_invoice_no": ref, "taxable": "100.00", "cgst": cgst, "sgst": sgst, "igst": igst,
            "lines": [],
        }
        return client.post("/api/invoices", json=body, headers=b.person(world, "AP"))

    reference = b.one(world, "select no from invoice where supplier_code = 'SUP-001' and type = 'invoice' order by no limit 1")
    if not reference:
        out.find("medium", "no SUP-001 invoice exists for a credit note to name")
        return out
    note_bad = note("DCC/CN/9", reference, igst="18.00")
    text_ = blocked_for(note_bad)
    if "cgst and sgst are due" not in text_.lower():
        out.find("high", f"a credit note with IGST within Maharashtra is {text_}; the same head rule applies to notes")
    clean = note("DCC/CN/10", reference, cgst="9.00", sgst="9.00")
    status = blocked_for(clean)
    if status.split("/")[0] not in ("approved", "received"):
        out.find("high", f"a clean credit note is {status}; approved (interim) or waiting for a second person is due")
    return out
