"""The To pay list and a run proposed from chosen invoices: the due-date groups, the flags, what holds an invoice back,
the pending bank changes, matched bank lines and the reconciliation count. Given, when, then in each test."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_advances import D, _order
from test_invoices import TODAY, _goods, _headers, _invoice, ledger  # noqa: F401 - fixtures
from test_orders import shop  # noqa: F401 - fixtures
from test_payments import _due_on, _people
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas import reconciliation as recon_rules
from p2p.formulas import to_pay as rules
from p2p.invoices import advances, bank_statement, recon_status, runs, to_pay
from p2p.invoices.service import InvoiceError
from p2p.main import app
from p2p.masters import bank_changes
from p2p.platform import proposals, users

client = TestClient(app)
FRIDAY = date(2026, 11, 6)


# ---- the due-date groups ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("due", "today", "bucket"),
    [
        (date(2026, 11, 5), FRIDAY, "overdue"),  # yesterday
        (FRIDAY, FRIDAY, "this_week"),  # today is not overdue
        (date(2026, 11, 8), FRIDAY, "this_week"),  # the coming Sunday is the last day of this week
        (date(2026, 11, 9), FRIDAY, "next_week"),  # Monday starts next week
        (date(2026, 11, 15), FRIDAY, "next_week"),  # the Sunday after
        (date(2026, 11, 16), FRIDAY, "later"),
        (date(2026, 11, 8), date(2026, 11, 8), "this_week"),  # on a Sunday, only that day is left of this week
        (date(2026, 11, 9), date(2026, 11, 8), "next_week"),
        (date(2026, 11, 2), date(2026, 11, 2), "this_week"),  # on a Monday, the whole week is ahead
        (date(2026, 11, 8), date(2026, 11, 2), "this_week"),
        (date(2026, 11, 9), date(2026, 11, 2), "next_week"),
    ],
)
def test_an_invoice_falls_in_the_group_its_due_date_and_the_day_name(due: date, today: date, bucket: str) -> None:
    # given a due date and today, when it is grouped, then the week runs Monday to Sunday and today is not overdue
    assert rules.due_bucket(due, today) == bucket


def test_the_reconciliation_month_is_the_latest_one_that_has_ended() -> None:
    # given a day in December, when the month is asked, then it is November; on 1 January it is December
    assert recon_rules.last_ended_month(date(2026, 12, 8)) == ("2026-11", date(2026, 11, 1), date(2026, 11, 30))
    assert recon_rules.last_ended_month(date(2027, 1, 1)) == ("2026-12", date(2026, 12, 1), date(2026, 12, 31))


# ---- the list ---------------------------------------------------------------------------------------


def _two_invoices(ledger_: Session) -> tuple[str, str]:
    po, _ = _goods(ledger_, qty="20", price="100")
    first = _invoice(ledger_, po, "10", "100", number="TP-1")
    second = _invoice(ledger_, po, "10", "100", number="TP-2")
    assert (first.status, second.status) == ("approved", "approved")
    ledger_.execute(text("update tds_entry set status = 'confirmed'"))  # the tax owner has confirmed what was proposed
    ledger_.commit()
    return first.no, second.no


def test_the_list_holds_every_approved_invoice_soonest_due_first_with_its_flags(ledger: Session) -> None:
    # given two approved invoices, one a small supplier's, one bank account just changed, when the list is read,
    # then it is sorted by due date and each row carries its group, amount, tax and flags
    first, second = _two_invoices(ledger)
    _due_on(ledger, first, date(2026, 11, 20))
    _due_on(ledger, second, date(2026, 11, 7))
    ledger.execute(text("update supplier set msme_category = 'small' where code = 'S1'"))
    ledger.execute(
        text(
            "insert into supplier_bank_candidate (supplier_code, account_no, ifsc, submitted_by, channel, reason, status, "
            "decided_at) values ('S1', '5555', 'HDFC0000002', '1', 'staff', 'new bank', 'live', now())"
        )
    )
    ledger.commit()

    listing = to_pay.to_pay(ledger, TODAY)

    rows = listing["rows"]
    assert [r["invoice"] for r in rows] == [second, first]
    assert [r["bucket"] for r in rows] == ["this_week", "later"]
    assert rows[0]["amount"] > 0 and rows[0]["hold"] is None and rows[0]["number"] == "TP-2"
    assert rows[0]["bank_changed_on"] is not None and rows[0]["small"] is True
    assert rows[0]["small_days_left"] == (rows[0]["small_deadline"] - TODAY).days
    assert listing["run_date"] == TODAY


def test_an_invoice_that_cannot_be_paid_now_is_listed_with_the_reason(ledger: Session) -> None:
    # given an approved invoice whose payment is blocked, when the list is read, then it stays on the list on hold
    first, _ = _two_invoices(ledger)
    ledger.execute(
        text("update invoice set payment_block = 'manual', block_reason = 'price above the order' where no = :n"),
        {"n": first},
    )
    ledger.commit()

    row = next(r for r in to_pay.to_pay(ledger, TODAY)["rows"] if r["invoice"] == first)

    assert row["hold"] == "Price above the order"


def test_a_run_is_dated_on_the_next_working_day_when_today_is_a_holiday(ledger: Session) -> None:
    # given Saturday, when the run date is asked, then it is Monday
    assert to_pay.run_date(ledger, date(2026, 11, 7)) == date(2026, 11, 9)


# ---- a run from chosen invoices ---------------------------------------------------------------------


def test_a_run_takes_only_the_invoices_chosen_even_when_the_other_is_not_due_yet(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given two approved invoices, one due next month, when Finance names the later one, then the run holds only it
    finance, _, _ = _people(ledger)
    first, second = _two_invoices(ledger)
    _due_on(ledger, first, date(2026, 12, 20))
    _due_on(ledger, second, TODAY)

    made = runs.propose_run(ledger, TODAY, finance, invoice_nos=[first])

    assert runs.run_invoices(ledger, made["run"]) == [first]
    assert ledger.execute(text("select in_run from invoice where no = :n"), {"n": second}).scalar() is None


def test_a_choice_of_nothing_or_of_an_invoice_that_is_held_is_refused(ledger: Session) -> None:
    # given a blocked invoice, when it is chosen or the choice is empty, then no run is made
    finance, _, _ = _people(ledger)
    first, _ = _two_invoices(ledger)
    ledger.execute(
        text("update invoice set payment_block = 'manual', block_reason = 'price' where no = :n"), {"n": first}
    )
    ledger.commit()

    with pytest.raises(InvoiceError, match="choose at least one"):
        runs.propose_run(ledger, TODAY, finance, invoice_nos=[])
    with pytest.raises(InvoiceError, match=f"{first} cannot be paid in a run"):
        runs.propose_run(ledger, TODAY, finance, invoice_nos=[first])
    assert ledger.execute(text("select count(*) from payment_run")).scalar() == 0


def test_the_api_lists_what_to_pay_and_proposes_the_chosen_invoices_for_a_payer_only(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given two approved invoices, when Finance reads the list and proposes one, then the run holds that one;
    # a login with no payment permission can neither read the list nor propose
    finance, _, ap = _people(ledger)
    first, second = _two_invoices(ledger)
    slug = ledger.info["slug"]
    h_fin = _headers(slug, finance, "Finance")
    nobody = users.create_user(slug, f"np{ledger.info['sfx']}@x.example", PASSWORD, "A Requester", "Requester")
    h_none = _headers(slug, nobody, "Requester")

    listing = client.get("/api/payment-runs/to-pay", headers=h_fin)
    assert listing.status_code == 200, listing.text
    assert {r["invoice"] for r in listing.json()["rows"]} == {first, second}
    assert client.get("/api/payment-runs/to-pay", headers=h_none).status_code == 403
    assert client.post("/api/payment-runs", json={"invoices": [first]}, headers=h_none).status_code == 403
    assert client.post("/api/payment-runs", json={"invoices": "all"}, headers=h_fin).status_code == 422
    assert client.post("/api/payment-runs", json={"invoices": []}, headers=h_fin).status_code == 409

    proposed = client.post("/api/payment-runs", json={"invoices": [first]}, headers=h_fin)

    assert proposed.status_code == 200
    page = client.get(f"/api/payment-runs/{proposed.json()['run']}", headers=h_fin).json()
    assert [i["id"] for p in page["payments"] for i in p["invoices"]] == [first]
    runs_list = client.get("/api/payment-runs", headers=h_fin).json()
    assert [(r["id"], r["invoices"]) for r in runs_list] == [(proposed.json()["run"], 1)]


# ---- bank changes -----------------------------------------------------------------------------------


def test_a_pending_bank_change_shows_the_account_in_force_and_whether_the_call_back_was_made(ledger: Session) -> None:
    # given a pending change for S1 with a call-back recorded, when the list is read, then both accounts are masked
    ledger.execute(
        text(
            "insert into supplier_bank_candidate (supplier_code, account_no, ifsc, submitted_by, channel, reason, status) "
            "values ('S1', '77770001', 'HDFC0000002', '1', 'staff', 'moved bank', 'pending')"
        )
    )
    cid = ledger.execute(text("select max(id) from supplier_bank_candidate")).scalar_one()
    ledger.execute(
        text(
            "insert into audit_event (actor_type, actor_id, action, entity, entity_id, after) values "
            "('user', '1', 'supplier.bank_callback', 'supplier_bank_candidate', :i, cast(:a as jsonb))"
        ),
        {"i": str(cid), "a": '{"spoke_to": "Accounts"}'},
    )
    ledger.commit()

    (row,) = bank_changes.pending(ledger)

    assert row["supplier_code"] == "S1" and row["new_account"] == "****0001" and row["old_account"].startswith("****")
    assert row["callback_at"] is not None
    assert "77770001" not in str(row)


# ---- bank lines and the monthly count ---------------------------------------------------------------


def test_matched_bank_lines_are_listed_apart_from_open_ones(ledger: Session) -> None:
    # given a matched and an open bank line, when each list is read, then each holds its own
    ledger.execute(
        text(
            "insert into bank_statement_line (line_key, row_no, value_date, amount, status, imported_by, direction) values "
            "('k1', 1, '2026-10-20', 100, 'matched', '1', 'debit'), ('k2', 2, '2026-10-21', 50, 'open', '1', 'debit')"
        )
    )
    ledger.commit()

    assert [r["amount"] for r in bank_statement.matched_lines(ledger)] == [100]
    assert [r["amount"] for r in bank_statement.open_lines(ledger)] == [50]


def test_the_month_counts_a_check_done_only_when_there_is_something_checked_and_nothing_open(ledger: Session) -> None:
    # given October with a bank statement whose only line is matched, when the count is read on 6 Nov, then only the
    # bank check is done; with an open line dated in October it is not
    ledger.execute(
        text(
            "insert into bank_statement_line (line_key, row_no, value_date, amount, status, imported_by, direction) values "
            "('m1', 1, '2026-10-20', 100, 'matched', '1', 'debit')"
        )
    )
    ledger.commit()

    done = recon_status.status(ledger, TODAY)
    assert done["period"] == "2026-10" and done["total"] == 4
    assert {c["key"]: c["done"] for c in done["checks"]} == {
        "statements": False,
        "gst": False,
        "goods": True,
        "bank": True,
    }
    assert done["done"] == 2

    ledger.execute(
        text(
            "insert into bank_statement_line (line_key, row_no, value_date, amount, status, imported_by, direction) values "
            "('o1', 2, '2026-10-25', 5, 'open', '1', 'debit')"
        )
    )
    ledger.commit()
    assert {c["key"]: c["done"] for c in recon_status.status(ledger, TODAY)["checks"]}["bank"] is False


# ---- the API around them ----------------------------------------------------------------------------


def test_the_api_lists_bank_changes_and_names_the_ways_to_verify_one_for_finance_only(
    ledger: Session,
) -> None:
    # given a pending change entered by someone else, when Finance reads the list and the review, then the account is
    # masked and the review names how it may be verified; a login with no payment permission gets neither
    from p2p.masters import suppliers

    finance, _, _ = _people(ledger)
    ledger.execute(
        text(
            "insert into supplier_bank_candidate (supplier_code, account_no, ifsc, submitted_by, channel, reason, status) "
            "values ('S1', '77770001', 'HDFC0000002', '1', 'staff', 'moved bank', 'pending')"
        )
    )
    candidate = ledger.execute(text("select max(id) from supplier_bank_candidate")).scalar_one()
    ledger.commit()
    slug = ledger.info["slug"]
    h_fin = _headers(slug, finance, "Finance")
    nobody = users.create_user(slug, f"bc{ledger.info['sfx']}@x.example", PASSWORD, "A Requester", "Requester")
    h_none = _headers(slug, nobody, "Requester")

    listing = client.get("/api/supplier-bank-changes", headers=h_fin)
    assert listing.status_code == 200
    assert [(r["supplier_code"], r["new_account"], r["callback_at"]) for r in listing.json()] == [
        ("S1", "****0001", None)
    ]
    assert client.get("/api/supplier-bank-changes", headers=h_none).status_code == 403
    review = client.get(f"/api/vendors/S1/bank-review/{candidate}", headers=h_fin)
    assert review.status_code == 200
    assert review.json()["methods"] == suppliers.verification_methods(ledger) != []


def test_the_reconciliation_api_gives_the_monthly_count_and_the_matched_lines_to_readers_only(
    ledger: Session,
) -> None:
    # given Finance and a login with no payment or invoice permission, when each reads the count and matched lines,
    # then Finance gets them and the other is refused
    finance, _, _ = _people(ledger)
    slug = ledger.info["slug"]
    h_fin = _headers(slug, finance, "Finance")
    nobody = users.create_user(slug, f"rc{ledger.info['sfx']}@x.example", PASSWORD, "A Requester", "Requester")
    h_none = _headers(slug, nobody, "Requester")

    status = client.get("/api/reconciliation/status", headers=h_fin)
    assert status.status_code == 200 and status.json()["period"] == "2026-10" and status.json()["total"] == 4
    assert client.get("/api/reconciliation/bank-lines/matched", headers=h_fin).json() == []
    assert client.get("/api/reconciliation/status", headers=h_none).status_code == 403
    assert client.get("/api/reconciliation/bank-lines/matched", headers=h_none).status_code == 403


def test_an_approved_advance_is_listed_and_paid_in_a_run_of_its_own_by_the_api(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # given an approved advance of 11,505.00 on an acknowledged order, when the list is read, then it is a row of its
    # own; when Finance proposes only that advance, then the run holds that one advance payment and no invoice
    finance, approver, _ = _people(ledger)
    po_no, _ = _order(ledger)
    asked = advances.request(ledger, po_no, finance, pct=D("30"), reason="material")
    proposals.approve(ledger, int(asked["proposal"]), approver)
    slug = ledger.info["slug"]
    h_fin = _headers(slug, finance, "Finance")

    (row,) = [r for r in to_pay.to_pay(ledger, TODAY)["rows"] if r["kind"] == "advance"]
    assert (row["po_no"], row["amount"], row["invoice"], row["hold"]) == (po_no, D("11505.00"), None, None)
    proposed = client.post("/api/payment-runs", json={"advances": [po_no]}, headers=h_fin)

    assert proposed.status_code == 200, proposed.text
    page = client.get(f"/api/payment-runs/{proposed.json()['run']}", headers=h_fin).json()
    assert [(p["kind"], p["po_no"], p["amount"]) for p in page["payments"]] == [("advance", po_no, "11505.00")]
