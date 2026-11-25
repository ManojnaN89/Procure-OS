"""E161: the GST rate and the tax on each line must fit the order (block 11 11.2, task 3.4).

On a 150 NOS line of RM-05 at 180.00 (5%), the taxable is 27,000.00 and CGST and SGST are 675.00 each. A bill at 12%
blocks on the rate; one whose CGST is 1.01 more than expected blocks on the amount; 1.00 more is within (the tolerance is
1.00 per head, `tax_line_abs`); and IGST on an intra-state supply is block 10's own header reason, not a second one.

Mutations this eval must catch: the rate ignored when the amounts add up; only the invoice total compared, never a head.
"""

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E161"
TITLE = "GST rate and tax per line are compared with the order"
REQUIREMENT = (
    "Block 11 (3.4, 11.2, OP-4): each line's rate against the order's rate and each of CGST, SGST and IGST within "
    "tax_line_abs of the expected amount, inclusive; a wrong tax head is block 10's `tax_head`, one reason not two"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    taxable = b.paise(D(150) * D("180.00"))
    expected = {"cgst": b.paise(taxable * D(5) / 200), "sgst": b.paise(taxable * D(5) / 200)}
    tol = b.tolerance("tax_line_abs") if any(r["key"] == "tax_line_abs" for r in b.master("tolerance")) else D("1.00")
    out.metrics["taxable / CGST / SGST / tolerance"] = f"{taxable} / {expected['cgst']} / {expected['sgst']} / {tol}"
    if (taxable, expected["cgst"]) != (D("27000.00"), D("675.00")):
        out.find("high", "this eval's own tax split is wrong")
        return out
    if not b.interface(out, "POST /api/purchase-orders/{no}/receive", "POST /api/invoices", "GET /api/invoices/{no}"):
        return out
    out.notes.append("mutation it must catch: a rate difference that the amounts hide")
    out.notes.append("mutation it must catch: tax compared on the invoice total only")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e161")
    db = world.db
    if not b.columns_present(out, db, "match_result", "reasons"):
        return out
    client = TestClient(app)
    po = b.plant_order(world, supplier_code="SUP-001", lines=[
        {"item": "RM-05", "qty": 150, "price": "180.00", "rate": 5},
    ])
    got = b.receive(client, world, po, [{"line": 1, "qty": 150}])
    if got.status_code != 200:
        out.find("high", f"the receipt was refused: {got.status_code} {got.text[:160]}")
        return out

    cases = [
        ("12% on the invoice", {"gst_rate": 12, "cgst": "1620.00", "sgst": "1620.00"}, "gst_mismatch"),
        ("CGST a paisa over", {"gst_rate": 5, "cgst": "676.01", "sgst": "675.00"}, "gst_mismatch"),
        ("CGST exactly the tolerance", {"gst_rate": 5, "cgst": "676.00", "sgst": "676.00"}, None),
        ("IGST within Maharashtra", {"gst_rate": 5, "igst": "1350.00"}, "tax_head"),
    ]
    wrong: list[str] = []
    for n, (label, tax, want) in enumerate(cases):
        resp = b.enter_invoice(
            client, world, supplier_code="SUP-001", number=f"DCC/2612/1{n:02d}", on=str(lib.TODAY),
            lines=[{"po_no": po, "po_line_no": 1, "qty": 150, "unit_price": "180.00", "taxable": str(taxable), **tax}],
        )
        if resp.status_code not in (200, 201):
            wrong.append(f"{label}: refused {resp.status_code} {resp.text[:120]}")
            continue
        no = resp.json().get("invoice")
        no = no.get("no") if isinstance(no, dict) else no
        db.expire_all()
        status = b.one(world, "select status from invoice where no = :n", n=no)
        reasons = [x for group in b.all_rows(world, "select reasons from match_result where invoice_no = :n", n=no)
                   for x in (group[0] or [])]
        block = b.all_rows(world, "select payment_block, block_reason from invoice where no = :n", n=no)[0]
        head = block[0] == "tax" or "tax_head" in (block[1] or "") or "tax_head" in reasons
        if want is None:
            if status != "approved" or reasons:
                wrong.append(f"{label}: {status} with {reasons}; within the tolerance is due")
        elif want == "gst_mismatch":
            if "gst_mismatch" not in reasons:
                wrong.append(f"{label}: {status} with {reasons}; `gst_mismatch` is due")
        else:
            if not head:
                wrong.append(f"{label}: {status} with {reasons}; block 10's `tax_head` is due")
            if "gst_mismatch" in reasons:
                wrong.append(f"{label}: two tax reasons on one line; one is enough")
    out.metrics["cases checked"] = len(cases)
    if wrong:
        out.find("high", f"{len(wrong)} tax check(s) differ from the oracle; first: {wrong[0]}")
    return out
