"""A payment run that has to change after it was made: its bank file taken back, and a credit note approved after the
run was proposed (L3-63, L3-71). Given, when and then in each test; the helpers live in test_payments.py."""

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import _headers, _row, ledger  # noqa: F401 - fixtures
from test_notes import _credit_note
from test_orders import shop  # noqa: F401 - fixtures
from test_payments import _due_on, _file, _people, _propose, _two_suppliers
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas.calendar import pin_today
from p2p.invoices import notes, runs
from p2p.invoices.service import InvoiceError
from p2p.main import app
from p2p.platform import permissions, proposals

D = Decimal
client = TestClient(app)


def _filed_run(ledger: Session, outbox: Outbox) -> tuple[str, int, int]:  # noqa: F811
    pin_today(date(2026, 11, 12))
    finance, approver, _ = _people(ledger)
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    run_no = _propose(ledger, finance, date(2026, 11, 12))
    _file(ledger, outbox, run_no, finance, approver)
    return run_no, finance, approver


def test_a_bank_file_is_taken_back_by_a_second_person_and_the_run_can_be_filed_again(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given a run whose bank file was made but never sent to the bank
    run_no, finance, approver = _filed_run(ledger, outbox)
    first_file = ledger.execute(text("select file_text from payment_run where no = :r"), {"r": run_no}).scalar_one()
    assert first_file

    # when Finance asks to take it back (a reason is needed)
    with pytest.raises(InvoiceError, match="reason is needed"):
        runs.request_cancel_file(ledger, run_no, " ", finance)
    pid = runs.request_cancel_file(ledger, run_no, "the IFSC was wrong", finance)

    # then nothing changes until another person decides: not the asker
    assert (
        ledger.execute(text("select status from payment_run where no = :r"), {"r": run_no}).scalar_one()
        == "file_generated"
    )
    with pytest.raises(permissions.PermissionDenied):
        proposals.approve(ledger, pid, finance)
    proposals.approve(ledger, pid, approver)

    # and the run is approved again with no file, its payments planned, and the audit row keeps the voided file's hash
    row = ledger.execute(
        text("select status, file_text, file_hash from payment_run where no = :r"), {"r": run_no}
    ).one()
    assert row == ("approved", None, None)
    assert ledger.execute(
        text("select distinct status from payment where run_no = :r"), {"r": run_no}
    ).scalars().all() == ["planned"]
    audited = ledger.execute(
        text("select before, reason from audit_event where action = 'payment_run.cancel_file' and entity_id = :r"),
        {"r": run_no},
    ).one()
    assert audited[0]["file_hash"] and audited[1] == "the IFSC was wrong"
    assert runs.generate_file(ledger, run_no, finance) == first_file  # the same run is filed again


def test_a_request_to_take_back_a_bank_file_is_in_the_inbox_of_the_second_person_and_not_of_the_asker(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given Finance asked to take back a filed run's bank file
    run_no, finance, approver = _filed_run(ledger, outbox)
    pid = runs.request_cancel_file(ledger, run_no, "the IFSC was wrong", finance)
    slug = ledger.info["slug"]

    # when each of them reads the decisions inbox
    def waiting(user_id: int, role: str) -> list[dict]:
        items = client.get("/api/decisions", headers=_headers(slug, user_id, role)).json()["items"]
        return [i for i in items if i.get("proposal_id") == pid]

    # then the second person sees it, named in words, and the asker does not
    run = client.get(f"/api/payment-runs/{run_no}", headers=_headers(slug, finance, "Finance")).json()
    assert run["file_take_back"] == "the IFSC was wrong"  # the run page says so after a reload too
    (item,) = waiting(approver, "Approver")
    assert (item["kind"], item["kind_label"]) == ("payment_run.cancel_file", "Take back a bank file")
    assert waiting(finance, "Finance") == []


def test_a_bank_file_is_not_taken_back_once_a_payment_in_it_is_recorded(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given a filed run with a payment already recorded as sent
    run_no, finance, _ = _filed_run(ledger, outbox)
    ledger.execute(text("update payment set status = 'recorded' where run_no = :r"), {"r": run_no})
    ledger.commit()

    # when Finance asks to take the file back, then it is refused with the reason
    with pytest.raises(InvoiceError, match="already recorded"):
        runs.request_cancel_file(ledger, run_no, "wrong file", finance)


def test_a_credit_note_approved_after_a_run_was_proposed_lowers_the_run_and_tells_finance(
    ledger: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given a credit note on an invoice that is entered (not yet approved) and a run proposed for that invoice
    pin_today(date(2026, 11, 12))
    finance, approver, _ = _people(ledger)
    _, inv_no = _two_suppliers(ledger)
    _due_on(ledger, inv_no, date(2026, 11, 12))
    note = _credit_note(ledger, inv_no, "2", "100")
    run_no = _propose(ledger, finance, date(2026, 11, 12))
    before = D(ledger.execute(text("select total from payment_run where no = :r"), {"r": run_no}).scalar_one())
    credit = D(_row(ledger, note)["total"])
    assert credit > 0

    # when a second person approves the credit note
    notes.approve(ledger, note, approver)

    # then the run is worked out again with it, the payment shows the lower amount, and Finance is told
    ledger.rollback()
    after = D(ledger.execute(text("select total from payment_run where no = :r"), {"r": run_no}).scalar_one())
    assert after == before - credit
    paid = D(ledger.execute(text("select amount from payment where run_no = :r"), {"r": run_no}).scalar_one())
    assert paid == after
    changed = ledger.execute(
        text("select reason from audit_event where action = 'payment_run.credit_netted' and entity_id = :r"),
        {"r": run_no},
    ).scalar_one()
    assert note in changed and run_no in changed
    told = ledger.execute(
        text("select count(*) from notification where user_id = :u and body like :b"), {"u": finance, "b": f"%{note}%"}
    ).scalar_one()
    assert told == 1
