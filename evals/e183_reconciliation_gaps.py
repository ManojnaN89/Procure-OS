"""E183: the reconciliation gaps and the company boundary (block 13 RC1, RC2, TN1, R3).

A supplier's statement covering the second half of November carries an invoice dated 6 November and a real payment dated
in December: both are matched, not left "only theirs", and each carries the note that it falls outside the statement's
period. A separate unknown payment is
only theirs and AP explains it. A bank charge nobody of ours paid is open until a person marks it "not ours" with a reason,
which closes its task. The order shows its closure state, the trace lists the order, and nothing of one company is visible to the other.

Mutations this eval must catch: a payment dated outside the period left as only theirs; a closure query without the
company in it.
"""

from datetime import date, timedelta

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E183"
TITLE = "Statement periods, bank lines that are not ours, the trace, and the company boundary"
REQUIREMENT = (
    "Block 13 (R3, P1-39, OP-23 to OP-25): a statement line outside its period is matched and flagged; a difference is "
    "explained by AP with a note; an open bank line a person marks not ours completes its task; the trace carries the "
    "closure state; another company sees nothing"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(
        out,
        "POST /api/reconciliation/vendor-statements",
        "POST /api/reconciliation/bank-lines/{line_id}/not-ours",
        "GET /api/trace/{no}",
        "GET /api/purchase-orders/{no}",
    ):
        return out
    out.notes.append("mutation it must catch: a line dated outside the statement's period left as only theirs")
    out.notes.append("mutation it must catch: the trace's closure query without the company in it")
    from fastapi.testclient import TestClient
    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e183")
    db = world.db
    if not b.columns_present(out, db, "vendor_statement_line", "flag", "resolved_by"):
        return out
    client = TestClient(app)
    po = b.plant_order(world, supplier_code="SUP-003", lines=[
        {"item": "RM-09", "qty": 10, "price": "85.00", "rate": 18},
    ])
    b.receive(client, world, po, [{"line": 1, "qty": 10}])
    inv = b.enter_invoice(
        client, world, supplier_code="SUP-003", number="SWAE/2627/0301", on=lib.TODAY,
        lines=[{"po_no": po, "po_line_no": 1, "qty": 10, "unit_price": "85.00", "gst_rate": 18}],
    )
    if inv.status_code not in (200, 201):
        out.find("high", f"the earlier invoice was refused: {inv.status_code}")
        return out
    no = inv.json().get("invoice")
    no = no.get("no") if isinstance(no, dict) else no
    total = D(b.one(world, "select total from invoice where no = :n", n=no))

    # A real payment dated outside the statement's period, settled through the bank service.
    from p2p.invoices import runs

    # the day it is due, but never inside the statement's period (10 to 30 November); the invoice is dated 6 November
    due = b.one(world, "select due_date from invoice where no = :n", n=no)
    paid_on = max(due or date(2026, 12, 1), date(2026, 12, 1))
    while paid_on.weekday() >= 5:
        paid_on += timedelta(days=1)
    b.at(paid_on)
    try:
        run_no = runs.propose_run(db, paid_on, world.logins["Finance"], window_days=0)["run"]
        lib.approve_run(world, run_no)
        runs.generate_file(db, run_no, world.logins["Finance"])
        payment_no = b.one(world, "select no from payment where run_no = :r order by no limit 1", r=run_no)
        if payment_no is None:
            out.find("high", "the payment run made no payment for the outside-period statement line")
            return out
        lib.settle_run(world, run_no, paid_on)
        amount = D(b.one(world, "select amount from payment where no = :p", p=payment_no))
        if b.one(world, "select status from payment where no = :p", p=payment_no) != "settled":
            out.find("high", "the outside-period payment was not settled by its bank line")
    finally:
        b.at(lib.TODAY)

    statement = (
        "date,type,document_no,amount,reference\n"
        f"{lib.TODAY},invoice,SWAE/2627/0301,{total},\n"
        f"{paid_on},payment,NEFT,{amount},{payment_no}\n"
        f"{paid_on},payment,NEFT,1000.00,PAY-UNKNOWN\n"
    )
    uploaded = client.post(
        "/api/reconciliation/vendor-statements?supplier=SUP-003&period_from=2026-11-10&period_to=2026-11-30",
        files={"file": ("nov.csv", statement.encode(), "text/csv")},
        headers=b.person(world, "AP"),
    )
    if uploaded.status_code != 200:
        out.find("high", f"the November statement was refused: {uploaded.status_code} {uploaded.text[:200]}")
        return out
    results = uploaded.json().get("results", [])
    out.metrics["statement rows"] = [(r.get("row_no"), r.get("outcome")) for r in results]
    first = next((r for r in results if r.get("row_no") == 2), None)
    if first is None or first.get("outcome") != "matched":
        out.find("high", f"the invoice dated before the statement's period is {first and first.get('outcome')}, not matched")
    elif "period" not in str(first.get("flag", "")) + str(first.get("note", "")):
        out.find("medium", f"the invoice line is not flagged as outside the period: {first}")
    payment = next((r for r in results if r.get("row_no") == 3), None)
    if payment is None or payment.get("outcome") != "matched":
        out.find(
            "high",
            f"the real payment outside the statement's period is {payment and payment.get('outcome')}, not matched",
        )
    elif "period" not in str(payment.get("flag", "")) + str(payment.get("note", "")):
        out.find("medium", f"the payment line is not flagged as outside the period: {payment}")
    unknown = next((r for r in results if r.get("row_no") == 4), None)
    if unknown is None or unknown.get("outcome") != "only_theirs":
        out.find("high", f"the unknown payment is {unknown and unknown.get('outcome')}, not only_theirs")
    explained = client.post(
        f"/api/reconciliation/vendor-statements/{uploaded.json().get('id')}/lines/4/resolve",
        json={"note": "the supplier's own payment, not ours"},
        headers=b.person(world, "AP"),
    )
    if explained.status_code not in (200, 201):
        out.find("high", f"AP could not explain the difference: {explained.status_code} {explained.text[:160]}")
    elif not b.all_rows(world, "select 1 from vendor_statement_line where resolved_by is not null"):
        out.find("high", "the explanation kept no person")

    # a bank charge nobody of ours paid
    b.post_statement(client, world, [{
        "account": "CBA-01", "value_date": lib.TODAY, "amount": "-17.70",
        "reference": "CHG000001", "narration": "BANK CHARGES",
    }])
    line = b.one(world, "select id from bank_statement_line where narration ilike '%CHARGES%' order by id desc limit 1")
    if line is None:
        out.find("high", "the bank charge was not imported")
    else:
        not_ours = client.post(f"/api/reconciliation/bank-lines/{line}/not-ours", json={"reason": "bank charges"},
                               headers=b.person(world, "Finance"))
        if not_ours.status_code not in (200, 201):
            out.find("high", f"the charge could not be marked not ours: {not_ours.status_code} {not_ours.text[:160]}")
        db.expire_all()
        if b.one(world, "select status from bank_statement_line where id = :i", i=line) != "not_ours":
            out.find("high", "the bank line is not `not_ours` after the person said so")
        if b.audit_rows(world, "bank_statement.not_ours") < 1:
            out.find("high", "marking the line wrote no audit row")

    # the reader's trace lists the order; the closure state is on the order itself (the trace keeps to number, date,
    # status, quantity, amount and person since the permission-aware reader)
    trace = client.get(f"/api/trace/{no}", headers=b.person(world, "Finance"))
    if trace.status_code == 200:
        stage = next((x for x in trace.json().get("stages", []) if x.get("stage") == "po"), None)
        if po not in [i.get("no") for i in (stage or {}).get("items", [])]:
            out.find("high", "the trace of the invoice does not list its order")
    opened = client.get(f"/api/purchase-orders/{po}", headers=b.person(world, "Finance"))
    if opened.status_code != 200 or "closure" not in opened.json():
        out.find("high", f"the order carries no closure state: {opened.status_code}")

    other = b.second_company(ctx)
    if client.get(f"/api/purchase-orders/{po}", headers=b.person(other, "Buyer")).status_code != 404:
        out.find("high", "another company opened this order")
    if client.get(f"/api/trace/{no}", headers=b.person(other, "Finance")).status_code != 404:
        out.find("high", "another company read this trace")
    return out
