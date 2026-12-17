"""The Purchase Manager's figures that are plain arithmetic: budget status and year-end projection, net savings against
the previous price, the six savings opportunities and the top-ten shape of a report. Given, when, then in each test."""

from datetime import date
from decimal import Decimal

import pytest

from p2p.formulas import savings as sv
from p2p.formulas.budget import budget_status, months_elapsed, projected_year_end
from p2p.formulas.report_shapes import months_between, top_with_other

D = Decimal


# ---- budget status and projection ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("used", "budget", "status"),
    [
        ("89.99", "100", "ok"),
        ("90", "100", "near"),  # exactly 90% (the company's one warning share) is near the limit
        ("99.99", "100", "near"),
        ("100", "100", "over"),  # exactly 100% is over: nothing is left for the next order
        ("150", "100", "over"),
        ("0", "100", "ok"),
        ("5", "0", "unchecked"),  # no budget set
    ],
)
def test_a_budget_is_near_its_limit_from_90_percent_and_over_from_100(used: str, budget: str, status: str) -> None:
    assert budget_status(D(used), D(budget)) == status


def test_a_budget_with_none_set_is_unchecked() -> None:
    assert budget_status(D(10), None) == "unchecked"


def test_months_elapsed_never_less_than_one_or_more_than_twelve() -> None:
    start = date(2026, 4, 1)
    assert months_elapsed(start, date(2026, 4, 1)) == D(1)  # the first days say too little: one month
    assert months_elapsed(start, date(2026, 4, 20)) == D(1)
    assert D("5.9") < months_elapsed(start, date(2026, 9, 30)) < D("6.1")  # six months gone
    assert months_elapsed(start, date(2027, 3, 31)) == D(12)
    assert months_elapsed(start, date(2027, 6, 1)) == D(12)  # a date past the year is capped


def test_the_projection_is_the_actual_pace_over_twelve_months_plus_what_is_committed() -> None:
    # given 6 months gone, Rs 600 spent and Rs 100 committed, when projected, then 600/6 x 12 + 100
    assert projected_year_end(D(600), D(100), D(6)) == D("1300.00")


def test_at_the_end_of_the_year_the_projection_is_what_is_actual_and_committed() -> None:
    assert projected_year_end(D(1000), D(50), D(12)) == D("1050.00")


def test_with_nothing_spent_the_projection_is_the_commitments() -> None:
    assert projected_year_end(D(0), D(250), D(3)) == D("250.00")
    assert projected_year_end(D(0), D(0), D(3)) == D("0.00")


def test_the_projection_is_capped_at_twice_the_budget_but_never_cuts_into_the_certain_part() -> None:
    # given a lumpy first month: 900 spent in one month against a budget of 1000, the pace says 10,800
    assert projected_year_end(D(900), D(0), D(1), D(1000)) == D("2000.00")
    # but what is already actual and committed is certain, even above the cap
    assert projected_year_end(D(2500), D(100), D(12), D(1000)) == D("2600.00")


def test_the_projection_is_in_paise_half_up() -> None:
    assert projected_year_end(D("100.01"), D(0), D(7)) == D("171.45")  # 100.01 / 7 x 12 = 171.4457...


def test_projecting_over_no_elapsed_time_is_refused() -> None:
    with pytest.raises(ValueError):
        projected_year_end(D(1), D(0), D(0))


# ---- net savings --------------------------------------------------------------------------------------------------------


def _line(**kw: object) -> sv.SavingLine:
    base: dict[str, object] = {
        "reference_price": D(100), "est_source": "contract CNT-1", "po_price": D(90), "received_qty": D(10),
    }  # fmt: skip
    return sv.SavingLine(**{**base, **kw})  # type: ignore[arg-type]


def test_a_contract_or_last_price_reference_counts_reference_less_price_times_received_quantity() -> None:
    assert sv.line_saving(_line()) == D("100.00")  # (100 - 90) x 10
    assert sv.line_saving(_line(est_source="last price paid on PO-1")) == D("100.00")


def test_a_price_rise_subtracts() -> None:
    assert sv.line_saving(_line(po_price=D(104))) == D("-40.00")


def test_a_standard_price_reference_is_never_counted_but_its_gap_is_kept_apart() -> None:
    line = _line(est_source="standard price")
    assert sv.classify(line) == sv.STANDARD
    assert sv.line_saving(line) == D("0.00")
    assert sv.standard_gap(line) == D("100.00")


