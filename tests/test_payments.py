"""Payment: what is due and held back, one live run per item, the approver the rule names with a code, the bank file,
recording with evidence, settlement by the bank statement, failure and reversal, TDS and notes. Given, when, then in
each test; the arithmetic itself is in test_payment_formulas.py."""

import re
from datetime import date, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import TODAY, _goods, _headers, _invoice, _row, ledger  # noqa: F401 - fixtures
from test_orders import _logins, shop  # noqa: F401 - fixtures
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas import payment as rules
from p2p.invoices import payment, runs, settlement
from p2p.main import app
from p2p.platform import demo, reference, users

D = Decimal
client = TestClient(app)


# ---- the world these tests need ---------------------------------------------------------------


def _payment_rules(ledger_: Session) -> None:
    """The rule that names who approves a run and an advance (the tests' company has only order rules). The director
    (U1) signs runs and approves advances: the procurement head approves every order, and approving an order is a payer
    duty (owner, 12 Dec), so the procurement head never signs alone for those orders."""
    ledger_.execute(
        text(
            "insert into approver_role (role, source, value) values ('procurement_head', 'designation', 'Head - Procurement'), "
            "('director', 'designation', 'Managing Director') on conflict (role) do nothing"
        )
    )
    ledger_.execute(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
            "spend_type, approver_chain, version, effective_from) values "
            "('PAY-01', 'payment_run', 0, 999999999, 'ANY', 'ANY', 'ANY', 'director', 1, '2024-11-01'), "
            "('ADV-01', 'advance', 0, 999999999, 'ANY', 'ANY', 'ANY', 'director', 1, '2024-11-01') "
            "on conflict do nothing"
        )
    )
    ledger_.execute(
        text(
            "update item_category set default_tds_section = '194Q' where code in "
            "(select category_code from item where category_code is not null)"
        )
    )
    ledger_.commit()


def _people(ledger_: Session) -> tuple[int, int, int]:
    """Finance (proposes and records), the run's named approver (the director U1), and AP."""
    slug, sfx = ledger_.info["slug"], ledger_.info["sfx"]
    if "flow_logins" not in ledger_.info:
        ledger_.info["flow_logins"] = _logins(ledger_)
    logins = ledger_.info["flow_logins"]
    finance = users.create_user(slug, f"fin{sfx}@x.example", PASSWORD, "A Finance", "Finance")
    ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "An AP", "AP")
    ledger_.execute(
        text(
            "insert into org_user (code, name, designation, department_code, manager_code, email, active) "
            "values (:c, 'A Finance', 'Finance Manager', 'FIN', 'U1', :e, true) on conflict (code) do nothing"
        ),
        {"c": f"F{sfx}", "e": f"fin{sfx}@x.example"},
    )
    ledger_.commit()
    _payment_rules(ledger_)
    return finance, logins["director"], ap


def _two_suppliers(ledger_: Session) -> tuple[str, str]:
    """An approved invoice of S1 due in a week: goods received against a sent order."""
    po_no, _ = _goods(ledger_, qty="10", price="100")
    inv = _invoice(ledger_, po_no, "10", "100", number="S1-1")
    assert inv.status == "approved"
    return po_no, inv.no


def _due_on(ledger_: Session, invoice_no: str, on: date) -> None:
    ledger_.execute(text("update invoice set due_date = :d, pay_by = :d where no = :n"), {"d": on, "n": invoice_no})
    ledger_.commit()


def _propose(ledger_: Session, finance: int, on: date = date(2026, 11, 6), **kw: object) -> str:
    return str(runs.propose_run(ledger_, on, finance, **kw)["run"])


def _code(outbox_: Outbox) -> str:
    for mail in reversed(outbox_.sent):
        found = re.search(r"Your one-time code is (\d{6})", str(mail.get("body", "")))
        if found:
            return found.group(1)
    raise AssertionError("no code was mailed")


def _approve(ledger_: Session, outbox_: Outbox, run_no: str, approver: int) -> dict:
    runs.send_code(ledger_, run_no, approver)
    return runs.approve_step(ledger_, run_no, approver, _code(outbox_))


