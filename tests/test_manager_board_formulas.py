from datetime import date, timedelta
from decimal import Decimal

from p2p.formulas import approvals as rules
from p2p.formulas import boards
from p2p.formulas.calendar import BusinessCalendar

D = Decimal
TODAY = date(2026, 11, 6)  # a Friday
CAL = BusinessCalendar.of()


def test_a_delivery_three_working_days_late_is_escalated_and_two_is_not() -> None:
    two = date(2026, 11, 4)  # Wednesday: Thursday and Friday have passed
    three = date(2026, 11, 3)  # Tuesday
    assert not boards.delivery_escalated(two, None, None, TODAY, CAL, None)
    assert boards.delivery_escalated(three, None, None, TODAY, CAL, None)


def test_a_late_delivery_that_feeds_a_build_within_ten_days_is_escalated_at_any_lateness() -> None:
    due = TODAY - timedelta(days=1)
    assert boards.delivery_escalated(due, None, None, TODAY, CAL, TODAY + timedelta(days=10))
    assert not boards.delivery_escalated(due, None, None, TODAY, CAL, TODAY + timedelta(days=11))
    assert not boards.delivery_escalated(due, None, None, TODAY, CAL, None)


def test_a_delivery_promised_after_it_is_needed_is_escalated_only_when_a_build_waits_for_it() -> None:
    need = TODAY + timedelta(days=5)
    promised = need + timedelta(days=2)
    assert boards.delivery_escalated(need, promised, need, TODAY, CAL, TODAY + timedelta(days=9))
    assert not boards.delivery_escalated(need, promised, need, TODAY, CAL, None)
    assert not boards.delivery_escalated(need, need, need, TODAY, CAL, TODAY + timedelta(days=9))  # on time


def test_a_budget_needs_attention_from_exactly_the_warning_share() -> None:
    warn = D(90)  # the company's one warning share (budget_warn_pct)
    assert not boards.budget_needs_attention(D("899.99"), D("1000"), warn)
    assert boards.budget_needs_attention(D("900"), D("1000"), warn)
    assert boards.budget_needs_attention(D("1200"), D("1000"), warn)  # over the budget still counts
    assert not boards.budget_needs_attention(D("10"), D("0"), warn)  # no budget to measure against


def test_the_budget_left_after_a_request_can_go_below_zero_and_the_tightest_level_decides() -> None:
    assert rules.budget_left_after(D("1000"), D("300"), D("800")) == D("-100.00")
    loose = {"budget": D("10000"), "committed": D("0"), "requested": D("500")}
    tight = {"budget": D("1000"), "committed": D("500"), "requested": D("400")}
    assert rules.tightest([loose, tight]) is tight
    assert rules.tightest([]) is None
    assert rules.tightest([{"budget": D("0"), "committed": D("0"), "requested": D("5")}]) is None


def test_the_budget_left_counts_what_is_spent_once_because_committed_already_includes_it() -> None:
    # given a budget of 1,000 with 200 spent and 300 held by other documents, the check stores committed = 500
    assert rules.budget_left_after(D("1000"), D("500"), D("100")) == D("400.00")  # not 200, as with spent taken twice


def test_a_request_that_uses_exactly_the_budget_left_is_not_over_and_one_paisa_more_is() -> None:
    assert rules.budget_left_after(D("1000"), D("500"), D("500")) == D("0.00")
    assert rules.budget_left_after(D("1000"), D("500"), D("500.01")) == D("-0.01")


def test_a_request_is_safe_in_bulk_only_with_every_budget_fine_and_every_line_priced_from_a_reference() -> None:
    assert rules.request_within_policy(["ok", "ok"], ["contract CNT-1", "last price paid on PO-1"])
    assert not rules.request_within_policy(["ok", "warn"], ["contract CNT-1"])
    assert not rules.request_within_policy(["ok"], ["contract CNT-1", "standard price"])
    assert not rules.request_within_policy(["ok"], [None])


def test_the_reason_a_decision_is_with_you_reads_the_rule_band_without_a_rule_code() -> None:
    # the plain words of 11 Dec: short amounts, the rule code apart (approvals.rules.short_band)
    from p2p.approvals.rules import short_band  # noqa: PLC0415

    assert short_band(Decimal("100000.01"), Decimal("999999999.00")) == "Above ₹1 L"
    assert short_band(Decimal(0), Decimal("25000.00")) == "Up to ₹25,000"
