"""Owner decisions of 11 Dec on payments: a run's approval by limit (Finance alone up to Rs 5,00,000, then the Manager
too), a pending bank change holds the supplier's payments, and asking a supplier for new bank details after a return.

Given, when and then in each test; the world is test_payments.py's.
"""

# ruff: noqa: F811 - pytest injects the imported fixtures by name

import re
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import TODAY, _goods, _headers, _invoice, _row, ledger  # noqa: F401 - fixtures
from test_orders import shop  # noqa: F401 - fixtures
from test_payments import _approve, _code, _due_on, _file, _people, _propose, _two_suppliers
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas.calendar import pin_today
from p2p.invoices import bank_details_links, payment_jobs, runs, settlement, to_pay
from p2p.invoices.service import InvoiceError
from p2p.main import app
from p2p.masters import suppliers
from p2p.platform.sod import user

D = Decimal
client = TestClient(app)
LIMIT = D("500000.00")
PDF = b"%PDF-1.4 cancelled cheque"


# ---- the world --------------------------------------------------------------------------------


def _setting(db_: Session, key: str, value: str) -> None:
    db_.execute(
        text(
            "insert into org_setting (key, value) values (:k, :v) on conflict (key) do update set value = excluded.value"
        ),
        {"k": key, "v": value},
    )
    db_.commit()


def _limit_rules(db_: Session) -> None:
    """Apex's rows on the test company: Finance alone up to the limit, Finance then the Manager above it (from 1 Nov
    2026); the old all-value row closed the day before. The Manager is the company's director (U1); the role names are
    the test company's own (its 'manager' is already the requester's manager)."""
    db_.execute(
        text(
            "insert into approver_role (role, source, value) values ('fin_head', 'designation', 'Finance Manager'), "
            "('md', 'designation', 'Managing Director')"
        )
    )
    db_.execute(text("update approval_rule set effective_to = '2026-10-31' where rule_code = 'PAY-01'"))
    db_.execute(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
            "spend_type, approver_chain, version, effective_from) values "
            "('PAY-01', 'payment_run', 0, :lim, 'ANY', 'ANY', 'ANY', 'fin_head', 2, '2026-11-01'), "
            "('PAY-02', 'payment_run', :above, 999999999, 'ANY', 'ANY', 'ANY', 'fin_head>md', 1, '2026-11-01')"
        ),
        {"lim": LIMIT, "above": LIMIT + D("0.01")},
    )
    db_.commit()
    _setting(db_, "payment_run_single_signer", "true")


def _bill(db_: Session, no: str, total: Decimal, due: date = date(2026, 11, 10), supplier: str = "S1") -> str:
    """An approved, booked bill of S1 with no tax held back, so a run pays exactly its total."""
    db_.execute(
        text(
            "insert into invoice (no, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy, received_on, "
            "taxable, total, status, payment_block, due_date, pay_by, booked_at, kind) values (:n, :s, :n, :n, :r, "
            "'2026-27', :r, :t, :t, 'approved', 'none', :d, :d, now(), 'non_po')"
        ),
        {"n": no, "s": supplier, "r": TODAY, "t": total, "d": due},
    )
    db_.commit()
    return no


def _world(db_: Session) -> tuple[int, int, int]:
    """Finance (the proposer and the rule's Finance step), the Manager (the director, U1) and AP."""
    finance, _, ap = _people(db_)
    _limit_rules(db_)
    return finance, db_.info["flow_logins"]["director"], ap


def _steps(db_: Session, run_no: str) -> list[tuple[int, str]]:
    return [
        (int(r[0]), str(r[1]))
        for r in db_.execute(
            text("select step, role from payment_run_approval where run_no = :r order by step"), {"r": run_no}
        )
    ]


def _total(db_: Session, run_no: str) -> Decimal:
    return D(db_.execute(text("select total from payment_run where no = :r"), {"r": run_no}).scalar_one())


# ---- 1. approval by limit ---------------------------------------------------------------------


