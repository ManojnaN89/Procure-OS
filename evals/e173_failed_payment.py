"""E173: a payment the bank returns reopens the invoice, and a reversed one undoes its settlement (block 12 Y8, AT-12).

A credit line on the statement is never applied by itself: it is listed as "may be the bank returning <payment>". Marking
the payment failed puts its invoices back to approved and due again, with a return notice and a task; the next run pays the
same amounts. Reversing a settled payment undoes its settlement: the invoice is approved again and a negative budget row
takes back what was posted.

Mutations this eval must catch: a failure that leaves the invoice paid; a credit line applied with no person's act.
"""

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E173"
TITLE = "A failed or reversed payment reopens its invoices and undoes its settlement"
REQUIREMENT = (
    "Block 12 (12.4.3-12.4.5, Q18, AT-12, OP-7): a credit statement line is only a suggestion; failed puts the invoices "
    "back to approved with in_run cleared and a task, and the next run pays again; reversed undoes the settlement's postings"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(
        out,
        "POST /api/payment-runs",
        "POST /api/payment-runs/{no}/file",
        "POST /api/payments/{no}/failed",
        "POST /api/payment-runs/statement",
    ):
        return out
    out.notes.append("mutation it must catch: a returned payment leaves its invoice paid")
    out.notes.append("mutation it must catch: a credit line applied to a payment with no person's act")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e173")
    db = world.db
    if not b.columns_present(out, db, "payment", "status", "fail_reason"):
        return out
    client = TestClient(app)
    po = b.plant_order(world, supplier_code="SUP-003", lines=[
        {"item": "RM-09", "qty": 100, "price": "85.00", "rate": 18},
    ])
    b.receive(client, world, po, [{"line": 1, "qty": 100}])
    inv = b.enter_invoice(
        client, world, supplier_code="SUP-003", number="SWAE/2627/0091", on=str(lib.TODAY),
        lines=[{"po_no": po, "po_line_no": 1, "qty": 100, "unit_price": "85.00", "gst_rate": 18}],
    )
    if inv.status_code not in (200, 201):
        out.find("high", f"the invoice was refused: {inv.status_code} {inv.text[:160]}")
        return out
    no = inv.json().get("invoice")
    no = no.get("no") if isinstance(no, dict) else no
    box = lib.capture_mail()
    made = client.post("/api/payment-runs", json={"run_date": str(lib.TODAY), "window_days": 365},
                       headers=b.person(world, "Finance"))
    if made.status_code != 200:
        out.find("high", f"the run could not be proposed: {made.status_code}")
        return out
    run_no = made.json().get("run")
    client.post(f"/api/payment-runs/{run_no}/code", json={}, headers=b.org_login(world, "U09"))
    code = next((str(m["body"]).split("code is ")[1][:6] for m in reversed(box.sent) if "code is" in str(m.get("body"))), None)
    client.post(f"/api/payment-runs/{run_no}/approve", json={"code": code}, headers=b.org_login(world, "U09"))
    client.post(f"/api/payment-runs/{run_no}/file", json={}, headers=b.person(world, "Finance"))
    payment = b.one(world, "select no from payment where run_no = :r order by no limit 1", r=run_no)
    amount = D(b.one(world, "select amount from payment where no = :p", p=payment))

    statement = (
        "account,value_date,amount,utr,reference,narration,matched_payment_no\n"
        f"CBA-01,{lib.TODAY},-{amount},HDFC26122400000177,{payment},NEFT OUTWARD,\n"
    )
    client.post("/api/payment-runs/statement", files={"file": ("s.csv", statement.encode(), "text/csv")},
                headers=b.person(world, "Finance"))
    db.expire_all()
    if b.one(world, "select status from invoice where no = :n", n=no) != "paid":
        out.find("high", "the invoice is not paid after the bank line settled its payment")
        return out
    posted = D(b.one(world, "select coalesce(sum(amount), 0) from budget_actual where invoice_no = :n", n=no))

    credit = (
        "account,value_date,amount,utr,reference,narration,matched_payment_no\n"
        f"CBA-01,{lib.TODAY},{amount},,{payment},NEFT RTN PAY- BENEFICIARY A/C CLOSED,\n"
    )
    imported = client.post("/api/payment-runs/statement", files={"file": ("credit.csv", credit.encode(), "text/csv")},
                           headers=b.person(world, "Finance"))
    if imported.status_code == 200:
        returns = imported.json().get("returns") or []
        if not returns:
            out.find("high", f"a credit line naming a payment of ours was not listed for a person: {imported.json()}")
    db.expire_all()
    if b.one(world, "select status from payment where no = :p", p=payment) != "settled":
        out.find("high", "the credit line changed the payment with no person's act")

    line_id = b.one(world, "select id from bank_statement_line where direction = 'credit' order by id desc limit 1")
    failed = client.post(
        f"/api/payments/{payment}/failed",
        data={"reason": "beneficiary account closed", "value_date": str(lib.TODAY), "bank_line_id": str(line_id)},
        headers=b.person(world, "Finance"),
    )
    if failed.status_code != 200:
        out.find("high", f"the payment could not be marked failed: {failed.status_code} {failed.text[:200]}")
        return out
    db.expire_all()
    inv_state = b.one(world, "select status from invoice where no = :n", n=no)
    pay_state = b.one(world, "select status from payment where no = :p", p=payment)
    in_run = b.one(world, "select in_run from invoice where no = :n", n=no)
    out.metrics["after the failure"] = f"payment {pay_state}, invoice {inv_state}, in_run {in_run}"
    if pay_state != "failed" or inv_state != "approved" or in_run is not None:
        out.find("high", f"after the failure the payment is {pay_state}, the invoice {inv_state}, in_run {in_run}")
    if b.audit_rows(world, "payment.fail") < 1:
        out.find("high", "marking the payment failed wrote no audit row")
    if not b.all_rows(world, "select 1 from task where kind = 'payment_failed'"):
        out.find("high", "nobody was asked to pay the supplier again")

    # a reversed settled payment undoes its posting
    again = client.post("/api/payment-runs", json={"run_date": str(lib.TODAY), "window_days": 365},
                        headers=b.person(world, "Finance"))
    if again.status_code != 200:
        out.find("high", f"the invoice was not due again after the failure: {again.status_code} {again.text[:160]}")
    else:
        run2 = again.json().get("run")
        client.post(f"/api/payment-runs/{run2}/code", json={}, headers=b.org_login(world, "U09"))
        code2 = next((str(m["body"]).split("code is ")[1][:6] for m in reversed(box.sent) if "code is" in str(m.get("body"))), None)
        client.post(f"/api/payment-runs/{run2}/approve", json={"code": code2}, headers=b.org_login(world, "U09"))
        client.post(f"/api/payment-runs/{run2}/file", json={}, headers=b.person(world, "Finance"))
        pay2 = b.one(world, "select no from payment where run_no = :r order by no limit 1", r=run2)
        amount2 = D(b.one(world, "select amount from payment where no = :p", p=pay2))
        if amount2 != amount:
            out.find("high", f"the second run pays {amount2}; the same {amount} is due again")
        statement2 = (
            "account,value_date,amount,utr,reference,narration,matched_payment_no\n"
            f"CBA-01,{lib.TODAY},-{amount2},HDFC26122400000178,{pay2},NEFT OUTWARD,\n"
        )
        client.post("/api/payment-runs/statement", files={"file": ("s2.csv", statement2.encode(), "text/csv")},
                    headers=b.person(world, "Finance"))
        reversed_ = client.post(
            f"/api/payments/{pay2}/failed",
            data={"reason": "returned after settlement", "value_date": str(lib.TODAY)},
            headers=b.person(world, "Finance"),
        )
        if reversed_.status_code != 200:
            out.find("high", f"a settled payment could not be reversed: {reversed_.status_code} {reversed_.text[:200]}")
        else:
            db.expire_all()
            now = D(b.one(world, "select coalesce(sum(amount), 0) from budget_actual where invoice_no = :n", n=no))
            out.metrics["budget posted / after the reversal"] = f"{posted} / {now}"
            if b.one(world, "select status from invoice where no = :n", n=no) != "approved":
                out.find("high", "the reversed payment left its invoice paid")
            if now != D(0):
                out.find("high", f"the budget still holds {now} after both settlements were undone")
    return out
