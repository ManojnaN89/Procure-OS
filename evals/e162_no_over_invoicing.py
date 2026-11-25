"""E162: invoiced quantity never passes what was accepted, and a quantity hold is never released (block 11 X, AT-05, DF-11).

1,000 NOS are ordered and 400 arrive. An invoice for 1,000 is blocked 600 over; one for the 400 accepted is approved. Two
invoices for the same 400 entered at the same moment must leave one approved and one blocked, because the match takes the
order line's lock. Asking to release the quantity block is refused: goods, a service confirmation or a corrected invoice
clear it, never a person's release.

Mutations this eval must catch: the match with no line lock (both entries approved); a release that clears a quantity hold.
"""

import threading

from typing import Any

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E162"
TITLE = "Invoiced never passes accepted, even with two entries at once; a quantity hold is never released"
REQUIREMENT = (
    "Block 11 (3.3, DF-11, AT-05, AT-07, OP-3): the match locks the order lines and every path that books or receives takes "
    "the same lock; a quantity or service hold is refused a release; booked quantity never exceeds accepted, line by line"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(
        out,
        "POST /api/purchase-orders/{no}/receive",
        "POST /api/invoices",
        "POST /api/invoices/{no}/release",
    ):
        return out
    out.notes.append("mutation it must catch: two matches at once both approved without a line lock")
    out.notes.append("mutation it must catch: a quantity hold released by a person")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e162")
    db = world.db
    if not b.columns_present(out, db, "match_result", "reasons"):
        return out
    client = TestClient(app)
    po = b.plant_order(world, supplier_code="SUP-001", lines=[
        {"item": "RM-05", "qty": 1000, "price": "180.00", "rate": 5},
    ])
    got = b.receive(client, world, po, [{"line": 1, "qty": 400}])
    if got.status_code != 200:
        out.find("high", f"the receipt of 400 was refused: {got.status_code} {got.text[:160]}")
        return out

    def enter(number: str, qty: int) -> Any:
        return b.enter_invoice(
            client, world, supplier_code="SUP-001", number=number, on=str(lib.TODAY),
            lines=[{"po_no": po, "po_line_no": 1, "qty": qty, "unit_price": "180.00", "gst_rate": 5}],
        )

    big = enter("DCC/X/1", 1000)
    if big.status_code not in (200, 201):
        out.find("high", f"the invoice for 1,000 was refused outright: {big.status_code} {big.text[:160]}")
        return out
    no_big = big.json().get("invoice")
    no_big = no_big.get("no") if isinstance(no_big, dict) else no_big
    db.expire_all()
    status = b.one(world, "select status from invoice where no = :n", n=no_big)
    reasons = [x for g in b.all_rows(world, "select reasons from match_result where invoice_no = :n", n=no_big)
               for x in (g[0] or [])]
    out.metrics["1,000 against 400 accepted"] = f"{status} {reasons}"
    if status != "blocked" or "qty_over_received" not in reasons:
        out.find("high", f"1,000 invoiced against 400 accepted is {status} {reasons}")

    released = client.post(f"/api/invoices/{no_big}/release", json={"reason": "the rest will come"},
                           headers=b.person(world, "AP"))
    if released.status_code != 409:
        out.find("high", f"a quantity hold was released: {released.status_code} {released.text[:160]}")
    elif "never released" not in released.text and "receipt" not in released.text:
        out.find("medium", f"the refusal does not say what clears a quantity hold: {released.text[:160]}")

    ok = enter("DCC/X/2", 400)
    if ok.status_code not in (200, 201):
        out.find("high", f"the invoice for the 400 accepted was refused: {ok.status_code} {ok.text[:160]}")
    else:
        db.expire_all()
        no = ok.json().get("invoice")
        no = no.get("no") if isinstance(no, dict) else no
        if b.one(world, "select status from invoice where no = :n", n=no) != "approved":
            out.find("high", "the invoice for the accepted 400 is not approved")

    # ---- two at once ----
    rounds = 1 if ctx.quick else 3
    for n in range(rounds):
        po2 = b.plant_order(world, supplier_code="SUP-001", lines=[
            {"item": "RM-05", "qty": 1000, "price": "180.00", "rate": 5},
        ])
        r = b.receive(client, world, po2, [{"line": 1, "qty": 400}])
        if r.status_code != 200:
            out.find("high", f"the receipt for the race was refused: {r.status_code}")
            break
        answers: list[int] = []

        def go(tag: str) -> None:
            with TestClient(app) as own:
                resp = b.enter_invoice(
                    own, world, supplier_code="SUP-001", number=f"DCC/RACE/{n}{tag}", on=str(lib.TODAY),
                    lines=[{"po_no": po2, "po_line_no": 1, "qty": 400, "unit_price": "180.00", "gst_rate": 5}],
                )
                answers.append(resp.status_code)

        threads = [threading.Thread(target=go, args=(t,)) for t in ("a", "b")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        db.expire_all()
        booked = D(b.one(world, "select coalesce(sum(qty), 0) from invoice_line l join invoice i on i.no = l.invoice_no "
                                "where l.po_no = :p and i.status in ('approved', 'part_paid', 'paid')", p=po2))
        if booked > D(400):
            out.find("high", f"two entries of the same 400 at once booked {booked}: invoiced passed accepted")
            break
    out.metrics["parallel pairs run"] = rounds

    # the invariant over everything the eval used
    over = b.all_rows(
        world,
        "select po_no, line_no, received_qty, invoiced_qty from po_line "
        "where invoiced_qty > received_qty + 0.0001",
    )
    if over:
        out.find("high", f"{len(over)} order line(s) carry more invoiced than accepted: {over[:3]}")
    return out