def test_a_run_of_exactly_the_limit_is_approved_by_finance_alone(ledger: Session, outbox: Outbox) -> None:
    # given the limit rows and a bill of exactly Rs 5,00,000
    finance, _, _ = _world(ledger)
    _bill(ledger, "PI-LIM", LIMIT)

    # when Finance plans the run
    run_no = _propose(ledger, finance, invoice_nos=["PI-LIM"])

    # then the run is the limit itself, under PAY-01 v2, with one step: Finance, who signs it alone
    assert _total(ledger, run_no) == LIMIT
    assert ledger.execute(
        text("select rule_code, rule_version from payment_run where no = :r"), {"r": run_no}
    ).one() == ("PAY-01", 2)
    assert _steps(ledger, run_no) == [(1, "fin_head")]
    assert _approve(ledger, outbox, run_no, finance)["status"] == "approved"


def test_a_paisa_above_the_limit_needs_finance_then_the_manager(ledger: Session, outbox: Outbox) -> None:
    # given a bill of Rs 5,00,000.01
    finance, manager, _ = _world(ledger)
    _bill(ledger, "PI-OVER", LIMIT + D("0.01"))
    run_no = _propose(ledger, finance, invoice_nos=["PI-OVER"])
    assert _total(ledger, run_no) == LIMIT + D("0.01")
    assert _steps(ledger, run_no) == [(1, "fin_head"), (2, "md")]

    # when the Manager tries first, then the run waits for Finance
    with pytest.raises(InvoiceError, match="this run waits for"):
        runs.send_code(ledger, run_no, manager)

    # when Finance approves, then it still waits for the Manager, and Finance cannot take the second step too
    assert _approve(ledger, outbox, run_no, finance)["status"] == "proposed"
    with pytest.raises(InvoiceError, match="this run waits for"):
        runs.send_code(ledger, run_no, finance)

    # when the Manager approves, then the run is approved
    assert _approve(ledger, outbox, run_no, manager)["status"] == "approved"


def test_a_manager_who_made_the_run_cannot_approve_it_above_the_limit(ledger: Session) -> None:
    # given a run above the limit planned by the Manager
    _, manager, _ = _world(ledger)
    _bill(ledger, "PI-MGR", LIMIT + D("1000"))

    # when it is proposed, then segregation of duties refuses: the Manager step would be the maker's
    with pytest.raises(InvoiceError, match="segregation of duties: .* made this run and cannot also approve it"):
        _propose(ledger, manager, invoice_nos=["PI-MGR"])
    ledger.rollback()  # the API's session rolls back a refused plan
    assert ledger.execute(text("select in_run from invoice where no = 'PI-MGR'")).scalar_one() is None


def test_one_person_never_holds_both_steps(ledger: Session) -> None:
    # given the Finance role pointed at the Manager's own designation, so one person would be both steps
    finance, _, _ = _world(ledger)
    ledger.execute(text("update approver_role set value = 'Managing Director' where role = 'fin_head'"))
    ledger.commit()
    _bill(ledger, "PI-ONE", LIMIT + D("1000"))

    # when the run is planned, then it is refused rather than collapsed into one step
    with pytest.raises(InvoiceError, match="segregation of duties: PAY-02 needs 2 different people"):
        _propose(ledger, finance, invoice_nos=["PI-ONE"])


def test_a_run_autopilot_proposed_above_the_limit_needs_finance_then_the_manager(
    ledger: Session, outbox: Outbox
) -> None:
    # given the weekly run on and a bill above the limit due today
    finance, manager, _ = _world(ledger)
    _setting(ledger, "auto_payment_run", "true")
    _bill(ledger, "PI-AUTO", LIMIT + D("5000"), due=TODAY)
    result = payment_jobs.propose_on(ledger, ledger.info["slug"], TODAY)
    assert result is not None
    run_no = str(result["run"])

    # when nobody from Finance has reviewed it, then nobody may approve it
    with pytest.raises(InvoiceError, match="waits for Finance to review"):
        runs.send_code(ledger, run_no, manager)

    # when Finance reviews and submits it, then Finance signs first and the Manager second
    runs.submit_review(ledger, run_no, finance, ledger.info["slug"])
    assert _steps(ledger, run_no) == [(1, "fin_head"), (2, "md")]
    assert _approve(ledger, outbox, run_no, finance)["status"] == "proposed"
    assert _approve(ledger, outbox, run_no, manager)["status"] == "approved"


