"""The price variance of an order line against its named reference: the order of references, the arithmetic to the
paisa and to one place of percent, and the boundaries (equal price, no reference, a zero reference)."""

from datetime import date
from decimal import Decimal as D

from p2p.formulas.po_variance import (
    CONTRACT,
    ESTIMATE,
    LAST_PAID,
    Reference,
    line_variance,
    pick_reference,
    total_variance,
)

PAID = (D("36.00"), date(2026, 10, 14))


def test_the_contract_price_is_the_reference_when_there_is_one() -> None:
    assert pick_reference(D("34.50"), PAID, D("40")) == Reference(CONTRACT, D("34.50"))


def test_the_last_price_paid_is_next_and_carries_its_date() -> None:
    assert pick_reference(None, PAID, D("40")) == Reference(LAST_PAID, D("36.00"), date(2026, 10, 14))


def test_the_estimate_is_the_last_resort_and_nothing_priced_is_no_reference() -> None:
    assert pick_reference(None, None, D("40")) == Reference(ESTIMATE, D("40"))
    assert pick_reference(None, None, None) is None
    assert pick_reference(D("0"), (D("0"), date(2026, 10, 14)), D("0")) is None  # a zero price is no price


def test_a_price_below_the_reference_is_a_negative_variance_per_unit_and_in_percent() -> None:
    v = line_variance(D("600"), D("35.00"), Reference(LAST_PAID, D("36.00"), date(2026, 10, 14)))
    assert (v.per_unit, v.amount, v.pct) == (D("-1.0000"), D("-600.00"), D("-2.8"))


def test_a_price_above_the_reference_is_positive() -> None:
    v = line_variance(D("80"), D("456.00"), Reference(LAST_PAID, D("448.00")))
    assert (v.per_unit, v.amount, v.pct) == (D("8.0000"), D("640.00"), D("1.8"))


def test_the_same_price_has_no_variance() -> None:
    v = line_variance(D("10"), D("35.00"), Reference(CONTRACT, D("35.00")))
    assert (v.per_unit, v.amount, v.pct) == (D("0.0000"), D("0.00"), D("0.0"))


def test_the_amount_is_rounded_to_the_paisa_half_up_and_the_percent_to_one_place() -> None:
    # 3 x 0.3333 = 0.9999 -> 1.00; 0.1667 / 12.5 = 1.3336% -> 1.3
    v = line_variance(D("3"), D("12.6667"), Reference(ESTIMATE, D("12.5")))
    assert (v.amount, v.pct) == (D("0.50"), D("1.3"))
    # a half paisa rounds up: 1 x 0.005 = 0.005 -> 0.01
    assert line_variance(D("1"), D("1.005"), Reference(ESTIMATE, D("1"))).amount == D("0.01")


def test_a_fraction_of_a_unit_still_measures() -> None:
    assert line_variance(D("0.5"), D("11"), Reference(ESTIMATE, D("10"))).amount == D("0.50")


def test_the_total_is_the_sum_of_the_lines_and_its_percent_is_of_the_reference_value() -> None:
    first = line_variance(D("600"), D("35.00"), Reference(LAST_PAID, D("36.00")))
    second = line_variance(D("80"), D("456.00"), Reference(LAST_PAID, D("448.00")))
    amount, pct = total_variance([(D("600"), first), (D("80"), second)])
    assert amount == D("40.00")
    assert pct == D("0.1")  # 40 / (21600 + 35840)


def test_a_total_of_nothing_has_no_percent() -> None:
    assert total_variance([]) == (D("0"), None)
