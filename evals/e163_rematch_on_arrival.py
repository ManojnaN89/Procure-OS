"""E163: a quantity hold is matched again when the goods arrive (block 11 11.4, task 3.5, E scenario).

120 NOS of RM-03 are accepted and 190 invoiced: the invoice is held 70 over. When 80 more are accepted, the receipt's
response must name the invoice it matched again, and the invoice must be approved - never more than what is accepted.

Mutations this eval must catch: an arrival that re-matches nothing; a re-match that approves beyond what was accepted.
"""

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E163"
TITLE = "A quantity hold is matched again by itself when the goods arrive"
REQUIREMENT = (
    "Block 11 (3.5, 11.4, OP-6): every path that raises a line's accepted quantity re-matches the invoices blocked on it, "
    "oldest received first, names them in its own response, and never approves beyond the accepted quantity"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(out, "POST /api/purchase-orders/{no}/receive", "POST /api/invoices"):
        return out
    out.notes.append("mutation it must catch: no re-match after a receipt")
    out.notes.append("mutation it must catch: a re-match that approves more than was accepted")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e163")
    db = world.db
    if not b.columns_present(out, db, "match_result", "reasons"):
        return out
    client = TestClient(app)
    po = b.plant_order(world, supplier_code="SUP-001", lines=[
        {"item": "RM-03", "qty": 200, "price": "220.00", "rate": 5},
    ])
    first = b.receive(client, world, po, [{"line": 1, "qty": 120}])
    if first.status_code != 200:
        out.find("high", f"the first receipt was refused: {first.status_code} {first.text[:160]}")
        return out
    held = b.enter_invoice(
        client, world, supplier_code="SUP-001", number="DCC/2612/0308", on=str(lib.TODAY),
        lines=[{"po_no": po, "po_line_no": 1, "qty": 190, "unit_price": "220.00", "gst_rate": 5}],
    )
    if held.status_code not in (200, 201):
        out.find("high", f"the invoice for 190 was refused outright: {held.status_code} {held.text[:160]}")
        return out
    no = held.json().get("invoice")
    no = no.get("no") if isinstance(no, dict) else no
    db.expire_all()
    status = b.one(world, "select status from invoice where no = :n", n=no)
    reasons = [x for g in b.all_rows(world, "select reasons from match_result where invoice_no = :n", n=no) for x in (g[0] or [])]
    if status != "blocked" or "qty_over_received" not in reasons:
        out.find("high", f"190 invoiced against 120 accepted is {status} {reasons}")
        return out
    released = client.post(f"/api/invoices/{no}/release", json={"reason": "more is on the way"},
                           headers=b.person(world, "Finance"))
    if released.status_code != 409:
        out.find("high", f"the quantity hold was released before the goods: {released.status_code}")

    second = b.receive(client, world, po, [{"line": 1, "qty": 80}])
    if second.status_code != 200:
        out.find("high", f"the second receipt was refused: {second.status_code} {second.text[:160]}")
        return out
    rematched = second.json().get("rematched") or []
    out.metrics["rematched by the receipt"] = rematched
    if no not in rematched:
        out.find("high", f"the receipt re-matched {rematched}; {no} was held on that line")
    db.expire_all()
    status = b.one(world, "select status from invoice where no = :n", n=no)
    if status != "approved":
        out.find("high", f"after the 80 arrived the invoice is {status}, not approved")
    line = b.all_rows(world, "select received_qty, invoiced_qty from po_line where po_no = :p and line_no = 1", p=po)[0]
    out.metrics["line after the re-match"] = str(line)
    if D(line[1]) > D(line[0]):
        out.find("high", f"the re-match approved {line[1]} invoiced against {line[0]} accepted")

    # a price block is not re-matched by an arrival
    po2 = b.plant_order(world, supplier_code="SUP-001", lines=[
        {"item": "RM-03", "qty": 200, "price": "220.00", "rate": 5},
    ])
    b.receive(client, world, po2, [{"line": 1, "qty": 10}])
    pricey = b.enter_invoice(
        client, world, supplier_code="SUP-001", number="DCC/2612/0399", on=str(lib.TODAY),
        lines=[{"po_no": po2, "po_line_no": 1, "qty": 10, "unit_price": "270.00", "gst_rate": 5}],
    )
    if pricey.status_code in (200, 201):
        no_p = pricey.json().get("invoice")
        no_p = no_p.get("no") if isinstance(no_p, dict) else no_p
        more = b.receive(client, world, po2, [{"line": 1, "qty": 190}])
        if more.status_code == 200 and no_p in (more.json().get("rematched") or []):
            out.find("high", "a price-blocked invoice was matched again by the goods arriving")
    return out