# ---- 2. a pending bank change holds payment ---------------------------------------------------


def _pending_change(db_: Session, supplier: str = "S1") -> int:
    """A new account for the supplier, entered by staff and waiting for Finance's call-back check."""
    return int(
        db_.execute(
            text(
                "insert into supplier_bank_candidate (supplier_code, account_no, ifsc, submitted_by, channel, reason, "
                "status) values (:s, '123456789012', 'HDFC0000123', 'U3', 'staff', 'new account', 'pending') "
                "returning id"
            ),
            {"s": supplier},
        ).scalar_one()
    )


def _held(db_: Session, invoice_no: str) -> str | None:
    return runs.invoice_problem(db_, invoice_no, date(2026, 11, 6), 7, ignore_window=True)


def test_a_pending_bank_change_leaves_the_suppliers_invoices_out_of_runs(ledger: Session) -> None:
    # given a due bill of S1 and a pending bank change for S1
    finance, _, _ = _world(ledger)
    _bill(ledger, "PI-HOLD", D("1000.00"))
    _bill(ledger, "PI-OTHER", D("2000.00"), supplier="S2")
    _pending_change(ledger)
    ledger.commit()

    # then the To pay list shows why, a run by hand cannot take it, and a run of what is due leaves it out in words
    hold = next(r for r in to_pay.to_pay(ledger, TODAY)["rows"] if r["invoice"] == "PI-HOLD")["hold"]
    assert hold == "Bank account change waiting for its check"
    with pytest.raises(InvoiceError, match="Bank account change waiting for its check"):
        _propose(ledger, finance, invoice_nos=["PI-HOLD"])
    made = runs.propose_run(ledger, date(2026, 11, 6), finance)
    assert {"item": "PI-HOLD", "reason": "Bank account change waiting for its check"} in made["left_out"]
    assert "PI-HOLD" not in runs.run_invoices(ledger, made["run"])
    assert "PI-OTHER" in runs.run_invoices(ledger, made["run"])


def test_the_weekly_run_leaves_it_out_too(ledger: Session) -> None:
    # given the weekly run on, a bill of S1 due today and a pending bank change for S1
    _world(ledger)
    _setting(ledger, "auto_payment_run", "true")
    _bill(ledger, "PI-HOLD", D("1000.00"), due=TODAY)
    _bill(ledger, "PI-OTHER", D("2000.00"), due=TODAY, supplier="S2")
    _pending_change(ledger)
    ledger.commit()

    # when the system proposes the run, then the S1 bill is left out with the reason
    result = payment_jobs.propose_on(ledger, ledger.info["slug"], TODAY)
    assert result is not None
    assert {"item": "PI-HOLD", "reason": "Bank account change waiting for its check"} in result["left_out"]


def test_a_change_made_after_planning_takes_the_invoice_out_at_approval(ledger: Session, outbox: Outbox) -> None:
    # given a planned run with an S1 bill, when a bank change for S1 is entered before approval
    finance, _, _ = _world(ledger)
    _bill(ledger, "PI-HOLD", D("1000.00"))
    _bill(ledger, "PI-OTHER", D("2000.00"), supplier="S2")
    run_no = _propose(ledger, finance, invoice_nos=["PI-HOLD", "PI-OTHER"])
    _pending_change(ledger)
    ledger.commit()

    # then the check every approval step runs first takes the S1 bill out with the reason, and the run is approved
    # without it (the code is for the run's new total)
    runs.recheck(ledger, run_no, user(finance))
    ledger.commit()
    assert _approve(ledger, outbox, run_no, finance)["status"] == "approved"
    assert runs.run_invoices(ledger, run_no) == ["PI-OTHER"]
    removed = ledger.execute(
        text("select after from audit_event where action = 'payment_run.item_removed' and entity_id = :r"),
        {"r": run_no},
    ).scalar_one()
    assert removed == {"item": "PI-HOLD", "reason": "Bank account change waiting for its check"}


