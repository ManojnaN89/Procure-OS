"""E145: only someone other than the receiver decides an inspection (block 9 R3, R3b, task 3.8 / DF-35).

Order B of the block 9 spec: SUP-002 (Gujarat) RM-06 500 NOS at 38.00, IGST 18%. The store receives 515 on 9 Dec; every
unit waits in quarantine because RM-06 needs inspection. The receiver may not inspect it (409, the spec's words), the buyer
holds no `grn.inspect` (403), and the Quality person accepts 512 and rejects 3. The room (510) and the split are this
eval's own arithmetic from the dataset's tolerance and the order's figures; the category flag is tested on PKG.

Mutations this eval must catch: the receiver inspecting what he received; the category's `inspection_required` ignored.
"""

from typing import Any

import blocks913 as b
from sqlalchemy import text
import lib
from lib import D, Outcome

ID = "E145"
TITLE = "Someone other than the receiver decides the inspection; the category flag counts"
REQUIREMENT = (
    "Block 9 (3.8, DF-35, OP-3): an item or its category may need inspection; the person who received the goods can never "
    "inspect them, nor the order's buyer, approver or requester; the accepted, excess and blocked split follows the room"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    ordered, price, rate = D(500), D("38.00"), D(18)
    pct = b.tolerance("receipt_over_pct", "RAW")
    room = b.units(ordered * (100 + pct) / 100)
    accepted, excess = room, D("2")
    out.metrics["room / counted / excess / blocked"] = f"{room} / {accepted} / {excess} / 3"
    if not b.interface(
        out,
        "POST /api/purchase-orders/{no}/receive",
        "POST /api/receipts/{no}/inspect",
        "GET /api/receipts/{no}",
    ):
        return out
    out.notes.append("mutation it must catch: the person who received the goods may also inspect them")
    out.notes.append("mutation it must catch: the category's inspection flag is ignored (only the item's is read)")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e145")
    db = world.db
    if not b.columns_present(out, db, "goods_receipt", "inspected_by", "inspected_at"):
        return out
    client = TestClient(app)
    quality = b.ensure_org_user(world, "U11", "Swati Patil", "Quality")
    b.ensure_role(world, "Quality", "grn.inspect", "stock.view")

    usable_before = b.stock(world, "quarantine").get(("RM-06", "PLT-CKN"), D(0))
    po = b.plant_order(
        world, supplier_code="SUP-002", lines=[{"item": "RM-06", "qty": 500, "price": "38.00", "rate": 18}]
    )
    got = b.receive(client, world, po, [{"line": 1, "qty": 515}])
    if got.status_code != 200:
        out.find("high", f"515 against an order of 500 was refused; goods above the room wait for the inspection: {got.status_code} {got.text[:200]}")
        return out
    body = got.json()
    gr = body.get("receipt")
    if 1 not in (body.get("pending_inspection") or []):
        out.find("high", f"the inspection item did not wait for an inspection: {body.get('pending_inspection')}")
    if b.stock(world, "quarantine").get(("RM-06", "PLT-CKN"), D(0)) - usable_before != D(515):
        out.find("high", "the received units did not all go to quarantine before the inspection")

    refused = b.inspect(client, world, gr, [{"line": 1, "qty": 515}], headers=b.person(world, "Store"))
    if refused.status_code != 409:
        out.find("high", f"the receiver inspected his own receipt: {refused.status_code} {refused.text[:160]}")
    elif "cannot also inspect" not in refused.text:
        out.find("medium", f"the refusal does not say why: {refused.text[:160]}")
    buyer = b.inspect(client, world, gr, [{"line": 1, "qty": 515}], headers=b.person(world, "Buyer"))
    if buyer.status_code != 403:
        out.find("high", f"a person without `grn.inspect` inspected: {buyer.status_code}")

    done = b.inspect(client, world, gr, [{"line": 1, "qty": 512, "rejected": 3, "reason": "rough running"}], headers=quality)
    if done.status_code != 200:
        out.find("high", f"the Quality person could not inspect: {done.status_code} {done.text[:200]}")
        return out
    db.expire_all()
    received = D(b.one(world, "select received_qty from po_line where po_no = :p and line_no = 1", p=po))
    inspected = b.one(world, "select inspected_by from goods_receipt where no = :g", g=gr)
    if received != accepted:
        out.find("high", f"the line counted {received}; the room is {accepted} (515 good, 510 may be counted)")
    if inspected != "U11":
        out.find("high", f"the receipt records inspector {inspected}, not U11")
    if D(done.json().get("excess", {}).get("1", 0)) != excess:
        out.find("high", f"the inspection names excess {done.json().get('excess')}; 512 accepted leave 2 above the room")
    quarantine = b.stock(world, "quarantine").get(("RM-06", "PLT-CKN"), D(0)) - usable_before
    blocked = b.stock(world, "blocked").get(("RM-06", "PLT-CKN"), D(0))
    if quarantine != excess:
        out.find("high", f"{quarantine} is quarantined; only the {excess} above the room stay there")
    if blocked < 3:
        out.find("high", f"{blocked} is blocked; the 3 rejected units belong there")
    spent = D(b.one(world, "select coalesce(sum(amount), 0) from budget_actual where po_no = :p and source = 'receipt'", p=po))
    if spent != b.paise(accepted * price):
        out.find("high", f"the budget took {spent}; the counted goods at the order price are {b.paise(accepted * price)}")

    # ---- R3b: the category's flag, on an item whose own flag is false ----
    if b.item("PK-01")["inspection_required"] == "true":
        out.find("medium", "PK-01 already needs inspection: the category test cannot show the flag is read")
    else:
        db.execute(text("update item_category set inspection_required = true where code = 'PKG'"))
        db.commit()
        po_c = b.plant_order(
            world, supplier_code="SUP-004", lines=[{"item": "PK-01", "qty": 10, "price": "43.65", "rate": 5}]
        )
        got_c = b.receive(client, world, po_c, [{"line": 1, "qty": 10}])
        if got_c.status_code != 200 or 1 not in (got_c.json().get("pending_inspection") or []):
            out.find(
                "high",
                f"the category's inspection flag was ignored: {got_c.status_code} {got_c.text[:160]}",
            )
    return out
