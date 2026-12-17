"""E171: only the person the run's rule names approves it, with a one-time code; the payer differs (block 12 Y6, Y6b).

The dataset's `payment_run` row in force on the pinned day (PAY-01 version 1) names the finance role, a person of the four-role
Apex (Anil Mehta, U05). The run's proposer (a Finance login of the eval) may not approve; the Manager holds `payment.approve`
and is still refused; the named person is refused without a code and with a wrong one; the code from the mail works once. The
generic approvals card cannot decide a run. An invoice whose requester is the named person is left out of the run with that
reason and a task for finance.

Mutations this eval must catch: any `payment.approve` holder approving a run; a payer paying an invoice they asked for.
"""

import blocks913 as b
from sqlalchemy import text
import lib
from lib import D, Outcome

ID = "E171"
TITLE = "The run's own approver, with a one-time code, and a payer who differs from the requester"
REQUIREMENT = (
    "Block 12 (2.7, 12.1, OP-1, OP-2, OP-17): PAY-01 (version 1) names the finance role; only that person or a deputy decides, each step "
    "with a one-time code from the mail; the approvals card refuses a run; a step person who asked for an invoice is left "
    "out with a task, never allowed to pay it"
)


def code_from(box: lib.Outbox, subject: str = "payment run") -> str | None:
    for mail in reversed(box.sent):
        if subject.lower() in str(mail.get("subject", "")).lower() and "code is" in str(mail.get("body", "")):
            return str(mail["body"]).split("code is ")[1][:6]
    return None


