"""The Finance dashboard and the invoice queues behind it: four cards that count (no amounts, no sentence), the table
of what falls due by week, the side-menu badges that read the same figures, and the words of a held invoice.

The business day is pinned to Friday 6 November 2026 (conftest).
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_home_boards import _figure, _invoice, _person
from test_orders import _headers
from test_sourcing import db  # noqa: F401 - fixtures

from p2p.formulas import boards as rules
from p2p.formulas import invoice_holds as holds
from p2p.main import app
from p2p.platform import boards

TODAY = date(2026, 11, 6)  # a Friday
client = TestClient(app)


# ---- the table of what falls due ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("due", "slot"),
    [
        (TODAY - timedelta(days=1), "overdue"),
        (TODAY, "week"),  # today is still this week, not overdue
        (date(2026, 11, 8), "week"),  # the Sunday that closes the week
        (date(2026, 11, 9), "next"),  # Monday
        (date(2026, 11, 15), "next"),  # the Sunday after
        (date(2026, 11, 16), "later"),
    ],
)
def test_a_pay_by_date_falls_in_overdue_this_week_next_week_or_later(due: date, slot: str) -> None:
    assert rules.due_slot(due, TODAY) == slot


# ---- the words of the queues ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "queue"),
    [
        ("received", "new"), ("matched", "new"), ("awaiting_authorisation", "new"), ("awaiting_approval", "new"),
        ("blocked", "hold"), ("approved", "other"), ("paid", "other"), ("cancelled", "other"),
    ],
)  # fmt: skip
def test_an_invoice_sits_in_the_new_queue_the_hold_queue_or_neither(status: str, queue: str) -> None:
    assert holds.queue_of(status) == queue


@pytest.mark.parametrize(
    ("fix", "who"),
    [
        ("credit_note", "Supplier"), ("corrected_invoice", "Supplier"), ("wait_for_receipt", "Store"),
        ("wait_for_confirmation", "Requester"), ("request_release", "Manager"), (None, "Finance"),
    ],
)  # fmt: skip
def test_a_held_invoice_waits_for_whoever_its_next_step_needs(fix: str | None, who: str) -> None:
    assert holds.waiting_for(fix) == who


def test_a_release_proposal_waits_for_the_manager_and_a_duplicate_for_finance_itself() -> None:
    assert holds.waiting_for("corrected_invoice", release_pending=True) == "Manager"
    assert holds.waiting_for(None, duplicate=True) == "Finance"


def test_a_hold_reads_in_words_and_an_unknown_cause_keeps_the_stored_text() -> None:
    assert holds.hold_words("price_mismatch") == "Price above the order"
    assert holds.hold_words("qty_mismatch") == "Quantity above received"
    assert holds.hold_words("duplicate") == "Possible duplicate"
    assert holds.hold_words("something_new", "Stored text") == "Stored text"


def _flags(**over: Any) -> list[dict[str, str]]:
    base: dict[str, Any] = {
        "duplicate_of": None, "suspect_of": None, "msme_deadline": None, "status": "approved", "today": TODAY, "warn_days": 7,
    }  # fmt: skip
    return holds.invoice_flags(over.pop("matches", []), **(base | over))


def test_flags_name_only_what_is_wrong_with_the_figures_the_match_gave() -> None:
    price = {"reasons": ["price_variance"], "basis": {"rate_pct": Decimal("3.50"), "price_pct_limit": Decimal("2.00")}}
    qty = {"reasons": ["qty_over_received"], "qty_var": "6", "basis": {}}
    assert _flags() == []  # a clean invoice has no flags
    assert [f["text"] for f in _flags(matches=[price, qty])] == [
        "Price above the order by 3.5% (allowed 2%)",
        "Quantity above received by 6",
    ]
    assert (
        _flags(matches=[{"reasons": ["irn_missing"]}, {"reasons": ["irn_missing"]}])[0]["text"] == "E-invoice missing"
    )
    assert _flags(suspect_of="PI-1")[0]["text"] == "Possible duplicate of PI-1"


@pytest.mark.parametrize(
    ("deadline", "tone"),
    [
        (TODAY - timedelta(days=2), "red"),  # past the legal limit
        (TODAY, "red"),
        (TODAY + timedelta(days=7), "amber"),  # exactly the warning days
        (TODAY + timedelta(days=8), None),  # one day outside them
    ],
)
def test_a_small_suppliers_deadline_is_flagged_inside_the_warning_days(deadline: date, tone: str | None) -> None:
    flags = _flags(msme_deadline=deadline)
    assert [f["tone"] for f in flags] == ([tone] if tone else [])
    assert _flags(msme_deadline=deadline, status="paid") == []  # nothing to warn about once it is paid


def test_the_amount_against_the_order_is_the_taxable_value_above_the_order_price() -> None:
    assert holds.order_difference(Decimal("1060"), [Decimal("1000")]) == Decimal("60")
    assert holds.order_difference(Decimal("900"), [Decimal("500"), Decimal("500")]) == Decimal("-100")
    assert holds.order_difference(Decimal("900"), [Decimal("500"), None]) is None  # a line with no order price
    assert holds.order_difference(Decimal("900"), []) is None


# ---- the board on a company -----------------------------------------------------------------------------------------


def _approved(db: Session, no: str, supplier: str, pay_by: date, total: str = "1000.00") -> None:
    """An approved invoice a run could pay: booked, with a due date, from a supplier whose bank account is verified."""
    _invoice(db, no, supplier, TODAY - timedelta(days=3), total)
    db.execute(
        text(
            "insert into supplier_bank_account (supplier_code, account_no, verified) "
            "select :s, '0000', true where not exists (select 1 from supplier_bank_account where supplier_code = :s)"
        ),
        {"s": supplier},
    )
    db.execute(text("update invoice set due_date = :d, pay_by = :d where no = :n"), {"n": no, "d": pay_by})


def test_the_four_cards_count_new_held_to_pay_and_runs_and_carry_no_amount(db: Session) -> None:  # noqa: F811
    # Given a new invoice, two held ones, an approved one due Monday, a proposed run, a run with its file, a failed payment
    finance = _person(db, "Finance")
    _invoice(db, "PI-NEW", "S1", TODAY, "100.00", "received")
    _invoice(db, "PI-H1", "S1", TODAY, "200.00", "blocked")
    _invoice(db, "PI-H2", "S2", TODAY, "300.00", "blocked")
    _approved(db, "PI-DUE", "S3", TODAY + timedelta(days=3))
    for no, status in (("RUN-1", "proposed"), ("RUN-2", "file_generated"), ("RUN-3", "paid")):
        db.execute(
            text("insert into payment_run (no, run_date, proposed_by, status) values (:n, :d, :u, :s)"),
            {"n": no, "d": TODAY, "u": str(finance.user_id), "s": status},
        )
    db.execute(
        text(
            "insert into payment (no, run_no, supplier_code, amount, status) values ('PAY-F', 'RUN-3', 'S1', 50, 'failed')"
        )
    )
    db.commit()

    # When finance opens its board
    board = boards.build(db, finance, "finance")

    # Then there is no sentence, the cards read in the agreed words, and each value is a plain count
    assert board["headline"] == "" and board["recommendations"] == []
    assert [k["label"] for k in board["kpis"]] == ["New invoices", "Held invoices", "Due for payment", "Payment runs"]
    assert [k["value"] for k in board["kpis"]] == [
        "1",
        "2",
        "0",
        "3",
    ]  # PI-DUE is due next week; 1 proposed + 1 file + 1 failed
    runs = _figure(board, "runs")
    assert runs["sub"] == "1 waiting for approval · 1 bank file to send · 1 failed" and runs["tone"] == "red"
    assert (
        _figure(board, "blocked")["href"] == "#/invoices?tab=hold"
        and _figure(board, "to-check")["href"] == "#/invoices?tab=new"
    )


def test_a_run_whose_payment_the_bank_sent_back_is_counted_once_as_failed_not_as_a_file_to_send(db: Session) -> None:  # noqa: F811
    # Given a run with its bank file whose only payment came back failed, and a second run with its file still to send
    finance = _person(db, "Finance")
    for no in ("RUN-A", "RUN-B"):
        db.execute(
            text("insert into payment_run (no, run_date, proposed_by, status) values (:n, :d, :u, 'file_generated')"),
            {"n": no, "d": TODAY, "u": str(finance.user_id)},
        )
    db.execute(
        text(
            "insert into payment (no, run_no, supplier_code, amount, status) values ('PAY-A', 'RUN-A', 'S1', 50, 'failed')"
        )
    )
    db.commit()

    # When finance opens its board
    board = boards.build(db, finance, "finance")

    # Then the failed run is one item (its payment), and only the other run is a file to send
    runs = _figure(board, "runs")
    assert (runs["value"], runs["sub"]) == ("2", "1 bank file to send · 1 failed")
    titles = {r["record"]: r["title"] for r in board["queue"] if r["record"] in ("RUN-A", "RUN-B", "PAY-A")}
    assert set(titles) == {"PAY-A", "RUN-B"} and titles["RUN-B"] == "Payment run with its bank file to send"


def test_the_menu_badges_and_tab_counts_are_the_cards_own_figures(db: Session) -> None:  # noqa: F811
    finance = _person(db, "Finance")
    _invoice(db, "PI-NEW", "S1", TODAY, "100.00", "awaiting_approval")
    _invoice(db, "PI-H1", "S1", TODAY, "200.00", "blocked")
    _approved(db, "PI-DUE", "S3", TODAY)
    db.commit()

    counts = client.get(
        "/api/workspace/finance-menu-counts", headers=_headers(finance.slug, finance.user_id, "Finance")
    ).json()
    cards = {k["key"]: int(k["value"]) for k in boards.build(db, finance, "finance")["kpis"]}
    listed = client.get("/api/invoices", headers=_headers(finance.slug, finance.user_id, "Finance")).json()

    assert counts["new"] == cards["to-check"] == sum(r["queue"] == "new" for r in listed) == 1
    assert counts["hold"] == cards["blocked"] == sum(r["queue"] == "hold" for r in listed) == 1
    assert counts["invoices"] == counts["new"] + counts["hold"]
    assert counts["to_pay"] == cards["to-pay"] and counts["runs"] == cards["runs"]
    assert counts["payments"] == counts["to_pay"] + counts["runs"]


def test_the_to_pay_card_counts_to_the_run_day_when_the_company_sets_one_and_to_sunday_when_not(db: Session) -> None:  # noqa: F811
    # Given invoices due yesterday, on Thursday 12 Nov, on Friday 13 Nov and on Sunday 8 Nov
    finance = _person(db, "Finance")
    _approved(db, "PI-LATE", "S1", TODAY - timedelta(days=1))
    _approved(db, "PI-SUN", "S2", date(2026, 11, 8))
    _approved(db, "PI-THU", "S3", date(2026, 11, 12))
    _approved(db, "PI-FRI", "S1", date(2026, 11, 13))
    db.commit()

    # When the company has no run day: the week to Sunday
    without = _figure(boards.build(db, finance, "finance"), "to-pay")
    # And when it has set Thursday
    db.execute(
        text(
            "insert into org_setting (key, value) values ('payment_run_day', 'Thursday') on conflict (key) do update set value = excluded.value"
        )
    )
    db.commit()
    with_day = _figure(boards.build(db, finance, "finance"), "to-pay")

    assert (without["label"], without["value"]) == ("Due for payment", "2")  # yesterday's and Sunday's
    assert (with_day["label"], with_day["value"]) == ("Due for payment", "3")  # and Thursday's, not Friday's
    assert with_day["sub"] == "This week · 1 invoice overdue"  # no run-day label


def test_payments_due_by_week_counts_each_invoice_once_and_shows_zero_rows(db: Session) -> None:  # noqa: F811
    finance = _person(db, "Finance")
    _approved(db, "PI-LATE", "S1", TODAY - timedelta(days=2), "100.00")
    _approved(db, "PI-NOW", "S2", TODAY, "200.00")
    _approved(db, "PI-NEXT", "S3", date(2026, 11, 12), "300.00")
    _approved(db, "PI-FAR", "S1", date(2026, 12, 20), "400.00")
    db.commit()

    chart = next(c for c in boards.build(db, finance, "finance")["charts"] if c["key"] == "due-weeks")

    assert chart["kind"] == "table" and chart["empty"] == ""
    assert [(r["label"], r["count"]) for r in chart["rows"]] == [
        ("Overdue", 1),
        ("This week", 1),
        ("Next week", 1),
        ("Later", 1),
    ]
    assert [r["tone"] for r in chart["rows"]] == ["red", "", "", ""]
    assert sum(Decimal(r["amount"]) for r in chart["rows"]) == Decimal("1000.00")


def test_a_held_invoice_names_its_reason_in_words_and_who_it_waits_for(db: Session) -> None:  # noqa: F811
    finance = _person(db, "Finance")
    _invoice(db, "PI-DUP", "S1", TODAY, "100.00", "blocked")
    db.execute(text("update invoice set payment_block = 'duplicate' where no = 'PI-DUP'"))
    db.commit()

    (row,) = (r for r in client.get("/api/invoices", headers=_headers(finance.slug, finance.user_id, "Finance")).json())

    assert row["queue"] == "hold" and row["to_check"] is False
    assert row["block_why"]["words"] == "Possible duplicate" and row["block_why"]["waiting_for"] == "Finance"
