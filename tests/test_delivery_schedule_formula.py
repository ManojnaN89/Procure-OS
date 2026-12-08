"""A line's delivery schedule against its receipts: receipts fill the earliest promise first, a slot is short only once
its day has come, and what arrives beyond the last slot belongs to none."""

from datetime import date
from decimal import Decimal as D

from p2p.formulas.delivery_schedule import LATE, NOT_DUE, PART, RECEIVED, SHORT, Promise, Receipt, schedule

TODAY = date(2026, 12, 8)
FIRST, SECOND = date(2026, 12, 8), date(2026, 12, 15)


def test_a_receipt_short_of_a_slot_due_today_is_short_and_the_next_slot_is_not_due() -> None:
    slots = schedule(
        [Promise(SECOND, D("300")), Promise(FIRST, D("300"))],  # given in the wrong order on purpose
        [Receipt("GRN-1", TODAY, D("280"))],
        today=TODAY,
    )
    assert [(s.on, s.state, s.short, s.received_qty) for s in slots] == [
        (FIRST, SHORT, D("20"), D("280")),
        (SECOND, NOT_DUE, D("0"), D("0")),
    ]
    assert slots[0].received[0].ref == "GRN-1"


def test_receipts_spill_into_the_next_slot_once_the_first_is_full() -> None:
    slots = schedule(
        [Promise(FIRST, D("300")), Promise(SECOND, D("300"))],
        [Receipt("GRN-1", TODAY, D("250")), Receipt("GRN-2", TODAY, D("100"))],
        today=TODAY,
    )
    assert [(s.state, s.received_qty) for s in slots] == [(RECEIVED, D("300")), (PART, D("50"))]
    assert [(r.ref, r.qty) for r in slots[0].received] == [("GRN-1", D("250")), ("GRN-2", D("50"))]


def test_a_slot_whose_day_has_gone_with_nothing_received_is_late() -> None:
    assert schedule([Promise(date(2026, 12, 7), D("5"))], [], today=TODAY)[0].state == LATE


def test_a_slot_due_today_with_nothing_received_is_not_yet_late() -> None:
    assert schedule([Promise(TODAY, D("5"))], [], today=TODAY)[0].state == NOT_DUE


def test_a_part_received_slot_before_its_day_is_in_progress_not_short() -> None:
    slot = schedule([Promise(SECOND, D("10"))], [Receipt("GRN-1", TODAY, D("4"))], today=TODAY)[0]
    assert (slot.state, slot.short) == (PART, D("0"))


def test_the_exact_quantity_covers_the_slot_and_excess_belongs_to_none() -> None:
    slots = schedule([Promise(FIRST, D("10"))], [Receipt("GRN-1", TODAY, D("12"))], today=TODAY)
    assert (slots[0].state, slots[0].received_qty) == (RECEIVED, D("10"))


def test_a_slot_without_a_date_is_last_and_never_late() -> None:
    slots = schedule([Promise(None, D("5")), Promise(FIRST, D("5"))], [], today=date(2027, 1, 1))
    assert [(s.on, s.state) for s in slots] == [(FIRST, LATE), (None, NOT_DUE)]


def test_no_promises_is_no_schedule() -> None:
    assert schedule([], [Receipt("GRN-1", TODAY, D("1"))], today=TODAY) == []