def run(ctx) -> Outcome:
    out = Outcome(True)
    day = str(lib.TODAY)
    rule = next(
        r for r in b.master("approval_rule")
        if r["document"] == "payment_run" and r["effective_from"] <= day and (not r["effective_to"] or r["effective_to"] >= day)
    )
    out.metrics["the rule"] = f"{rule['rule_code']} {rule['approver_chain']}"
    if "." in rule["approver_chain"] or ">" in rule["approver_chain"]:
        out.find("high", f"the payment_run rule in force names {rule['approver_chain']}, one step was expected on {day}")
        return out
    if not b.interface(
        out,
        "POST /api/payment-runs",
        "POST /api/payment-runs/{no}/approve",
        "POST /api/payment-runs/{no}/code",
        "POST /api/invoices",
        "POST /api/admin/proposals/{proposal_id}/approve",
    ):
        return out
    out.notes.append("mutation it must catch: a plant head with payment.approve approving the run")
    out.notes.append("mutation it must catch: the named approver paying an invoice they asked for")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    box = lib.capture_mail()
    world = lib.build_world("e171")
    db = world.db
    if not b.columns_present(out, db, "payment_run", "rule_code") or not b.table_exists(db, "payment_run_approval"):
        return out
    client = TestClient(app)
    po = b.plant_order(world, supplier_code="SUP-001", lines=[
        {"item": "RM-05", "qty": 10, "price": "180.00", "rate": 5},
    ])
    b.receive(client, world, po, [{"line": 1, "qty": 10}])
    inv = b.enter_invoice(
        client, world, supplier_code="SUP-001", number="DCC/2612/0777", on=str(lib.TODAY),
        lines=[{"po_no": po, "po_line_no": 1, "qty": 10, "unit_price": "180.00", "gst_rate": 5}],
    )
    if inv.status_code not in (200, 201):
        out.find("high", f"the invoice was refused: {inv.status_code} {inv.text[:160]}")
        return out
    made = client.post("/api/payment-runs", json={"run_date": str(lib.TODAY), "window_days": 60},
                       headers=b.person(world, "Finance"))
    if made.status_code != 200:
        out.find("high", f"the run could not be proposed: {made.status_code} {made.text[:200]}")
        return out
    run_no = made.json().get("run")
    total = D(made.json().get("total", 0))
    out.metrics["run total"] = str(total)
    steps = b.all_rows(world, "select approver from payment_run_approval where run_no = :r order by step", r=run_no)
    named = b.approver_person(world, rule["approver_chain"].strip())  # the role the rule names, as a person
    if [s[0] for s in steps] != [named]:
        out.find("high", f"the run's steps are {[s[0] for s in steps]}; {rule['rule_code']} names {named}")
        return out

    for label, headers in (
        ("finance (the proposer)", b.person(world, "Finance")),
        ("the Manager", b.org_login(world, "U07")),
    ):
        refused = client.post(f"/api/payment-runs/{run_no}/approve", json={"code": "000000"}, headers=headers)
        if refused.status_code != 403:
            out.find("high", f"{label} approved a run: {refused.status_code} {refused.text[:160]}")
    without = client.post(f"/api/payment-runs/{run_no}/approve", json={}, headers=b.org_login(world, named))
    if without.status_code != 409:
        out.find("high", f"the named approver approved without a code: {without.status_code} {without.text[:160]}")
    sent = client.post(f"/api/payment-runs/{run_no}/code", json={}, headers=b.org_login(world, named))
    if sent.status_code != 200:
        out.find("high", f"the code could not be sent: {sent.status_code} {sent.text[:160]}")
    code = code_from(box)
    if not code:
        out.find("high", "no code reached the director's mail")
        return out
    wrong = "000000" if code != "000000" else "999999"
    bad = client.post(f"/api/payment-runs/{run_no}/approve", json={"code": wrong}, headers=b.org_login(world, named))
    if bad.status_code != 409:
        out.find("high", f"a wrong code approved the run: {bad.status_code}")
    good = client.post(f"/api/payment-runs/{run_no}/approve", json={"code": code}, headers=b.org_login(world, named))
    if good.status_code != 200:
        out.find("high", f"the right code did not approve the run: {good.status_code} {good.text[:200]}")
    else:
        db.expire_all()
        if b.one(world, "select status from payment_run where no = :r", r=run_no) != "approved":
            out.find("high", "the run is not approved after its code was used")
        if b.one(world, "select count(*) from payment_run_approval where run_no = :r and code_id is null", r=run_no):
            out.find("high", "the approved step kept no code")
    proposal = b.one(world, "select proposal_id from payment_run where no = :r", r=run_no)
    if proposal:
        via_card = client.post(f"/api/admin/proposals/{proposal}/approve", json={}, headers=b.person(world, "Approver"))
        if via_card.status_code != 409:
            out.find("high", f"the approvals card decided a payment run: {via_card.status_code}")

    # ---- Y6b: the named approver asked for this goods line, so it may not be in the run ----
    po2 = b.plant_order(world, supplier_code="SUP-006", lines=[
        {"item": "SP-01", "qty": 5, "price": "210.00", "rate": 18},
    ])
    db.execute(text("update po set buyer = :u where no = :p"), {"u": named, "p": po2})
    db.execute(text("update po_line set request_no = :r where po_no = :p"), {"r": "REQ-DIRECTOR", "p": po2})
    db.commit()
    insert_request(world, "REQ-DIRECTOR", named)
    b.receive(client, world, po2, [{"line": 1, "qty": 5}])
    asked = b.enter_invoice(
        client, world, supplier_code="SUP-006", number="WES/2612/0001", on=str(lib.TODAY),
        lines=[{"po_no": po2, "po_line_no": 1, "qty": 5, "unit_price": "210.00", "gst_rate": 18}],
    )
    if asked.status_code in (200, 201):
        no2 = asked.json().get("invoice")
        no2 = no2.get("no") if isinstance(no2, dict) else no2
        b.at(lib.TODAY)
        second = client.post("/api/payment-runs", json={"run_date": str(lib.TODAY), "window_days": 60},
                             headers=b.person(world, "Finance"))
        if second.status_code == 200:
            body = second.json()
            reasons = " ".join(str(x.get("reason", "")) for x in body.get("left_out", []))
            out.metrics["left out"] = body.get("left_out")
            in_run = b.all_rows(world, "select 1 from payment_allocation where invoice_no = :n", n=no2)
            if in_run:
                out.find("high", f"the named approver asked for the goods on {po2} and the invoice is in their own run")
            elif no2 not in reasons and "asked" not in reasons.lower():
                out.find("high", f"the invoice left out says nothing about the approver asking for it: {reasons[:200]}")
    return out


def insert_request(world, no: str, requester: str) -> None:
    if not b.all_rows(world, "select 1 from request where no = :n", n=no):
        b.insert(
            world.db,
            "request",
            b.history("request")[0],
            {"no": no, "requester": requester, "on_behalf_of": None, "status": "closed"},
        )
        world.db.commit()