def test_an_average_paid_estimate_is_not_a_reference_either() -> None:
    assert sv.classify(_line(est_source="average_paid")) == sv.NO_REFERENCE
    assert sv.line_saving(_line(est_source="average_paid")) == D("0.00")


@pytest.mark.parametrize(
    ("kw", "kind"),
    [
        ({"reference_price": None}, sv.NO_REFERENCE),  # a one-off buy
        ({"reference_price": D(0)}, sv.NO_REFERENCE),
        ({"est_source": None}, sv.NO_REFERENCE),
        ({"cancelled": True}, sv.CANCELLED),
        ({"same_item": False}, sv.CHANGED),
        ({"same_unit": False}, sv.CHANGED),
    ],
)
def test_lines_without_a_reference_cancelled_or_changed_are_left_out(kw: dict[str, object], kind: str) -> None:
    line = _line(**kw)
    assert sv.classify(line) == kind
    assert sv.line_saving(line) == D("0.00")


def test_a_line_with_no_reference_is_left_out_as_such_even_when_its_request_cannot_be_matched() -> None:
    # a line with no request behind it has no reference price and no matching item: it is "no reference", not "changed"
    line = _line(reference_price=None, est_source=None, same_item=False, same_unit=False)
    assert sv.classify(line) == sv.NO_REFERENCE


def test_a_line_with_nothing_received_saves_nothing_and_a_fraction_rounds_half_up() -> None:
    assert sv.line_saving(_line(received_qty=D(0))) == D("0.00")
    assert sv.line_saving(_line(po_price=D("99.9999"), received_qty=D("0.5"))) == D("0.00")  # 0.00005
    assert sv.line_saving(_line(po_price=D("99.99"), received_qty=D("0.5"))) == D("0.01")  # 0.005 up


@pytest.mark.parametrize(
    ("text", "basis"),
    [
        ("contract CNT-0001", "contract"), ("last price paid on PO-CKN-2627-00004", "last_paid"),
        ("standard price", "standard"), ("average_paid", "average"), (None, None), ("", None), ("a guess", None),
    ],
)  # fmt: skip
def test_the_basis_of_an_estimate_is_read_from_its_stored_words(text: str | None, basis: str | None) -> None:
    assert sv.reference_basis(text) == basis


# ---- the six opportunities ----------------------------------------------------------------------------------------------


def _buy(po: str, day: int, price: str, qty: str = "10", supplier: str = "S1", contract: bool = False) -> sv.Buy:
    return sv.Buy(po, supplier, D(qty), D(price), date(2026, 11, day), D(price) * D(qty), contract)


def test_an_item_bought_three_times_with_no_contract_is_off_contract_and_two_times_is_not() -> None:
    three = [_buy("P1", 1, "100"), _buy("P2", 5, "110"), _buy("P3", 9, "105")]
    assert sv.is_off_contract(three)
    assert not sv.is_off_contract(three[:2])
    assert not sv.is_off_contract([*three[:2], _buy("P3", 9, "105", contract=True)])  # one line took a contract price
    assert not sv.is_off_contract([_buy("P1", 1, "100"), _buy("P1", 1, "100"), _buy("P1", 1, "100")])  # one order


def test_the_off_contract_saving_is_only_what_was_paid_above_the_lowest_price() -> None:
    saving, _ = sv.off_contract_saving([_buy("P1", 1, "100"), _buy("P2", 5, "110"), _buy("P3", 9, "105")])
    assert saving == D("150.00")  # 10 x 0 + 10 x 10 + 10 x 5


def test_a_price_rise_of_exactly_five_percent_is_not_creep_and_a_little_more_is() -> None:
    assert sv.price_creep([_buy("P1", 1, "100"), _buy("P2", 5, "105")]) is None
    found = sv.price_creep([_buy("P1", 1, "100"), _buy("P2", 5, "105.01", qty="20")])
    assert found is not None
    saving, rise, _ = found
    assert (saving, rise) == (D("100.20"), D("5.01"))  # (105.01 - 100) x 20
    assert sv.price_creep([_buy("P1", 1, "100"), _buy("P2", 5, "90")]) is None  # a fall is not creep
    assert sv.price_creep([_buy("P1", 1, "100")]) is None  # nothing to compare with