def _file(ledger_: Session, outbox_: Outbox, run_no: str, finance: int, approver: int) -> str:
    _approve(ledger_, outbox_, run_no, approver)
    return runs.generate_file(ledger_, run_no, finance)


def _statement_for(ledger_: Session, run_no: str, *, without_utr: str | None = None) -> str:
    """The bank's debit lines for a run, naming each payment and its exact amount."""
    rows = ["date,utr,narration,debit,credit"]
    for p in ledger_.execute(text("select no, amount from payment where run_no = :r order by no"), {"r": run_no}).all():
        ref = "" if p[0] == without_utr else f"UTR{p[0][-8:]}"
        rows.append(f"2026-11-12,{ref},NEFT {p[0]} SUPPLIER,{p[1]},0.00")
    return "\n".join(rows) + "\n"


def _earlier_purchase(ledger_: Session, taxable: str, section: str = "194Q") -> None:
    ledger_.execute(
        text(
            "insert into invoice (no, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy, received_on, taxable, total, "
            "status, booked_at) values ('PI-OLD', 'S1', 'OLD-1', 'OLD1', '2026-06-01', '2026-27', '2026-06-01', :t, :t, 'paid', now())"
        ),
        {"t": taxable},
    )
    ledger_.execute(
        text(
            "insert into tds_entry (invoice_no, section, section_code, base, rate, amount, booked_on, quarter, status) "
            "values ('PI-OLD', '194Q', :c, 0, 0.1, 0, '2026-06-01', '2026-27 Q1', 'confirmed')"
        ),
        {"c": section},
    )
    ledger_.commit()


def test_a_small_suppliers_interest_runs_from_the_msmed_deadline_not_an_earlier_terms_date(
    ledger: Session,
) -> None:
    # given a micro supplier with a written 45-day agreement whose Net 30 terms fall due earlier,
    # when it is paid on the statutory deadline, then nothing is late and no interest is due;
    # one day after the deadline the interest starts
    po_no, _ = _goods(ledger, qty="10", price="100")
    ledger.execute(text("update po set payment_terms_code = 'NET30' where no = :p"), {"p": po_no})
    ledger.execute(
        text(
            "update supplier set msme_category = 'micro', msme_agreement = true, agreed_payment_days = 45 "
            "where code = 'S1'"
        )
    )
    ledger.commit()
    inv_no = _invoice(ledger, po_no, "10", "100", number="S1-1").no
    ledger.execute(text("insert into ref_rbi_bank_rate (effective_from, rate_pct) values ('2024-11-01', 5.75)"))
    ledger.commit()
    inv = ledger.execute(text("select * from invoice where no = :n"), {"n": inv_no}).mappings().one()
    deadline = payment.accepted_on(ledger, dict(inv)) + timedelta(days=45)
    assert inv["due_date"] < deadline

    assert payment.payable(ledger, inv_no, deadline).interest == D("0")
    assert payment.payable(ledger, inv_no, deadline + timedelta(days=1)).interest > D("0")


def test_an_invoice_against_an_order_is_due_by_the_orders_terms_not_the_supplier_masters(ledger: Session) -> None:
    # given an order the supplier accepted at Net 30 while the supplier master says Net 45,
    # when its invoice is booked, then it is due 30 days from the invoice date (a business day on or before)
    po_no, _ = _goods(ledger, qty="10", price="100")
    ledger.execute(text("update po set payment_terms_code = 'NET30' where no = :p"), {"p": po_no})
    ledger.execute(text("update supplier set payment_terms_code = 'NET45' where code = 'S1'"))
    ledger.commit()

    inv = _invoice(ledger, po_no, "10", "100", number="S1-T30")

    row = _row(ledger, inv.no)
    assert row["due_date"] == TODAY + timedelta(days=30)
    assert row["pay_by"] == rules.pay_by(row["due_date"], reference.company_calendar(ledger))
    master = {
        **row,
        "msme_category": None,
        "msme_agreement": False,
        "agreed_payment_days": None,
        "payment_terms_code": "NET45",
    }
    assert payment.invoice_due(ledger, master, payment.msme_limits(ledger)) == row["due_date"]


