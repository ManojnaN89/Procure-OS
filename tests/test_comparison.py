"""Comparing quotes: landed cost, the split of freight over lines, and the 'too good to be true' price question."""

from decimal import Decimal

import pytest

from p2p.formulas import comparison as c

D = Decimal


@pytest.mark.parametrize(
    ("total", "shares", "expected"),
    [
        ("100", ["1", "1", "1"], ["33.34", "33.33", "33.33"]),  # the odd paisa goes to the first of equal remainders
        ("100", ["500", "300", "200"], ["50.00", "30.00", "20.00"]),
        ("10.01", ["1", "2"], ["3.34", "6.67"]),
        ("0", ["5", "5"], ["0.00", "0.00"]),
        ("9", ["0", "0", "0"], ["3.00", "3.00", "3.00"]),  # nothing to go by: split evenly
        ("50", ["4000"], ["50.00"]),
    ],
)
def test_freight_is_split_over_lines_by_value_and_always_adds_up_exactly(
    total: str, shares: list[str], expected: list[str]
) -> None:
    parts = c.allocate(D(total), [D(s) for s in shares])

    assert [str(p) for p in parts] == expected
    assert sum(parts) == D(total)


def test_nothing_to_split_over_is_an_empty_split() -> None:
    assert c.allocate(D("10"), []) == []


def test_landed_cost_is_price_plus_its_share_of_charges_plus_gst_on_both() -> None:
    landed = c.landed_cost(D("1000.00"), D("50.00"), D("18"))

    assert (landed.value, landed.charges, landed.tax, landed.total) == (
        D("1000.00"),
        D("50.00"),
        D("189.00"),
        D("1239.00"),
    )


def test_gst_on_a_landed_cost_is_rounded_to_the_paisa() -> None:
    assert c.landed_cost(D("33.33"), D("0.00"), D("5")).tax == D("1.67")  # 1.6665 rounds up


def test_a_zero_rate_adds_no_tax() -> None:
    assert c.landed_cost(D("100"), D("10"), D("0")).total == D("110")


@pytest.mark.parametrize(
    ("price", "reference", "expected"),
    [("90", "100", "-10.00"), ("110", "100", "10.00"), ("100", "100", "0.00"), ("1", "3", "-66.67")],
)
def test_the_gap_to_a_reference_price_is_in_percent_to_two_places(price: str, reference: str, expected: str) -> None:
    assert c.gap_pct(D(price), D(reference)) == D(expected)


def test_a_gap_to_no_reference_price_is_unknown() -> None:
    assert c.gap_pct(D("5"), D("0")) is None


@pytest.mark.parametrize(
    ("price", "flagged"),
    [("59", True), ("60", True), ("60.01", False), ("100", False), ("150", False)],
)
def test_a_price_forty_percent_or_more_under_the_others_is_a_question(price: str, flagged: bool) -> None:
    questions = c.price_questions(D(price), None, [D("100"), D("100")], D("40"))

    assert bool(questions) is flagged


def test_the_others_are_judged_by_their_median_so_one_odd_quote_does_not_hide_another() -> None:
    questions = c.price_questions(D("50"), None, [D("100"), D("110"), D("5")], D("40"))  # median 100

    assert questions and "50.00% below the other quotes" in questions[0]


def test_a_price_far_below_the_last_price_paid_is_a_question_too() -> None:
    questions = c.price_questions(D("55"), D("100"), [], D("40"))

    assert len(questions) == 1 and "below the last price paid" in questions[0]


def test_both_reasons_are_given_when_both_apply() -> None:
    assert len(c.price_questions(D("40"), D("100"), [D("100")], D("40"))) == 2


def test_a_threshold_of_zero_switches_the_question_off() -> None:
    assert c.price_questions(D("1"), D("100"), [D("100")], D("0")) == []


def test_with_nothing_to_compare_with_there_is_no_question() -> None:
    assert c.price_questions(D("1"), None, [], D("40")) == []


# ---- delivered cost, terms worth, one-off per unit, factor points (the RFQ comparison) --------------


