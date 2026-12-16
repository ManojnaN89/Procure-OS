"""The automatic PO ledger enforces both company caps under concurrent release."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_autopilot_policy import NOW, TODAY, activate, company, made_company, policy, settings_hook  # noqa: F401

from p2p.agents import autopilot_capacity as capacity
from p2p.platform import routing

D = Decimal


def seed_usage(company, count, value):
    company.db.execute(
        text("insert into autopilot_day_usage (business_date, count, taxable) values (:day, :count, :value)"),
        {"day": TODAY, "count": count, "value": D(value)},
    )
    company.db.commit()


def usage(company, day=TODAY):
    row = company.db.execute(
        text("select count, taxable from autopilot_day_usage where business_date = :day"), {"day": day}
    ).first()
    return tuple(row) if row else (0, D("0.00"))


def reserve(company, po="PO-1", amount="50000.00", now=NOW):
    result = capacity.reserve_po_capacity(company.db, company.slug, po, 1, D(amount), now=now)
    company.db.commit()
    return result


@pytest.mark.parametrize(
    "count,total,result",
    [(19, "450000.00", "pass"), (20, "400000.00", "fail"), (9, "450000.01", "fail"), (9, "500000.00", "fail")],
)
def test_pure_the_count_and_taxable_caps_are_inclusive_and_independent(count, total, result):
    # Given the tenant's count and taxable exposure before a 50,000 release
    effective = policy()
    # When considering the release, then it fits only if both totals are within their limits.
    check = capacity._verdict(effective, TODAY, D("50000.00"), (count, D(total)), None)
    assert check.status == result


@pytest.mark.parametrize("zero", [{"daily_cap_count": 0}, {"daily_cap_value": "0.00"}])
def test_pure_either_zero_cap_blocks_even_a_zero_value_po(zero):
    # Given the company has set one of its two caps to zero
    effective = policy(**zero)
    # When releasing the first zero-value PO, then automatic capacity is still blocked.
    assert capacity._verdict(effective, TODAY, D("0"), (0, D("0")), None).status == "fail"


@pytest.mark.parametrize(
    "count,total,words",
    [
        (20, "400000.00", "Today's limit of 20 automatic orders is reached"),
        (9, "450000.01", "This order would take today's automatic orders above ₹ 5,00,000.00"),
    ],
)
def test_pure_the_stop_says_which_cap_it_is_the_number_of_orders_or_their_value(count, total, words):
    # Given a day whose count or value cap would be passed by a 50,000 order
    check = capacity._verdict(policy(), TODAY, D("50000.00"), (count, D(total)), None)
    # When the buyer reads why it stopped, then the words name that cap
    assert check.status == "fail" and check.detail == words


def test_two_workers_race_for_the_twentieth_slot_at_exactly_five_lakh(company):
    # Given 19 automatic releases and 450,000 taxable already counted
    activate(company)
    seed_usage(company, 19, "450000.00")
    start = Barrier(2)
    engine = routing.engine_for(company.slug)

    def release(po_no):
        with Session(engine) as db:
            start.wait(timeout=10)
            result = capacity.reserve_po_capacity(db, company.slug, po_no, 1, D("50000.00"), now=NOW)
            if result.allowed:
                capacity.finish_po_capacity(db, po_no, 1, disposition="commit", now=NOW)
            db.commit()
            return result

    # When two workers try to release different POs against the same day
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(release, ["PO-A", "PO-B"]))
    # Then only one wins, the ledger reaches both caps exactly, and tomorrow starts independently.
    assert sorted(result.reason_code for result in results) == ["capacity_reserved", "daily_cap"]
    assert usage(company) == (20, D("500000.00"))
    assert reserve(company, "PO-C", now=NOW + timedelta(days=1)).allowed
    assert usage(company, TODAY + timedelta(days=1)) == (1, D("50000.00"))


@pytest.mark.parametrize("count,total", [(20, "400000.00"), (9, "450000.01")])
def test_either_cap_alone_refuses_a_release_in_the_live_ledger(company, count, total):
    # Given one exhausted cap and headroom under the other
    activate(company)
    seed_usage(company, count, total)
    # When reserving the release, then it is refused and usage remains unchanged.
    assert reserve(company).reason_code == "daily_cap"
    assert usage(company) == (count, D(total))


def test_birch_uses_its_own_caps_and_apex_remains_unused(made_company, settings_hook):
    # Given the second company's own values and nine prior releases
    apex, birch = made_company(), made_company()
    activate(apex)
    activate(birch, autopilot_limit="100000.00", daily_cap_count=10, daily_cap_value="200000.00")
    seed_usage(birch, 9, "150000.00")
    # When the tenth release reaches both of Birch's caps
    assert reserve(birch, "PO-B").allowed
    # Then the eleventh fails and Apex's capacity is independent.
    assert usage(birch) == (10, D("200000.00"))
    assert reserve(birch, "PO-B-next", "0.01").reason_code == "daily_cap"
    assert usage(apex) == (0, D("0.00"))


def test_duplicate_reservation_and_finish_only_move_capacity_once(company):
    # Given two reserved versions
    activate(company)
    first = reserve(company, "PO-1")
    assert reserve(company, "PO-1") == first
    assert reserve(company, "PO-2").allowed
    # When one sends and the other is undone
    committed = capacity.finish_po_capacity(company.db, "PO-1", 1, disposition="commit", now=NOW)
    released = capacity.finish_po_capacity(company.db, "PO-2", 1, disposition="release", now=NOW)
    repeated = capacity.finish_po_capacity(company.db, "PO-2", 1, disposition="release", now=NOW)
    late_release = capacity.finish_po_capacity(company.db, "PO-1", 1, disposition="release", now=NOW)
    company.db.commit()
    # Then the undo releases one slot and a later undo cannot erase externally released usage.
    assert released == repeated and released.state == "released"
    assert committed == late_release and committed.state == "committed"
    assert usage(company) == (1, D("50000.00"))


def test_trial_and_off_use_no_new_capacity_and_off_frees_only_unsent_work(company):
    # Given a trial policy, followed by one sent and one unsent PO under a live policy
    activate(company, trial_mode=True)
    assert reserve(company, "PO-trial").outcome == "trial"
    assert usage(company) == (0, D("0.00"))
    activate(company, expected_revision=2)
    assert reserve(company, "PO-sent").allowed
    capacity.finish_po_capacity(company.db, "PO-sent", 1, disposition="commit", now=NOW)
    company.db.commit()
    assert reserve(company, "PO-unsent").allowed
    # When the off switch commits and another automated order asks for capacity
    activate(company, expected_revision=3, enabled=False)
    refused = reserve(company, "PO-off")
    # Then only the sent usage remains and the new reservation stops.
    assert refused.reason_code == "autopilot_off"
    assert usage(company) == (1, D("50000.00"))