def test_a_small_suppliers_order_terms_set_the_due_date_but_the_msmed_deadline_is_unchanged(ledger: Session) -> None:
    # given a micro supplier with a written 45-day agreement, an order at Net 30 and a master at Net 45,
    # then the invoice is due on the order's 30 days, and the statutory deadline is still acceptance plus 45
    po_no, _ = _goods(ledger, qty="10", price="100")
    ledger.execute(text("update po set payment_terms_code = 'NET30' where no = :p"), {"p": po_no})
    ledger.execute(
        text(
            "update supplier set payment_terms_code = 'NET45', msme_category = 'micro', msme_agreement = true, "
            "agreed_payment_days = 45 where code = 'S1'"
        )
    )
    ledger.commit()

    inv = _invoice(ledger, po_no, "10", "100", number="S1-M30")

    row = _row(ledger, inv.no)
    assert row["due_date"] == TODAY + timedelta(days=30)
    accepted = payment.accepted_on(ledger, row)
    assert rules.msme_deadline(accepted, True, 45, payment.msme_limits(ledger)) == accepted + timedelta(days=45)


def test_a_bill_without_an_order_is_due_by_the_supplier_masters_terms(ledger: Session) -> None:
    # given an invoice number with no order lines, when the terms are looked up, then the master's code is used
    assert payment.terms_code(ledger, "PI-NO-ORDER", "NET45") == "NET45"
    assert payment.terms_code(ledger, "PI-NO-ORDER", None) is None


# ---- TDS at booking ---------------------------------------------------------------------------


def test_no_agent_tool_writes_a_payment_run_tds_advance_or_note(ledger: Session) -> None:
    # given every product tool registry (the assistant, planning and the invoice exceptions agent), when every tool
    # that writes is looked at, then none of them touches a payment, a run, a TDS row, an advance or a note
    from p2p.agents import assistant, invoice_exceptions, planning

    registries = (
        assistant.build_registry(ledger, 1),
        planning.build_registry(ledger),
        invoice_exceptions.build_registry(ledger),
    )
    sensitive = ("payment", "payment_run", "tds", "advance", "credit note", "debit note", "note_")
    for registry in registries:
        for name in registry.names():
            tool = registry.get(name)
            assert tool is not None
            if tool.writes:
                said = f"{tool.name} {tool.description}".lower()
                assert not any(word in said for word in sensitive), f"{tool.name} may write {said}"


