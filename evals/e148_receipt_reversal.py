"""E148: reversing a goods receipt and what it undoes (block 9 R6, R6b, R6d; R6c is the month lock in E181).

Order D: SUP-001 RM-05 100 NOS at 180.00, 5% (18,000.00 + 450.00 + 450.00 = 18,900.00), sent. On Mon 7 Dec the store
receives 100 and on Wed 9 Dec reverses it: usable stock back out, nothing counted, the order back to sent, the budget minus
18,000.00. The window is `grn_edit_window_days` working days on the receiving place's calendar (PLT-CKN works Mon-Sat), so
a receipt on Mon 7 Dec may still be reversed on Thu 10 Dec; Fri 11 Dec waits for the person who may approve.

Mutations this eval must catch: the window counted on the Mon-Fri company calendar (Fri 11 Dec would be done at once); a
reversal allowed while an invoice is booked against the goods.
"""

from datetime import date

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E148"
TITLE = "Reversing a receipt undoes stock, the line, the order and the budget, inside the window"
REQUIREMENT = (
    "Block 9 (3.6, OP-13 to OP-16): the whole receipt is reversed in one transaction with its stock, reservation, line, "
    "order, budget and serial effects; the window is working days on the receiving calendar; later it needs a person who "
    "did not propose it; a booked invoice refuses it"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    rate, price, qty = D(5), D("180.00"), D(100)
    amounts = b.line_amounts(qty, price, rate, b.is_intra("SUP-001"))
    total = amounts["taxable"] + amounts["cgst"] + amounts["sgst"] + amounts["igst"]
    out.metrics["order D total"] = str(total)
    received_on, inside, edge, outside = date(2026, 12, 7), date(2026, 12, 9), date(2026, 12, 10), date(2026, 12, 11)
    if not b.interface(
        out,
        "POST /api/purchase-orders/{no}/receive",
        "POST /api/receipts/{no}/reverse",
        "POST /api/invoices",
        "POST /api/admin/proposals/{proposal_id}/approve",
    ):
        return out
    out.notes.append("mutation it must catch: the reversal window counted in calendar days or on Mon-Fri")
    out.notes.append("mutation it must catch: a reversal of goods an invoice already covers")
    from fastapi.testclient import TestClient
    from p2p.main import app

    world = lib.build_world("e148")
    db = world.db
    if not b.columns_present(out, db, "goods_receipt", "status", "reversed_on", "reversal_reason"):
        return out
    client = TestClient(app)
    window = int(b.setting("grn_edit_window_days", "3"))
    if (window, received_on, edge, outside) != (3, date(2026, 12, 7), date(2026, 12, 10), date(2026, 12, 11)):
        out.find("high", "the eval's Mon-Sat window fixture is no longer three working days from 7 Dec to 10 Dec")
        return out
    out.metrics["receipt correction window"] = f"{received_on} through {edge} ({window} working days); {outside} needs approval"

    def planted() -> str:
        return b.plant_order(
            world, supplier_code="SUP-001", lines=[{"item": "RM-05", "qty": 100, "price": "180.00", "rate": 5}]
        )

    # ---- R6: a reversal inside the window is done at once ----
    b.at(received_on)
    po = planted()
    got = b.receive(client, world, po, [{"line": 1, "qty": 100}])
    if got.status_code != 200:
        out.find("high", f"the receipt was refused: {got.status_code} {got.text[:160]}")
        return out
    gr = got.json()["receipt"]
    usable = b.stock(world).get(("RM-05", "PLT-CKN"), D(0))
    b.at(inside)
    done = client.post(f"/api/receipts/{gr}/reverse", json={"reason": "posted on the wrong order"},
                       headers=b.person(world, "Store"))
    if done.status_code != 200:
        out.find("high", f"a reversal two working days after the receipt answered {done.status_code} {done.text[:200]}")
        return out
    db.expire_all()
    if b.one(world, "select status from goods_receipt where no = :g", g=gr) != "reversed":
        out.find("high", "the receipt is not reversed")
    if D(b.one(world, "select received_qty from po_line where po_no = :p and line_no = 1", p=po)) != 0:
        out.find("high", "the line still counts the reversed goods")
    if b.one(world, "select status from po where no = :p", p=po) not in ("sent", "acknowledged"):
        out.find("high", f"the order is {b.one(world, 'select status from po where no = :p', p=po)}, not back to sent")
    after = b.stock(world).get(("RM-05", "PLT-CKN"), D(0))
    if after != usable - 100:
        out.find("high", f"usable RM-05 went from {usable} to {after}; the 100 must come back out")
    net = D(
        b.one(world, "select coalesce(sum(amount), 0) from budget_actual where po_no = :p", p=po)
    )
    if net != D(0):
        out.find("high", f"the budget still holds {net} for a receipt that was reversed (the +18,000.00 and -18,000.00 must cancel)")
    if b.audit_rows(world, "grn.reverse") < 1:
        out.find("high", "the reversal wrote no audit row")

    # ---- R6b: an invoice on the goods refuses the reversal ----
    b.at(received_on)
    po2 = planted()
    got2 = b.receive(client, world, po2, [{"line": 1, "qty": 100}])
    if got2.status_code == 200:
        inv = b.enter_invoice(
            client, world, supplier_code="SUP-001", number="DCC/2627/0777", on=str(received_on),
            lines=[{"po_no": po2, "po_line_no": 1, "qty": 100, "unit_price": "180.00", "gst_rate": 5}],
        )
        if inv.status_code not in (200, 201):
            out.find("high", f"the invoice on the receipt was refused: {inv.status_code} {inv.text[:160]}")
        b.at(inside)
        refused = client.post(f"/api/receipts/{got2.json()['receipt']}/reverse", json={"reason": "wrong order"},
                              headers=b.person(world, "Store"))
        if refused.status_code != 409:
            out.find("high", f"a receipt covered by an invoice was reversed: {refused.status_code}")
        elif "invoiced" not in refused.text:
            out.find("medium", f"the refusal does not name the invoice: {refused.text[:160]}")

    # ---- R6d: the window on the receipt's own calendar ----
    b.at(received_on)
    po3 = planted()
    got3 = b.receive(client, world, po3, [{"line": 1, "qty": 100}])
    if got3.status_code not in (200, 201):
        out.find("high", f"the third receipt was refused: {got3.status_code}")
        return out
    gr3 = got3.json()["receipt"]
    posted = b.one(world, "select gate_entry_at from goods_receipt where no = :g", g=gr3)
    out.metrics["third receipt posted"] = str(posted)
    if str(posted)[:10] != received_on.isoformat():
        out.find("high", f"the third receipt was posted on {posted}, not the intended {received_on}")
        return out
    b.at(outside)
    from p2p.formulas.calendar import business_today

    out.metrics["business date at late reversal"] = str(business_today())
    if business_today() != outside:
        out.find("high", f"the late reversal ran on {business_today()}, not the intended {outside}")
        return out
    late = client.post(f"/api/receipts/{gr3}/reverse", json={"reason": "found late"},
                       headers=b.person(world, "Store"))
    if late.status_code not in (200, 202) or not late.json().get("proposal_id"):
        out.find(
            "high",
            f"a reversal on {outside} answered {late.status_code} without a proposal: {window} working days from "
            f"{received_on} end on {edge} on a Mon-Sat calendar, so this one waits for a proposal",
        )
    else:
        pid = late.json()["proposal_id"]
        window_end = b.one(world, "select payload->>'window_end' from proposal where id = :i", i=pid)
        if window_end != edge.isoformat():
            out.find("high", f"the reversal proposal ends on {window_end}, the receiving calendar says {edge}")
        refused = client.post(f"/api/admin/proposals/{pid}/approve", json={}, headers=b.person(world, "Store"))
        if refused.status_code != 403:
            out.find("high", f"the proposer approved his own late reversal: {refused.status_code}")
        ok = client.post(f"/api/admin/proposals/{pid}/approve", json={}, headers=b.org_login(world, "U08"))
        if ok.status_code != 200:
            out.find("high", f"the purchase manager could not approve the late reversal: {ok.status_code} {ok.text[:160]}")
    return out
