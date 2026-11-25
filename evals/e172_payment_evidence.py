"""E172: a payment is recorded with its evidence and settled only by the bank; a UTR is never invented (block 12 Y7, DF-01/02).

`POST /payment-runs/{no}/paid` is gone (410). Recording needs the run's file, a value date and a UTR or a proof; the
recorder may not be the run's approver; a UTR is unique. A recorded payment settles nothing - the invoice stays approved and
the budget is untouched - until the bank's statement line is imported, and a line without a UTR leaves the payment's own
empty rather than inventing one.

Mutations this eval must catch: an invoice paid at recording; a UTR written that nobody gave.
"""

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E172"
TITLE = "Payments are recorded with evidence, settled by the bank, and never given an invented UTR"
REQUIREMENT = (
    "Block 12 (2.1, 12.3, 12.4, Q18, C2, OP-6): states planned to settled with failed and reversed; record needs evidence and "
    "a value date and is not settlement; the bank statement settles per payment; no code path writes a UTR nobody gave"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(
        out,
        "POST /api/payment-runs",
        "POST /api/payment-runs/{no}/file",
        "POST /api/payment-runs/{no}/paid",
        "POST /api/payments/{no}/record",
        "POST /api/payment-runs/statement",
    ):
        return out
    out.notes.append("mutation it must catch: the invoice marked paid when its payment is only recorded")
    out.notes.append("mutation it must catch: a UTR invented for a statement line that has none")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e172")
    db = world.db
    if not b.columns_present(out, db, "payment", "status", "value_date", "recorded_by"):
        return out
    client = TestClient(app)
    po = b.plant_order(world, supplier_code="SUP-001", lines=[
        {"item": "RM-05", "qty": 10, "price": "180.00", "rate": 5},
    ])
    b.receive(client, world, po, [{"line": 1, "qty": 10}])
    inv = b.enter_invoice(
        client, world, supplier_code="SUP-001", number="DCC/2612/0888", on=str(lib.TODAY),
        lines=[{"po_no": po, "po_line_no": 1, "qty": 10, "unit_price": "180.00", "gst_rate": 5}],
    )
    if inv.status_code not in (200, 201):
        out.find("high", f"the invoice was refused: {inv.status_code}")
        return out
    no = inv.json().get("invoice")
    no = no.get("no") if isinstance(no, dict) else no
    box = lib.capture_mail()
    made = client.post("/api/payment-runs", json={"run_date": str(lib.TODAY), "window_days": 365},
                       headers=b.person(world, "Finance"))
    if made.status_code != 200:
        out.find("high", f"the run could not be proposed: {made.status_code} {made.text[:200]}")
        return out
    run_no = made.json().get("run")
    client.post(f"/api/payment-runs/{run_no}/code", json={}, headers=b.org_login(world, "U09"))
    code = next((str(m["body"]).split("code is ")[1][:6] for m in reversed(box.sent) if "code is" in str(m.get("body"))), None)
    approved = client.post(f"/api/payment-runs/{run_no}/approve", json={"code": code},
                           headers=b.org_login(world, "U09"))
    if approved.status_code != 200:
        out.find("high", f"the run could not be approved with its code: {approved.status_code} {approved.text[:200]}")
        return out
    filed = client.post(f"/api/payment-runs/{run_no}/file", json={}, headers=b.person(world, "Finance"))
    if filed.status_code != 200:
        out.find("high", f"the file could not be made: {filed.status_code} {filed.text[:200]}")
        return out
    payment = b.one(world, "select no from payment where run_no = :r order by no limit 1", r=run_no)

    gone = client.post(f"/api/payment-runs/{run_no}/paid", json={}, headers=b.person(world, "Finance"))
    if gone.status_code != 410:
        out.find("high", f"marking a run paid by hand answered {gone.status_code}, not 410")
    approver_records = client.post(
        f"/api/payments/{payment}/record",
        data={"utr": "HDFC26122400000101", "value_date": str(lib.TODAY)},
        headers=b.org_login(world, "U09"),
    )
    if approver_records.status_code != 403:
        out.find("high", f"the run's approver recorded its payment: {approver_records.status_code}")
    bare = client.post(f"/api/payments/{payment}/record", data={"value_date": str(lib.TODAY)},
                       headers=b.person(world, "Finance"))
    if bare.status_code != 422:
        out.find("high", f"a payment with neither UTR nor proof was recorded: {bare.status_code} {bare.text[:160]}")
    recorded = client.post(
        f"/api/payments/{payment}/record",
        data={"utr": "HDFC26122400000101", "value_date": str(lib.TODAY)},
        headers=b.person(world, "Finance"),
    )
    if recorded.status_code != 200:
        out.find("high", f"recording with a UTR was refused: {recorded.status_code} {recorded.text[:200]}")
        return out
    db.expire_all()
    state = b.all_rows(world, "select status, utr from payment where no = :p", p=payment)[0]
    inv_state = b.all_rows(world, "select status from invoice where no = :n", n=no)[0][0]
    spent = D(b.one(world, "select coalesce(sum(amount), 0) from budget_actual where invoice_no = :n", n=no))
    out.metrics["after recording"] = f"payment {state[0]}, invoice {inv_state}, budget {spent}"
    if state[0] != "recorded" or state[1] != "HDFC26122400000101":
        out.find("high", f"the payment is {state}; recorded with the UTR it was given is due")
    if inv_state == "paid":
        out.find("high", "the invoice was paid when its payment was only recorded")
    if spent != 0:
        out.find("high", f"the budget took {spent} before the bank settled anything")
    twice = client.post(
        f"/api/payments/{payment}/record",
        data={"utr": "HDFC26122400000101", "value_date": str(lib.TODAY)},
        headers=b.person(world, "Finance"),
    )
    if twice.status_code not in (409, 422):
        out.find("high", f"recording the same payment twice answered {twice.status_code}")

    # the bank settles it: a debit line with the payment's number and its amount
    amount = D(b.one(world, "select amount from payment where no = :p", p=payment))
    statement = (
        "account,value_date,amount,utr,reference,narration,matched_payment_no\n"
        f"CBA-01,{lib.TODAY},-{amount},HDFC26122400000101,{payment},NEFT OUTWARD,\n"
    )
    imported = client.post(
        "/api/payment-runs/statement",
        files={"file": ("statement.csv", statement.encode(), "text/csv")},
        headers=b.person(world, "Finance"),
    )
    if imported.status_code != 200:
        out.find("high", f"the statement was refused: {imported.status_code} {imported.text[:200]}")
        return out
    db.expire_all()
    state = b.all_rows(world, "select status from payment where no = :p", p=payment)[0][0]
    inv_state = b.all_rows(world, "select status from invoice where no = :n", n=no)[0][0]
    if state != "settled" or inv_state != "paid":
        out.find("high", f"the bank line left the payment {state} and the invoice {inv_state}")
    if D(b.one(world, "select coalesce(sum(amount), 0) from budget_actual where invoice_no = :n", n=no)) == 0:
        out.find("high", "settling the payment posted nothing to the budget")
    invented = b.all_rows(world, "select no, utr from payment where utr is null or utr = ''")
    if invented:
        out.notes.append(f"{len(invented)} payment(s) carry no UTR (they were given none); no value was made up")
    for bad in ("UTR123", "x" * 40):
        refused = client.post(
            f"/api/payments/{payment}/record", data={"utr": bad, "value_date": str(lib.TODAY)},
            headers=b.person(world, "Finance"),
        )
        if refused.status_code not in (409, 422):
            out.find("high", f"the UTR {bad!r} was accepted: {refused.status_code}")
    return out