def test_only_a_payment_permission_reads_what_is_due_and_the_named_person_approves_over_the_api(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    # given Finance and a named approver, when what is due is read, then held-back rows come with reasons; when a run
    # is planned, then it waits for the named person; when they take a code and approve it, then it is approved (Y6)
    finance, approver, ap = _people(ledger)
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    slug = ledger.info["slug"]
    h_fin, h_ap = _headers(slug, finance, "Finance"), _headers(slug, ap, "AP")
    h_app = _headers(slug, approver, "Approver")
    nobody = users.create_user(slug, f"nobody{ledger.info['sfx']}@x.example", PASSWORD, "A Requester", "Requester")
    h_none = _headers(slug, nobody, "Requester")

    due = client.get("/api/payment-runs/due?on=2026-11-06&window=7", headers=h_fin)
    assert due.status_code == 200
    assert [(p["invoice"], p["net"]) for p in due.json()["due"]] == [(inv_no, "1180.00")]
    # the finance dashboard reads 120 days ahead; a run itself takes at most the setting's 60 days
    assert client.get("/api/payment-runs/due?on=2026-11-06&window=120", headers=h_fin).status_code == 200
    for window in ("366", "367", "abc"):
        expected = 200 if window == "366" else 422
        assert client.get(f"/api/payment-runs/due?window={window}", headers=h_fin).status_code == expected
    too_long = client.post("/api/payment-runs", json={"run_date": "2026-11-06", "window_days": 61}, headers=h_fin)
    assert too_long.status_code == 422 and too_long.json()["detail"] == "Payment window days can be at most 60."
    assert client.get("/api/payment-runs/due", headers=h_none).status_code == 403
    assert client.post("/api/payment-runs", json={"run_date": "2026-11-06"}, headers=h_ap).status_code == 403
    planned = client.post("/api/payment-runs", json={"run_date": "2026-11-06", "window_days": 7}, headers=h_fin)
    assert planned.status_code == 200
    run_no = planned.json()["run"]
    page = client.get(f"/api/payment-runs/{run_no}", headers=h_fin).json()
    assert page["status"] == "proposed" and page["total"] == "1180.00" and page["needs_code"] is True
    assert page["can_approve"] is False
    assert client.get(f"/api/payment-runs/{run_no}", headers=h_app).json()["can_approve"] is True
    proposal_id = ledger.execute(text("select proposal_id from payment_run where no = :r"), {"r": run_no}).scalar_one()
    assert client.post(f"/api/admin/proposals/{proposal_id}/approve", json={}, headers=h_app).status_code == 409

    assert client.post(f"/api/payment-runs/{run_no}/code", headers=h_app).status_code == 200
    code = _code(outbox)
    approved = client.post(f"/api/payment-runs/{run_no}/approve", json={"code": code}, headers=h_app)
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    assert client.post(f"/api/payment-runs/{run_no}/file", headers=h_fin).status_code == 200
    assert client.get(f"/api/payment-runs/{run_no}", headers=h_fin).json()["has_file"] is True


def test_finance2_records_a_payment_and_finance_may_pay_its_own_invoice_once_someone_independent_signed(  # noqa: F811
    ledger: Session, outbox: Outbox
) -> None:
    # Given finance approved the invoice and the director's equivalent, who holds no duty on it, approved its run.
    finance, approver, _ = _people(ledger)
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, TODAY)
    ledger.execute(text("update invoice set approved_by = :u where no = :n"), {"u": str(finance), "n": inv_no})
    demo.configure_payment_preparer(ledger)
    ledger.commit()
    slug = ledger.info["slug"]
    finance2 = users.create_user(slug, "finance2@x.example", PASSWORD, "Finance Executive", users.PAYMENT_PREPARER)
    run_no = _propose(ledger, finance2, TODAY)
    _approve(ledger, outbox, run_no, approver)
    h_fin = _headers(slug, finance, "Finance")
    h_fin2 = _headers(slug, finance2, users.PAYMENT_PREPARER)
    invoice_path = f"/api/invoices/{inv_no}"
    scheduled = client.get(invoice_path, headers=h_fin).json()["payment"]
    assert scheduled["run"] == run_no and scheduled["recorded"] == [] and not scheduled["can_plan"]
    activity = client.get(f"/api/activity/invoice/{inv_no}", headers=h_fin).json()["events"]
    assert any(event["action"] == "Prepared the payment" and event["who"] == "Finance Executive" for event in activity)

    # When finance2 files the run and records the payment.
    file_path = f"/api/payment-runs/{run_no}/file"
    assert client.post(file_path, headers=h_fin2).status_code == 200
    ledger.rollback()
    pay_no = ledger.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one()
    record_path = f"/api/payments/{pay_no}/record"
    data = {"utr": "SYNTHETIC123", "value_date": TODAY.isoformat()}
    # (owner, 12 Dec: Finance, who approved the invoice, may also file and record it, since an independent person
    # signed the run; nobody independent signing is refused, tests/test_w2_sod.py)
    settlement.invoice_approver_ok(ledger, pay_no, finance, None)
    assert client.post(record_path, headers=h_fin2, data=data).json()["status"] == "recorded"
    payment = client.get(invoice_path, headers=h_fin).json()["payment"]
    (recorded,) = payment["recorded"]
    assert (recorded["no"], recorded["run_no"], recorded["status"]) == (pay_no, run_no, "recorded")
    assert recorded["value_date"] == TODAY.isoformat()

    # Then the bank reference belongs to finance2's recorded payment, awaiting statement evidence.
    ledger.rollback()
    assert ledger.execute(text("select status, recorded_by, utr from payment where no = :p"), {"p": pay_no}).one() == (
        "recorded",
        str(finance2),
        "SYNTHETIC123",
    )