def test_the_hold_clears_when_finance_rejects_the_change(ledger: Session) -> None:
    finance, _, _ = _world(ledger)
    _bill(ledger, "PI-HOLD", D("1000.00"))
    candidate = _pending_change(ledger)
    ledger.commit()
    assert _held(ledger, "PI-HOLD") == runs.BANK_CHANGE_HELD

    # when Finance rejects it, then the invoice is payable again to the account on file
    suppliers.reject_candidate(ledger, "S1", candidate, finance, "the caller could not confirm it")
    ledger.commit()
    assert _held(ledger, "PI-HOLD") is None


def test_the_hold_clears_when_finance_verifies_the_change(ledger: Session) -> None:
    finance, _, _ = _world(ledger)
    _bill(ledger, "PI-HOLD", D("1000.00"))
    candidate = _pending_change(ledger)
    ledger.commit()

    # when Finance verifies it against the cheque, then it is live and the invoice is payable again
    suppliers.verify_candidate(
        ledger, ledger.info["slug"], "S1", candidate, finance, "cancelled_cheque",
        evidence=suppliers.Evidence(ledger.info["slug"], PDF, "cheque.pdf", "application/pdf"),
    )  # fmt: skip
    assert _held(ledger, "PI-HOLD") is None


# ---- 3. ask for new bank details after a return -----------------------------------------------


def _returned(ledger_: Session, outbox_: Outbox) -> tuple[str, int, int]:
    """An S1 invoice whose payment the bank returned (Finance proposes and records; the run's signer approves)."""
    pin_today(date(2026, 11, 12))
    finance, approver, ap = _people(ledger_)
    _, inv_no = _two_suppliers(ledger_)
    _due_on(ledger_, inv_no, date(2026, 11, 12))
    run_no = _propose(ledger_, finance, date(2026, 11, 12))
    _file(ledger_, outbox_, run_no, finance, approver)
    pay_no = str(ledger_.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one())
    pin_today(date(2026, 11, 16))
    settlement.failed(
        ledger_, pay_no, finance, reason="beneficiary account closed", value_date=date(2026, 11, 14),
        evidence=settlement.Evidence(b"%PDF-1.4 return advice", "return.pdf", "application/pdf"),
        tenant=ledger_.info["slug"],
    )  # fmt: skip
    return inv_no, finance, ap


def _token(outbox_: Outbox) -> str:
    for mail in reversed(outbox_.sent):
        found = re.search(r"/bank-details/([A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+)", str(mail.get("body", "")))
        if found:
            return found.group(1)
    raise AssertionError("no bank details link was mailed")


def _submit(token: str, code: str) -> object:
    return client.post(
        f"/bank-details/{token}",
        data={"code": code, "account_no": "556677889900", "ifsc": "ICIC0000456", "proof_type": "cancelled_cheque"},
        files={"proof": ("cheque.pdf", PDF, "application/pdf")},
    )


