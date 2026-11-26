"""E147: a counted return after the invoice, and the recovery claim it raises (block 9 R5, D-21).

Order B (SUP-002, Gujarat): RM-06 500 at 38.00, IGST 18%. Everything is received and accepted; the supplier's invoice for
500 (22,420.00) is booked and approved; the store then holds 20 usable units blocked and returns them, and the buyer says
no replacement. The claim can only be for what was invoiced beyond what remains received: min(20, 500 - 480) = 20, worth
20 x 38.00 = 760.00 plus IGST 136.80 = 896.80. The second order's invoice is for 490 only, so its claim is 10 units:
380.00 + 68.40 = 448.40.

Mutations this eval must catch: a claim for the full returned quantity when less was invoiced; CGST and SGST used for an
inter-state supplier (the order's own tax heads decide).
"""

from typing import Any

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E147"
TITLE = "A return after acceptance raises a recovery claim for exactly what was invoiced beyond what remains"
REQUIREMENT = (
    "Block 9 (4.3, D-21, OP-10): a counted return with no replacement claims min(returned, invoiced less received) at the "
    "order's price and tax heads, names the invoices that counted it, and never claims goods that were not counted"
)


def claim_for(returned: int, invoiced: int, received_before: int, price: str = "38.00", rate: int = 18) -> dict:
    qty = max(min(returned, invoiced - (received_before - returned)), 0)
    taxable = b.paise(D(qty) * D(price))
    igst = b.paise(taxable * D(rate) / 100)
    return {"qty": D(qty), "taxable": taxable, "igst": igst, "total": taxable + igst}


