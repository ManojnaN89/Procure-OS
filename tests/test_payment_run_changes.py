"""A payment run that has to change after it was made: its bank file taken back, and a credit note approved after the
run was proposed (L3-63, L3-71). Given, when and then in each test; the helpers live in test_payments.py."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import _row, ledger  # noqa: F401 - fixtures
from test_notes import _credit_note
from test_orders import shop  # noqa: F401 - fixtures
from test_payments import _due_on, _file, _people, _propose, _two_suppliers
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas.calendar import pin_today
from p2p.invoices import notes, runs
from p2p.invoices.service import InvoiceError
from p2p.platform import permissions, proposals

D = Decimal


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


def test_a_bank_file_is_not_taken_back_once_a_payment_in_it_is_recorded(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given a filed run with a payment already recorded as sent
    run_no, finance, _ = _filed_run(ledger, outbox)
    ledger.execute(text("update payment set status = 'recorded' where run_no = :r"), {"r": run_no})
    ledger.commit()

    # when Finance asks to take the file back, then it is refused with the reason
    with pytest.raises(InvoiceError, match="already recorded"):
        runs.request_cancel_file(ledger, run_no, "wrong file", finance)