def test_finance_asks_and_the_suppliers_new_account_waits_for_the_call_back(ledger: Session, outbox: Outbox) -> None:
    # given an invoice whose payment the bank returned
    inv_no, finance, ap = _returned(ledger, outbox)
    slug = ledger.info["slug"]

    # when AP asks, then only Finance may; when Finance asks, then the supplier's contact gets a link that expires
    url = f"/api/invoices/{inv_no}/ask-bank-details"
    assert client.post(url, headers=_headers(slug, ap, "AP")).status_code == 403
    outbox.sent.clear()
    asked = client.post(url, headers=_headers(slug, finance, "Finance"))
    assert asked.status_code == 200, asked.text
    assert asked.json()["sent_to"] == "s1@supplier.example"
    assert asked.json()["link_expires"]
    assert (
        ledger.execute(
            text("select count(*) from audit_event where action = 'invoice.ask_bank_details' and entity_id = :n"),
            {"n": inv_no},
        ).scalar_one()
        == 1
    )
    token = _token(outbox)
    stored = ledger.execute(text("select body_text from email_message where linked_id = :n"), {"n": inv_no}).all()
    assert all(token not in str(row[0]) for row in stored)  # the link is never kept in the mail record

    # when the supplier opens it, then the page changes nothing; without the code nothing is submitted
    page = client.get(f"/bank-details/{token}")
    assert page.status_code == 200 and "returned the payment" in page.text
    assert _submit(token, "000000").status_code == 409
    assert (
        ledger.execute(text("select count(*) from supplier_bank_candidate where status = 'pending'")).scalar_one() == 0
    )

    # when the supplier takes a code and sends the account with the proof
    outbox.sent.clear()
    assert client.post(f"/bank-details/{token}/code").status_code == 200
    done = _submit(token, _code(outbox))
    assert done.status_code == 200 and "We will call you" in done.text

    # then it is an ordinary pending change for Finance's review, and it holds the invoice
    ledger.rollback()
    row = ledger.execute(
        text("select status, channel, account_no, ifsc from supplier_bank_candidate where supplier_code = 'S1'")
    ).one()
    assert row == ("pending", "portal", "556677889900", "ICIC0000456")
    assert (
        ledger.execute(
            text("select count(*) from supplier_portal_submission where supplier_code = 'S1' and state = 'pending'")
        ).scalar_one()
        == 1
    )
    assert _held(ledger, inv_no) == runs.BANK_CHANGE_HELD

    # and the link works once
    again = _submit(token, "123456")
    assert again.status_code == 409 and "works once" in again.text


def test_an_invoice_whose_payment_was_not_returned_gets_no_link(ledger: Session, outbox: Outbox) -> None:
    # given an invoice paid in a run that was not returned, and one never paid
    finance, _, _ = _world(ledger)
    _bill(ledger, "PI-NEVER", D("1000.00"))
    slug = ledger.info["slug"]

    # when Finance asks, then it is refused and nothing is mailed
    outbox.sent.clear()
    refused = client.post("/api/invoices/PI-NEVER/ask-bank-details", headers=_headers(slug, finance, "Finance"))
    assert refused.status_code == 409 and "was not returned by the bank" in refused.json()["detail"]
    assert (
        client.post("/api/invoices/PI-NONE/ask-bank-details", headers=_headers(slug, finance, "Finance")).status_code
        == 404
    )
    assert outbox.sent == []


def test_an_invoice_paid_again_after_the_return_gets_no_link(ledger: Session, outbox: Outbox) -> None:
    # given a returned invoice that is in a new run already
    inv_no, finance, _ = _returned(ledger, outbox)
    runs.propose_run(ledger, date(2026, 11, 16), finance, invoice_nos=[inv_no])

    # when Finance asks, then the last payment is the new one, not the returned one
    with pytest.raises(InvoiceError, match="was not returned by the bank"):
        bank_details_links.ask(ledger, inv_no, finance)


def test_an_altered_link_is_refused(ledger: Session, outbox: Outbox) -> None:
    inv_no, finance, _ = _returned(ledger, outbox)
    bank_details_links.ask(ledger, inv_no, finance)
    token = _token(outbox)
    body, sig = token.split(".")
    page = client.get(f"/bank-details/{body}.{sig[:-2]}AA")
    assert page.status_code == 400 and "not valid" in page.text


def test_a_cancelled_new_run_leaves_the_return_as_the_last_payment(ledger: Session, outbox: Outbox) -> None:
    # given a returned invoice put in a new run that was then cancelled
    inv_no, finance, _ = _returned(ledger, outbox)
    made = runs.propose_run(ledger, date(2026, 11, 16), finance, invoice_nos=[inv_no])
    runs.cancel(ledger, made["run"], finance, "wrong date")
    ledger.commit()

    # when Finance asks, then the returned payment is still the last one and the link goes out
    assert bank_details_links.ask(ledger, inv_no, finance)["sent_to"] == "s1@supplier.example"
