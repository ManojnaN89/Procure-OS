"""A bank account changed a few days ago is paid only after Finance has checked it with the supplier (L3-67): the run
shows the flag, and neither its approval nor its bank file goes ahead until the tick, with a reason, is recorded.
Given, when, then in each test. All names and numbers are invented."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import _headers, ledger  # noqa: F401 - fixtures
from test_orders import shop  # noqa: F401 - fixtures
from test_payments import _approve, _due_on, _file, _people, _propose, _two_suppliers
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas.calendar import pin_today
from p2p.invoices import bank_cooling, runs
from p2p.invoices.service import InvoiceError
from p2p.main import app
from p2p.masters import suppliers
from p2p.platform import users
from p2p.platform.sod import user

client = TestClient(app)
MON, TUE, WED, THU, FRI = (date(2026, 11, d) for d in (9, 10, 11, 12, 13))


def _changed(ledger_: Session, on: date | None, *, by: str | None = None) -> None:
    ledger_.execute(
        text("update supplier_bank_account set changed_on = :d, submitted_by = :b where supplier_code = 'S1'"),
        {"d": on, "b": by},
    )
    ledger_.commit()


def _run_on(ledger_: Session, run_date: date) -> tuple[str, int, int]:
    finance, approver, _ = _people(ledger_)
    _, inv_no = _two_suppliers(ledger_)
    _due_on(ledger_, inv_no, MON)
    pin_today(MON)
    return _propose(ledger_, finance, run_date), finance, approver


def test_the_first_day_a_changed_account_is_paid_is_the_setting_in_working_days_later(ledger: Session) -> None:  # noqa: F811
    # given the default of three working days, then a change on Monday is paid from Thursday and one on Thursday from
    # the Tuesday after the weekend
    assert bank_cooling.days(ledger) == 3
    assert bank_cooling.paid_from(ledger, MON, 3) == THU
    assert bank_cooling.paid_from(ledger, THU, 3) == date(2026, 11, 17)
    assert bank_cooling.paid_from(ledger, FRI, 0) == FRI


def test_a_run_dated_before_the_third_working_day_shows_the_flag_and_one_dated_on_it_does_not(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given S1's account made live on Monday
    _changed(ledger, MON)
    early, finance, _ = _run_on(ledger, WED)
    page = client.get(f"/api/payment-runs/{early}", headers=_headers(ledger.info["slug"], finance, "Finance")).json()

    flagged = page["payments"][0]["bank_changed"]
    assert (
        flagged["paid_from"] == THU.isoformat()
        and flagged["checked"] is False
        and flagged["changed_on"] == MON.isoformat()
    )
    # the flag is also in the proposal's audit row
    (entry,) = ledger.execute(text("select after from audit_event where action = 'payment_run.propose'")).scalars()
    assert [f["payment"] for f in entry["bank_changed_recently"]] == [page["payments"][0]["id"]]

    # when the run is cancelled and planned again for Thursday, then nothing is flagged
    runs.cancel(ledger, early, finance, "plan again")
    on_time = _propose(ledger, finance, THU)
    assert bank_cooling.flags(ledger, on_time) == []


def test_a_flagged_run_cannot_be_approved_or_filed_until_finance_ticks_verified_with_supplier(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    _changed(ledger, MON, by="999")
    run_no, finance, approver = _run_on(ledger, WED)
    pay_no = ledger.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one()

    with pytest.raises(InvoiceError, match="verified with supplier"):
        runs.approve_step(ledger, run_no, approver, "000000")
    with pytest.raises(InvoiceError, match="how the account was checked"):
        bank_cooling.mark_verified(ledger, run_no, pay_no, finance, "  ")

    done = bank_cooling.mark_verified(ledger, run_no, pay_no, finance, "called the number on file, Ms Rao confirmed")

    assert done == {"payment": pay_no, "checked": True}
    (entry,) = ledger.execute(
        text("select actor_id, reason, after from audit_event where action = 'payment.bank_verified'")
    ).all()
    assert entry[0] == str(finance) and "Ms Rao" in entry[1] and entry[2]["account"].startswith("****")
    with pytest.raises(InvoiceError, match="already checked"):
        bank_cooling.mark_verified(ledger, run_no, pay_no, finance, "again")
    # the run page names who checked it, and why
    page = client.get(f"/api/payment-runs/{run_no}", headers=_headers(ledger.info["slug"], finance, "Finance")).json()
    ticked = page["payments"][0]["bank_changed"]
    assert ticked["checked"] is True and ticked["checked_by_name"] and "Ms Rao" in ticked["reason"]
    _file(ledger, outbox, run_no, finance, approver)
    assert (
        ledger.execute(text("select status from payment_run where no = :r"), {"r": run_no}).scalar_one()
        == "file_generated"
    )


def test_the_bank_file_is_refused_for_an_unchecked_flagged_payment_even_when_the_run_was_approved(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given a run approved while the account was not yet recent, when the account turns out changed (stamped later),
    # then the file waits for the check
    run_no, finance, approver = _run_on(ledger, WED)
    _approve(ledger, outbox, run_no, approver)
    _changed(ledger, MON)

    with pytest.raises(InvoiceError, match="verified with supplier"):
        runs.generate_file(ledger, run_no, finance)


def test_the_person_who_entered_the_new_account_cannot_tick_it_and_the_check_can_be_turned_off(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    _changed(ledger, MON)
    run_no, finance, _ = _run_on(ledger, WED)
    pay_no = ledger.execute(text("select no from payment where run_no = :r"), {"r": run_no}).scalar_one()
    ledger.execute(
        text("update supplier_bank_account set submitted_by = :u where supplier_code = 'S1'"), {"u": str(finance)}
    )
    ledger.commit()

    with pytest.raises(InvoiceError, match="segregation of duties"):
        bank_cooling.mark_verified(ledger, run_no, pay_no, finance, "called")

    ledger.execute(
        text(
            "insert into org_setting (key, value) values ('bank_cooling_off_days', '0') on conflict (key) do update set value = '0'"
        )
    )
    ledger.commit()
    assert bank_cooling.flags(ledger, run_no) == []


def test_a_new_account_made_live_by_finance_is_stamped_but_a_suppliers_first_account_is_not(
    ledger: Session,  # noqa: F811
) -> None:
    # given S1 with no account at all, when a first account is entered and made live, then it is no change
    slug = ledger.info["slug"]
    finance, _, _ = _people(ledger)
    buyer = users.create_user(slug, f"bankbuyer{ledger.info['sfx']}@x.example", PASSWORD, "A Buyer", "Buyer")
    ledger.execute(text("update payment set bank_account_id = null"))
    ledger.execute(text("delete from supplier_bank_account where supplier_code = 'S1'"))
    ledger.commit()
    proof = suppliers.Evidence(slug, b"%PDF-1.4 a cancelled cheque", "cheque.pdf", "application/pdf")
    pin_today(MON)

    first = suppliers.submit_bank(
        ledger, slug, "S1", user(buyer), "400012345678", "SYNB0000123", "first account", channel="staff", evidence=proof
    )
    suppliers.verify_candidate(ledger, slug, "S1", first["candidate_id"], finance, "cancelled_cheque")
    assert (
        ledger.execute(text("select changed_on from supplier_bank_account where supplier_code = 'S1'")).scalar_one()
        is None
    )

    # when a second account replaces it, then it is stamped with the day it went live
    again = suppliers.submit_bank(
        ledger, slug, "S1", user(buyer), "500012345678", "SYNB0000124", "moved bank", channel="staff", evidence=proof
    )
    suppliers.verify_candidate(ledger, slug, "S1", again["candidate_id"], finance, "cancelled_cheque")
    assert (
        ledger.execute(text("select changed_on from supplier_bank_account where supplier_code = 'S1'")).scalar_one()
        == MON
    )