def test_delivered_charges_add_freight_packing_insurance_and_one_off_in_full() -> None:
    assert c.delivered_charges(D("450"), D("100"), D("25.50"), D("600")) == D("1175.50")


def test_a_missing_charge_is_nothing_not_an_error() -> None:
    assert c.delivered_charges(None, D("0"), None, None) == D("0.00")
    assert c.delivered_charges() == D("0.00")


@pytest.mark.parametrize(
    ("total", "days", "shortest", "rate", "expected"),
    [
        ("14900", 45, 15, "12", "146.96"),  # 14900 x 30/365 x 12%
        ("16050", 30, 15, "12", "79.15"),
        ("15900", 15, 15, "12", "0.00"),  # the shortest credit is worth nothing against itself
        ("10000", 365, 0, "12", "1200.00"),  # a full year at the rate is the rate
        ("10000", 1, 0, "12", "3.29"),  # one day: 3.2877 rounds to the paisa
        ("10000", 30, 15, "0", "0.00"),  # a rate of zero values nothing
        ("0", 90, 15, "12", "0.00"),
    ],
)
def test_terms_worth_is_the_total_times_the_extra_days_over_365_at_the_rate(
    total: str, days: int, shortest: int, rate: str, expected: str
) -> None:
    assert c.terms_worth(D(total), days, shortest, D(rate)) == D(expected)


def test_a_quote_with_no_stated_credit_has_no_terms_worth_not_zero() -> None:
    assert c.terms_worth(D("1000"), None, 15, D("12")) is None
    assert c.terms_worth(D("1000"), 30, None, D("12")) is None


@pytest.mark.parametrize(
    ("amount", "quantities", "expected"),
    [
        ("600", [("200", "pcs")], ("3.00", "200")),
        ("600", [("150", "pcs"), ("50", "pcs")], ("3.00", "200")),  # two items in the same unit share it
        ("100", [("3", "pcs")], ("33.33", "3")),
        ("0", [("200", "pcs")], None),  # no charge, no per-unit figure
        ("600", [("0", "pcs")], None),  # no quantity
        ("600", [("100", "pcs"), ("20", "kg")], None),  # mixed units: no honest per-unit figure
        ("600", [], None),
    ],
)
def test_a_one_off_charge_per_unit_only_when_there_is_one_unit_to_spread_it_over(
    amount: str, quantities: list[tuple[str, str]], expected: tuple[str, str] | None
) -> None:
    got = c.one_off_per_unit(D(amount), [(D(q), u) for q, u in quantities])

    assert got == (None if expected is None else (D(expected[0]), D(expected[1])))


@pytest.mark.parametrize(
    ("marks", "score"),
    [
        (["1", "0.97", "0.95", "1"], "98.4"),  # 50 + 29.1 + 14.25 + 5 = 98.35 -> 98.4
        (["0.934", "0.7", "0.7", "0.333"], "79.9"),
        (["1", "1", "1", "1"], "100.0"),
        (["0", "0", "0", "0"], "0.0"),
    ],
)
def test_factor_points_add_up_to_the_score_exactly(marks: list[str], score: str) -> None:
    from p2p.formulas.selection import Weights, weighted_score

    weights = Weights(D("50"), D("30"), D("15"), D("5"))
    m = [D(x) for x in marks]
    shown = weighted_score(weights, *m)
    assert shown == D(score)

    points = c.factor_points([weights.price, weights.delivery, weights.quality, weights.payment_terms], m, shown)

    assert sum(points) == shown
    assert all(p == p.quantize(D("0.1")) for p in points)


def test_leftover_tenths_go_to_the_biggest_remainders() -> None:
    # three equal factors of 33.333...: the odd tenth goes to the first
    points = c.factor_points([D(1), D(1), D(1)], [D(1), D(1), D(1)], D("100.0"))

    assert points == [D("33.4"), D("33.3"), D("33.3")]


def test_no_weight_gives_no_points() -> None:
    assert c.factor_points([D(0), D(0)], [D(1), D(1)], D("0.0")) == [D("0.0"), D("0.0")]