def test_creep_compares_the_last_order_with_the_one_before_it_whatever_order_they_come_in() -> None:
    lines = [_buy("P3", 9, "120"), _buy("P1", 1, "100"), _buy("P2", 5, "110")]
    found = sv.price_creep(lines)
    assert found is not None
    assert (found[0], found[1]) == (D("100.00"), D("9.09"))  # (120 - 110) x 10, up 9.09% on the order before


def test_several_suppliers_at_different_latest_prices_count_the_quantity_bought_from_the_dearer_ones() -> None:
    lines = [_buy("P1", 1, "100", supplier="S1"), _buy("P2", 5, "120", supplier="S2", qty="5")]
    found = sv.several_suppliers_saving(lines)
    assert found is not None
    assert found[0] == D("100.00")  # 5 x (120 - 100)
    assert (
        sv.several_suppliers_saving([_buy("P1", 1, "100"), _buy("P2", 5, "100", supplier="S2")]) is None
    )  # same price
    assert sv.several_suppliers_saving([_buy("P1", 1, "100"), _buy("P2", 5, "130")]) is None  # one supplier only


def test_three_orders_to_one_supplier_within_30_days_are_combinable_and_31_days_is_too_far() -> None:
    near = [_buy("P1", 1, "10"), _buy("P2", 15, "10"), _buy("P3", 30, "10")]
    assert len(sv.combinable_orders(near)) == 3
    far = [_buy("P1", 1, "10"), _buy("P2", 15, "10"), sv.Buy("P3", "S1", D(10), D(10), date(2026, 12, 2), D(100))]
    assert sv.combinable_orders(far) == []  # 1 Nov to 2 Dec is 31 days: only two fall in a window
    assert sv.combinable_orders(near[:2]) == []  # two orders are not enough


def test_combining_saves_the_freight_of_all_but_the_dearest_order() -> None:
    assert sv.combine_saving([D(500), D(300), D(200)])[0] == D("500.00")
    assert sv.combine_saving([D(0), D(0)])[0] is None  # no freight recorded: nothing to base a saving on


def test_a_single_source_needs_one_supplier_and_spend_above_the_threshold() -> None:
    one = [_buy("P1", 1, "10000", qty="10")]  # spend 100,000 exactly
    assert not sv.is_single_source(one)
    assert sv.is_single_source([*one, _buy("P2", 5, "1")])
    assert not sv.is_single_source([*one, _buy("P2", 5, "1", supplier="S2")])
    assert not sv.is_single_source([])


def test_a_single_source_saving_needs_a_lower_market_price_on_record() -> None:
    assert sv.single_source_saving([(D(10), D(100))], None)[0] is None
    assert sv.single_source_saving([(D(10), D(100))], D(90))[0] == D("100.00")
    assert sv.single_source_saving([(D(10), D(100))], D(120))[0] is None  # the market is dearer


def test_a_contract_is_near_its_ceiling_from_85_percent() -> None:
    assert not sv.near_ceiling(D("84.9"), D(100))
    assert sv.near_ceiling(D("85"), D(100))
    assert not sv.near_ceiling(D(10), D(0))  # no ceiling
    assert sv.ceiling_used_pct(D(85), D(100)) == D("85.0")


def test_buying_off_a_contract_costs_the_price_gap_on_what_was_bought() -> None:
    assert sv.off_contract_uplift([(D(10), D(120)), (D(5), D(100))], D(100)) == D("200.00")
    assert sv.off_contract_uplift([(D(10), D(100))], D(100)) is None


# ---- report shapes ------------------------------------------------------------------------------------------------------


def test_the_ten_biggest_come_first_and_the_rest_make_one_other_row() -> None:
    items = [(f"S{n:02d}", D(n)) for n in range(1, 13)]  # 12 suppliers worth 1..12
    rows = top_with_other(items)
    assert [r["label"] for r in rows[:3]] == ["S12", "S11", "S10"]
    assert len(rows) == 11
    assert rows[-1] == {"label": "Other", "amount": D(3), "count": 2, "share": D("3.8")}  # 1 + 2 of 78


def test_ten_or_fewer_items_have_no_other_row_and_nothing_has_no_shares() -> None:
    assert len(top_with_other([("A", D(5)), ("B", D(5))])) == 2
    assert top_with_other([("A", D(0))])[0]["share"] is None


def test_every_month_in_the_period_is_listed_even_when_empty() -> None:
    assert months_between(date(2026, 11, 20), date(2027, 2, 3)) == ["2026-11", "2026-12", "2027-01", "2027-02"]
