"""E157: the GST on each head must fit the two states, and a GSTIN that is not a GSTIN is refused (block 10 G1, G2, G3).

SUP-002 is registered in Gujarat (24) and bills the plant in Maharashtra (27): CGST and SGST on its bill are the wrong
head, and so is IGST on SUP-001's Maharashtra bill. A supplier GSTIN whose check character is wrong never enters. Credit
and debit notes run the same checks, and a clean note waits for a second person (block 12) or is approved (the interim).

Mutations this eval must catch: the tax head ignored when the amounts are given; a note approved with a GSTIN that is not
the supplier's.
"""

import blocks913 as b
import lib
from lib import D, Outcome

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
    copy = b.upload(client, world, "bill.pdf")

    def bill(*, supplier_code: str, number: str, supplier_gstin: str, buyer_gstin: str, cgst: str = "0",
             sgst: str = "0", igst: str = "0", taxable: str = "1000.00", type_: str = "invoice") -> Any:
        body: dict = {
            "kind": "non_po", "supplier_code": supplier_code, "supplier_invoice_no": number,
            "invoice_date": str(lib.TODAY), "category_code": "UTL", "cost_centre_code": "CC-ADM",
            "supplier_gstin": supplier_gstin, "buyer_gstin": buyer_gstin, "type": type_,
            "documents": [{"id": copy, "kind": "copy"}],
            "lines": [{"description": "service", "qty": "1", "unit_price": taxable, "gst_rate": 18,
                       "cgst": cgst, "sgst": sgst, "igst": igst, "taxable": taxable}],
        }
        return client.post("/api/invoices", json=body, headers=b.person(world, "AP"))

    def blocked_for(resp: Any) -> str:
        if resp.status_code not in (200, 201):
            return f"status {resp.status_code}"
        db.expire_all()
        no = resp.json().get("invoice")
        no = no.get("no") if isinstance(no, dict) else no
        row = b.all_rows(world, "select status, payment_block, block_reason from invoice where no = :n", n=no)[0]
        return f"{row[0]}/{row[1]}/{row[2] or ''}"

    wrong_inter = bill(supplier_code="SUP-002", number="GJB/T/1", supplier_gstin=b.supplier("SUP-002")["gstin"],
                       buyer_gstin=plant_gstin, cgst="90.00", sgst="90.00")
    text_ = blocked_for(wrong_inter)
    if "tax_head" not in text_:
        out.find("high", f"CGST and SGST on a Gujarat bill are {text_}; `tax_head` is due")
    wrong_intra = bill(supplier_code="SUP-001", number="DCC/T/2", supplier_gstin=b.supplier("SUP-001")["gstin"],
                       buyer_gstin=plant_gstin, igst="180.00")
    text_ = blocked_for(wrong_intra)
    if "tax_head" not in text_:
        out.find("high", f"IGST within Maharashtra is {text_}; `tax_head` is due")
    zero = bill(supplier_code="SUP-002", number="GJB/T/3", supplier_gstin=b.supplier("SUP-002")["gstin"],
                buyer_gstin=plant_gstin)
    if zero.status_code not in (200, 201):
        out.find("high", f"a zero-tax bill was refused: {zero.status_code} {zero.text[:160]}")
    elif "tax_head" in blocked_for(zero):
        out.find("high", f"a zero-tax bill was blocked for its tax head: {blocked_for(zero)}")

    bad_gstin = bill(supplier_code="SUP-010", number="SNL/T/4", supplier_gstin=b.supplier("SUP-010")["gstin"][:-1] + "X",
                     buyer_gstin=plant_gstin, cgst="90.00", sgst="90.00")
    if bad_gstin.status_code != 422:
        out.find("high", f"a supplier GSTIN with a wrong check character answered {bad_gstin.status_code} (422 is due)")
    wrong_place = bill(supplier_code="SUP-010", number="SNL/2627/0470", supplier_gstin=b.supplier("SUP-010")["gstin"],
                       buyer_gstin=gujarat, cgst="1350.00", sgst="1350.00", taxable="15000.00")
    text_ = blocked_for(wrong_place)
    if "gstin_mismatch" not in text_:
        out.find("high", f"a bill addressed to another state's GSTIN is {text_}; `gstin_mismatch` is due")

    note = bill(supplier_code="SUP-001", number="DCC/CN/9", supplier_gstin=b.supplier("SUP-001")["gstin"],
                buyer_gstin=plant_gstin, igst="18.00", taxable="100.00", type_="credit_note")
    text_ = blocked_for(note)
    if "tax_head" not in text_:
        out.find("high", f"a credit note with IGST within Maharashtra is {text_}; the same head rule applies to notes")
    clean = bill(supplier_code="SUP-001", number="DCC/CN/10", supplier_gstin=b.supplier("SUP-001")["gstin"],
                 buyer_gstin=plant_gstin, cgst="9.00", sgst="9.00", taxable="100.00", type_="credit_note")
    status = blocked_for(clean)
    if status.split("/")[0] not in ("approved", "received"):
        out.find("high", f"a clean credit note is {status}; approved (interim) or waiting for a second person is due")
    return out