def run(ctx) -> Outcome:
    out = Outcome(True)
    main = claim_for(20, 500, 500)
    variant = claim_for(20, 490, 500)
    out.metrics["claim (500 invoiced)"] = f"{main['qty']} units, {main['taxable']} + IGST {main['igst']} = {main['total']}"
    out.metrics["claim (490 invoiced)"] = f"{variant['qty']} units, {variant['taxable']} + IGST {variant['igst']} = {variant['total']}"
    if (main["total"], variant["total"]) != (D("896.80"), D("448.40")):
        out.find("high", "this eval's own claim arithmetic does not give the spec's figures")
        return out
    if not b.interface(
        out,
        "POST /api/purchase-orders/{no}/receive",
        "POST /api/invoices",
        "POST /api/inventory/holds",
        "POST /api/returns",
        "POST /api/returns/{no}/dispatch",
        "POST /api/returns/{no}/outcome",
        "GET /api/recovery-claims",
    ):
        return out
    out.notes.append("mutation it must catch: the claim is raised for the whole returned quantity")
    out.notes.append("mutation it must catch: an inter-state supplier's claim carries CGST and SGST")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e147")
    db = world.db
    if not b.columns_present(out, db, "recovery_claim", "no", "qty", "igst", "debit_note_no"):
        return out
    client = TestClient(app)
    quality = b.ensure_org_user(world, "U11", "Swati Patil", "Quality")
    b.ensure_role(world, "Quality", "grn.inspect", "stock.view")

    def story(invoiced: int, tag: str) -> Any:
        po = b.plant_order(
            world, supplier_code="SUP-002", lines=[{"item": "RM-06", "qty": 500, "price": "38.00", "rate": 18}]
        )
        got = b.receive(client, world, po, [{"line": 1, "qty": 500}])
        if got.status_code != 200:
            out.find("high", f"the receipt of 500 was refused: {got.status_code} {got.text[:150]}")
            return None
        gr = got.json()["receipt"]
        ins = b.inspect(client, world, gr, [{"line": 1, "qty": 500}], headers=quality)
        if ins.status_code != 200:
            out.find("high", f"the inspection was refused: {ins.status_code} {ins.text[:150]}")
            return None
        inv = b.enter_invoice(
            client,
            world,
            supplier_code="SUP-002",
            number=f"GJB/2627/{tag}",
            on=str(lib.TODAY),
            lines=[{"po_no": po, "po_line_no": 1, "qty": invoiced, "unit_price": "38.00", "gst_rate": 18,
                    "taxable": str(b.paise(D(invoiced) * D("38.00"))),
                    "igst": str(b.paise(D(invoiced) * D("38.00") * D(18) / 100))}],
        )
        if inv.status_code not in (200, 201):
            out.find("high", f"the invoice was refused: {inv.status_code} {inv.text[:200]}")
            return None
        held = client.post(
            "/api/inventory/holds",
            json={"item_code": "RM-06", "location": "PLT-CKN", "qty": "20", "quality": "blocked",
                  "reason": "noisy after fitting"},
            headers=b.person(world, "Store"),
        )
        if held.status_code not in (200, 201):
            out.find("high", f"holding 20 accepted units blocked was refused: {held.status_code} {held.text[:200]}")
            return None
        hold = b.hold_id(world, item="RM-06", quality="blocked")  # a manual hold has no receipt of its own
        if hold is None:
            out.find("high", "the hold the store made has no row")
            return None
        made = client.post(
            "/api/returns",
            json={"reason": "unusable", "lines": [{"hold_id": hold, "qty": "20", "gr_no": gr, "po_line_no": 1}]},
            headers=b.person(world, "Store"),
        )
        if made.status_code not in (200, 201):
            out.find("high", f"the return of accepted goods was refused: {made.status_code} {made.text[:200]}")
            return None
        rtn = made.json()["return_no"]
        sent = client.post(
            f"/api/returns/{rtn}/dispatch",
            json={"challan": "RDC-22", "vehicle": "MH 14 XX 0000"},
            headers=b.person(world, "Store"),
        )
        if sent.status_code != 200:
            out.find("high", f"the return {rtn} could not be dispatched: {sent.status_code} {sent.text[:200]}")
            return None
        out_ = client.post(f"/api/returns/{rtn}/outcome", json={"lines": {"1": "no_replacement"}},
                           headers=b.person(world, "Buyer"))
        if out_.status_code != 200:
            out.find("high", f"the buyer could not decline the replacement: {out_.status_code} {out_.text[:200]}")
            return None
        db.expire_all()
        received = D(b.one(world, "select received_qty from po_line where po_no = :p and line_no = 1", p=po))
        if received != D(500 - 20):
            out.find("high", f"after the counted return the line has counted {received}, not 480")
        return po

    po = story(500, "0451")
    if po is None:
        return out
    claims = b.all_rows(
        world, "select no, qty, taxable, cgst, sgst, igst, total, status, invoices from recovery_claim where po_no = :p",
        p=po,
    )
    if len(claims) != 1:
        out.find("high", f"{len(claims)} claim(s) on an order with one counted return of 20 and no replacement")
    else:
        no, qty, taxable, cgst, sgst, igst, total, status, invoices = claims[0]
        got = (D(qty), D(taxable), D(cgst), D(sgst), D(igst), D(total), status)
        want = (main["qty"], main["taxable"], D(0), D(0), main["igst"], main["total"], "open")
        out.metrics["claim raised"] = f"{no} {got}"
        if got != want:
            out.find("high", f"the claim is {got}; the oracle says {want}")
        if not invoices:
            out.find("high", "the claim names no invoice, so nothing says what was invoiced beyond the delivery")
        note = b.one(world, "select debit_note_no from recovery_claim where no = :n", n=no)
        if not note:
            out.notes.append("no debit note yet: block 9 raises the claim only, block 12's note comes later (E175)")
        if b.audit_rows(world, "claim.raise") < 1:
            out.find("high", "raising a claim wrote no audit row")
    listed = client.get("/api/recovery-claims", headers=b.person(world, "AP"))
    if listed.status_code != 200:
        out.find("high", f"the claims list answered {listed.status_code}")
    elif not any(c.get("po_no") == po for c in listed.json()):
        out.find("high", "the claim is not on the claims list")

    # ---- the variant: an invoice for 490 only leaves 10 to claim ----
    po_b = story(490, "0452")
    if po_b is None:
        return out
    claims_b = b.all_rows(world, "select qty, total from recovery_claim where po_no = :p", p=po_b)
    if len(claims_b) != 1:
        out.find("high", f"{len(claims_b)} claim(s) where the invoice was for 490 of the 500 received")
    elif (D(claims_b[0][0]), D(claims_b[0][1])) != (variant["qty"], variant["total"]):
        out.find(
            "high",
            f"the claim is {D(claims_b[0][0])} units / {D(claims_b[0][1])}; the invoice covers all but 10, so "
            f"{variant['qty']} / {variant['total']} is due",
        )
    return out
