"""E150: receipts from the ERP carry their own keys and move no stock (block 9 R8, task 4.5 / D-20, OP-17, OP-18).

Order F: SUP-001 RM-02 100 NOS at 480.00, 18%, so the room is 102. The ERP's file has four rows: 60 and 50 on the one
line (the second leaves 8 more than the room), one row for an order that does not exist, and 40 (which fills the line).
A second import must load nothing; a changed quantity must be reported and not applied; a `reverses` row must undo the
receipt it names. Stock stays where it is, because the ERP's stock comes through `import stock` (OP-17).

Mutations this eval must catch: a second import loading the same rows again; an ERP receipt moving stock as well.
"""

from typing import Any

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E150"
TITLE = "ERP receipts load by their keys, skip what was loaded, and never move stock"
REQUIREMENT = (
    "Block 9 (4.5, D-20, OP-17, OP-18): a goods_receipt file loads row by row with the room checked, duplicates skipped, "
    "changes reported and not applied, a reverses row undoing its receipt; stock is never moved and the order, order "
    "status and budget follow as for any receipt"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    rate, price, ordered = D(18), D("480.00"), D(100)
    room = b.units(ordered * (100 + b.tolerance("receipt_over_pct", "RAW")) / 100)
    out.metrics["room"] = str(room)
    if not b.interface(out, "POST /api/receiving/import"):
        return out
    out.notes.append("mutation it must catch: a second import of the same rows loads them again")
    out.notes.append("mutation it must catch: an ERP receipt also moves stock (double count with `import stock`)")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e150")
    db = world.db
    if not b.columns_present(out, db, "goods_receipt", "external_ref", "source"):
        return out
    client = TestClient(app)
    po = b.plant_order(
        world, supplier_code="SUP-001", lines=[{"item": "RM-02", "qty": 100, "price": "480.00", "rate": 18}]
    )
    header = "erp_receipt_no,erp_line,po_no,po_line_no,received_on,qty_received,qty_rejected,reject_reason,challan,received_by,serials,reverses\n"
    rows = [
        f"ERP-GR-7001,1,{po},1,2026-12-07,60,0,,DC/7001,Ramesh,,",
        f"ERP-GR-7002,1,{po},1,2026-12-07,50,0,,DC/7002,Ramesh,,",
        "ERP-GR-7003,1,EV-NO-SUCH-ORDER,1,2026-12-07,5,0,,DC/7003,Ramesh,,",
        f"ERP-GR-7004,1,{po},1,2026-12-07,40,0,,DC/7004,Ramesh,,",
    ]
    stock_before = b.stock(world).get(("RM-02", "PLT-CKN"), D(0))

    def upload(text: str, dry: bool = False) -> Any:
        return client.post(
            "/api/receiving/import",
            files={"file": ("erp_receipts.csv", text.encode(), "text/csv")},
            data={"dry_run": "true" if dry else "false"},
            headers=b.person(world, "Store"),
        )

    dry = upload(header + "\n".join(rows), dry=True)
    if dry.status_code != 200:
        out.find("high", f"the dry run was refused: {dry.status_code} {dry.text[:200]}")
    elif D(b.one(world, "select count(*) from goods_receipt where source = 'erp'")) != 0:
        out.find("high", "the dry run wrote a receipt")

    first = upload(header + "\n".join(rows))
    if first.status_code not in (200, 201):
        out.find("high", f"the ERP import was refused: {first.status_code} {first.text[:300]}")
        return out
    done = first.json()
    out.metrics["first import"] = {k: done.get(k) for k in ("loaded", "already", "left_out")}
    if int(done.get("loaded", 0)) != 2:
        out.find("high", f"the first import loaded {done.get('loaded')} rows; 7001 and 7004 fit, 7002 is above the room and 7003 has no order")
    reasons = " ".join(str(x.get("reason", "")) for x in done.get("left_out", []))
    if "at most" not in reasons.lower():  # the receipt limit of 15 Dec words it "At most N can be received"
        out.find("high", f"the row above the room was not left out for that reason: {done.get('left_out')}")
    left = b.units(room - 60)  # 7001 took 60 of the room before 7002 was judged
    if str(left) not in reasons.replace(",", ""):
        out.find("medium", f"the refusal does not name the {left} that may still be received: {reasons}")
    db.expire_all()
    if D(b.one(world, "select received_qty from po_line where po_no = :p and line_no = 1", p=po)) != D(100):
        out.find("high", "60 and 40 accepted did not make 100 on the line")
    if b.stock(world).get(("RM-02", "PLT-CKN"), D(0)) != stock_before:
        out.find("high", "the ERP receipt moved stock: its stock comes through `import stock`")
    spent = D(b.one(world, "select coalesce(sum(amount), 0) from budget_actual where po_no = :p and source = 'receipt'", p=po))
    if spent != b.paise(100 * price):
        out.find("high", f"the budget holds {spent}; 100 at 480.00 is {b.paise(100 * price)}")

    again = upload(header + "\n".join(rows))
    if again.status_code != 200:
        out.find("high", f"the second import was refused: {again.status_code}")
    else:
        body = again.json()
        if int(body.get("loaded", 0)) != 0 or int(body.get("already", 0)) != 2:
            out.find("high", f"the second import loaded {body.get('loaded')} and saw {body.get('already')} already: nothing new fits")
    changed = upload(
        header + f"ERP-GR-7001,1,{po},1,2026-12-07,55,0,,DC/7001,Ramesh,,\n"
    )
    if changed.status_code == 200:
        report = changed.json()
        if not report.get("changed"):
            out.find("high", "a row sent again with another quantity was not reported as changed")
        else:
            text = " ".join(str(c) for c in report["changed"])
            if "60" not in text or "55" not in text:
                out.find("medium", f"the change report does not name both values: {text[:160]}")
        if D(b.one(world, "select received_qty from po_line where po_no = :p and line_no = 1", p=po)) != D(100):
            out.find("high", "the changed row was applied (nothing may change on a re-sent row)")

    reversed_row = upload(header + f"ERP-GR-7005,1,{po},1,2026-12-08,0,0,,,Ramesh,,ERP-GR-7004\n")
    if reversed_row.status_code != 200:
        out.find("high", f"the reverses row was refused outright: {reversed_row.status_code} {reversed_row.text[:200]}")
    else:
        db.expire_all()
        got = D(b.one(world, "select received_qty from po_line where po_no = :p and line_no = 1", p=po))
        if got != D(60):
            out.find("high", f"after the reverses row the line counts {got}, not the 60 of the row that was not reversed")
        state = b.one(world, "select status from goods_receipt where external_ref = 'ERP-GR-7004'")
        if state != "reversed":
            out.find("high", f"the receipt of ERP-GR-7004 is {state}, not reversed")
    if b.audit_rows(world, "erp_receipt.import") < 1:
        out.find("high", "the ERP import wrote no audit row")
    return out
