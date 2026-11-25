"""The consolidation option engine (formulas/consolidation.py): the four totals of the worked example, price breaks,
the group boundary, holding rounded once, and every feasibility rule. Pure: no database, no clock."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from p2p.formulas import consolidation
from p2p.formulas.money import round_money

D = Decimal
AS_OF = date(2026, 11, 25)


def _oracle() -> tuple[list[consolidation.Candidate], consolidation.PriceBasis, consolidation.Costs]:
    """The worked example of the design (§3.6): 60 @ 5 Dec, 50 @ 10 Dec, 100 @ 15 Dec, SUP-002."""
    lines = [
        consolidation.Candidate("PR-0041", 3, D("60"), date(2026, 12, 5), D("38.00"), cost_centre="CC-PRD"),
        consolidation.Candidate("PR-0043", 1, D("50"), date(2026, 12, 10), D("38.00"), cost_centre="CC-MNT"),
        consolidation.Candidate("PR-0042", 2, D("100"), date(2026, 12, 15), D("38.00"), cost_centre="CC-PRD"),
    ]
    price = consolidation.PriceBasis(
        breaks=((D("0"), D("38.00")), (D("200"), D("36.10"))),
        freight_per_delivery=D("1200.00"),
        freight_included=False,
        lead_days=6,
        earliest_delivery=date(2026, 12, 3),
    )
    costs = consolidation.Costs(
        ordering_cost_per_po=D("500.00"),
        holding_pct_pa=D("18"),
        group_days=5,
        storage_capacity=D("400"),
        location="PLT-CKN",
    )
    return lines, price, costs


def test_e246_the_four_totals_and_every_component_come_out_to_the_paise() -> None:
    lines, price, costs = _oracle()

    got = consolidation.evaluate(lines, price, costs)

    expected = {
        "A": (D("7980.00"), D("3600.00"), D("1500.00"), D("0.00"), D("13080.00"), None),
        "B": (D("7581.00"), D("1200.00"), D("500.00"), D("22.25"), D("9303.25"), D("3776.75")),
        "C": (D("7581.00"), D("3600.00"), D("500.00"), D("0.00"), D("11681.00"), D("1399.00")),
        "D": (D("7581.00"), D("2400.00"), D("500.00"), D("4.45"), D("10485.45"), D("2594.55")),
    }
    for code, figures in expected.items():
        option = got.options[code]
        assert (option.goods, option.freight, option.ordering, option.holding, option.total, option.saving) == figures
        assert option.feasible, option.reasons
        assert option.order_qty == D("210")

    assert got.recommended == "B"
    assert got.saving == D("3776.75")
    assert got.options["A"].pos == 3
    assert all(got.options[code].pos == 1 for code in ("B", "C", "D", "X"))


def test_e246_the_deliveries_of_each_option_are_the_design_s_own() -> None:
    lines, price, costs = _oracle()

    got = consolidation.evaluate(lines, price, costs)

    def schedule(code: str) -> list[tuple[date, Decimal]]:
        return [(delivery.date, delivery.qty) for delivery in got.options[code].deliveries]

    assert schedule("A") == [
        (date(2026, 12, 5), D("60")),
        (date(2026, 12, 10), D("50")),
        (date(2026, 12, 15), D("100")),
    ]
    assert schedule("B") == [(date(2026, 12, 5), D("210"))]
    assert schedule("C") == schedule("A")
    assert schedule("D") == [(date(2026, 12, 5), D("110")), (date(2026, 12, 15), D("100"))]
    assert schedule("X") == [(date(2026, 12, 15), D("210"))]


def test_x_is_infeasible_and_says_which_lines_it_would_deliver_late() -> None:
    lines, price, costs = _oracle()

    x = consolidation.evaluate(lines, price, costs).options["X"]

    assert not x.feasible
    assert x.reasons == (
        "delivers 10 days after the 5 Dec line is needed",
        "delivers 5 days after the 10 Dec line is needed",
    )
    assert x.goods == D("7581.00")  # the figures are still worked out, for the greyed row
    assert x.holding == D("0.00")


def test_x_becomes_feasible_only_when_every_need_date_is_the_same() -> None:
    lines, price, costs = _oracle()
    same = [replace(line, need_by=date(2026, 12, 5)) for line in lines]

    got = consolidation.evaluate(same, price, costs)

    assert got.options["X"].feasible
    assert got.options["X"].deliveries[0].date == date(2026, 12, 5)
    assert got.recommended == "B"  # B, C, D and X are now the same order; the tie-break keeps the plainest


def test_a_break_exactly_at_the_quantity_counts_and_a_shortfall_takes_the_break_at_or_below_it() -> None:
    breaks = ((D("0"), D("38.00")), (D("200"), D("36.10")))

    assert consolidation.price_at(breaks, D("200")) == D("36.10")
    assert consolidation.price_at(breaks, D("210")) == D("36.10")
    assert consolidation.price_at(breaks, D("199.9999")) == D("38.00")


def test_below_the_lowest_break_the_lowest_break_s_price_applies() -> None:
    breaks = ((D("100"), D("50.00")), (D("200"), D("48.00")))

    assert consolidation.price_at(breaks, D("60")) == D("50.00")
    assert consolidation.price_at(breaks, D("100")) == D("50.00")
    assert consolidation.price_at(breaks, D("250")) == D("48.00")


def test_the_breaks_may_come_in_any_order_and_an_empty_basis_is_refused() -> None:
    unordered = ((D("200"), D("36.10")), (D("0"), D("38.00")))

    assert consolidation.price_at(unordered, D("210")) == D("36.10")
    with pytest.raises(ValueError):
        consolidation.price_at((), D("1"))
    bad: Any = 210.0  # a float anywhere near money is a bug
    with pytest.raises(TypeError):
        consolidation.price_at(unordered, bad)


def test_a_need_date_five_days_later_groups_and_six_days_does_not() -> None:
    five = [
        consolidation.Candidate("PR-1", 1, D("60"), date(2026, 12, 5), D("38.00")),
        consolidation.Candidate("PR-2", 1, D("50"), date(2026, 12, 10), D("38.00")),
    ]
    six = [five[0], replace(five[1], need_by=date(2026, 12, 11))]

    def dates(candidates: list[consolidation.Candidate]) -> list[date]:
        return [delivery.date for delivery in consolidation.deliveries("D", candidates, group_days=5)]

    assert dates(five) == [date(2026, 12, 5)]
    assert dates(six) == [date(2026, 12, 5), date(2026, 12, 11)]


def test_holding_is_rounded_once_per_option_not_once_per_line() -> None:
    _, price, _ = _oracle()
    costs = consolidation.Costs(ordering_cost_per_po=D("0.00"), holding_pct_pa=D("18"), group_days=5)
    flat = replace(price, freight_per_delivery=D("0.00"))
    cheap = [
        consolidation.Candidate("PR-1", 1, D("1"), date(2026, 12, 5), D("0.99")),
        consolidation.Candidate("PR-2", 1, D("1"), date(2026, 12, 10), D("0.99")),
        consolidation.Candidate("PR-3", 1, D("1"), date(2026, 12, 15), D("0.99")),
    ]
    basis = replace(flat, breaks=((D("0"), D("0.99")),))

    got = consolidation.evaluate(cheap, basis, costs)

    # 1 x 5 x 0.99 x 18% / 365 = 0.00244... and 1 x 10 x ... = 0.00488...: rounded line by line both are nothing
    assert round_money(D("1") * 5 * D("0.99") * D("18") / 100 / 365) == D("0.00")
    assert round_money(D("1") * 10 * D("0.99") * D("18") / 100 / 365) == D("0.00")
    assert got.options["B"].holding == D("0.01")


def test_the_two_holding_figures_of_the_worked_example() -> None:
    lines, price, costs = _oracle()

    got = consolidation.evaluate(lines, price, costs)

    assert got.options["B"].holding == D("22.25")  # 1250 x 36.10 x 18% / 365 = 22.2534246...
    assert got.options["D"].holding == D("4.45")  # 250 x 36.10 x 18% / 365 = 4.4506849...


def test_the_store_holds_exactly_the_capacity_boundary_and_one_less_fails() -> None:
    lines, price, costs = _oracle()

    at_limit = consolidation.evaluate(lines, price, replace(costs, storage_capacity=D("150")))
    over = consolidation.evaluate(lines, price, replace(costs, storage_capacity=D("149")))

    assert at_limit.options["B"].feasible  # 50 + 100 delivered on 5 Dec and not needed yet = 150
    assert over.options["B"].reasons == ("holds 150 at PLT-CKN on 5 Dec; the store takes 149",)


def test_a_line_held_past_its_shelf_life_makes_the_option_infeasible() -> None:
    lines = [
        consolidation.Candidate("PR-1", 1, D("60"), date(2026, 12, 5), D("38.00"), shelf_life_days=5),
        consolidation.Candidate("PR-2", 1, D("50"), date(2026, 12, 10), D("38.00"), shelf_life_days=5),
    ]
    price = consolidation.PriceBasis(
        breaks=((D("0"), D("38.00")),),
        freight_per_delivery=D("1200.00"),
        freight_included=False,
        lead_days=6,
        earliest_delivery=date(2026, 12, 3),
    )
    costs = consolidation.Costs(ordering_cost_per_po=D("500.00"), holding_pct_pa=D("18"), group_days=5)

    keeps_five = consolidation.evaluate(lines, price, costs)
    keeps_four = consolidation.evaluate([replace(line, shelf_life_days=4) for line in lines], price, costs)

    assert keeps_five.options["B"].feasible  # 5 days early, exactly what the item keeps
    assert keeps_four.options["B"].reasons == ("5 Dec is 5 days before the 10 Dec need; the item keeps 4 days",)


def test_an_order_below_the_minimum_or_off_the_pack_is_infeasible() -> None:
    lines, price, costs = _oracle()

    below = consolidation.evaluate(lines, price, replace(costs, moq=D("300")))
    packs = consolidation.evaluate(lines, price, replace(costs, pack_size=D("25")))
    whole = consolidation.evaluate(lines, price, replace(costs, pack_size=D("30")))

    assert below.options["B"].reasons == ("210 is below the minimum order of 300",)
    assert packs.options["B"].reasons == ("not a whole number of packs of 25",)
    assert whole.options["B"].feasible  # 210 is 7 packs of 30


def test_option_a_is_judged_on_each_of_its_own_orders() -> None:
    lines, price, costs = _oracle()

    got = consolidation.evaluate(lines, price, replace(costs, moq=D("100")))

    assert got.options["A"].reasons == ("60 is below the minimum order of 100",)
    assert got.options["B"].feasible  # 210 is over the minimum, so the combined order is the one that works
    assert got.recommended == "B"


def test_a_blocked_month_makes_every_option_that_delivers_in_it_infeasible() -> None:
    lines = [
        consolidation.Candidate("PR-1", 1, D("60"), date(2026, 12, 5), D("38.00"), cost_centre="CC-MNT"),
        consolidation.Candidate("PR-2", 1, D("50"), date(2026, 12, 10), D("38.00"), cost_centre="CC-MNT"),
    ]
    _, price, costs = _oracle()

    got = consolidation.evaluate(lines, price, replace(costs, budget_blocked_dates=frozenset({date(2026, 12, 1)})))

    assert got.options["B"].reasons == ("CC-MNT has no budget left in December (block policy)",)
    assert got.recommended is None


def test_goods_cannot_arrive_before_the_lead_time_allows() -> None:
    lines, price, costs = _oracle()

    got = consolidation.evaluate(lines, replace(price, earliest_delivery=date(2026, 12, 6)), costs)

    assert got.options["A"].reasons == ("cannot be delivered before 6 Dec (6 working days from today)",)
    assert got.recommended is None
    assert got.saving is None


def test_an_ineligible_supplier_makes_every_option_infeasible_with_its_reason() -> None:
    lines, price, costs = _oracle()

    problem = "SUP-002 cannot be used: blocked for this category"
    got = consolidation.evaluate(lines, price, replace(costs, supplier_problem=problem))

    for code in ("A", "B", "C", "D"):
        assert got.options[code].reasons == (problem,)
    assert got.options["X"].reasons[-1] == problem  # X also says why it is late
    assert got.recommended is None


def test_an_unknown_freight_is_marked_and_counted_as_nothing() -> None:
    lines, price, costs = _oracle()

    got = consolidation.evaluate(lines, replace(price, freight_per_delivery=None), costs)

    assert got.options["B"].freight_unknown
    assert got.options["B"].freight == D("0.00")
    assert got.options["B"].total == D("8103.25")  # goods and ordering, holding 22.25


def test_freight_already_in_the_price_adds_nothing() -> None:
    lines, price, costs = _oracle()

    got = consolidation.evaluate(lines, replace(price, freight_included=True), costs)

    assert not got.options["C"].freight_unknown
    assert got.options["C"].freight == D("0.00")


def test_a_tie_on_the_total_is_broken_by_fewer_orders_then_fewer_deliveries() -> None:
    lines, price, costs = _oracle()
    free = replace(price, freight_per_delivery=D("0.00"))
    no_holding = replace(costs, holding_pct_pa=D("0"))

    got = consolidation.evaluate(lines, free, no_holding)

    assert got.options["B"].total == got.options["C"].total == D("8081.00")
    assert got.recommended == "B"  # one delivery against C's three


def test_a_dearer_break_at_the_larger_quantity_makes_separate_orders_the_cheapest() -> None:
    lines, price, costs = _oracle()
    rising = replace(price, breaks=((D("0"), D("36.10")), (D("200"), D("60.00"))))

    got = consolidation.evaluate(lines, rising, costs)

    assert all(got.options[code].feasible for code in ("A", "B", "C", "D"))  # the figures, not a rule, decide
    assert got.recommended == "A"
    assert got.options["A"].saving is None
    assert got.saving is None  # nothing is saved on doing it as asked


def test_every_option_still_carries_every_line_exactly_once() -> None:
    lines, price, costs = _oracle()

    got = consolidation.evaluate(lines, price, costs)

    for option in got.options.values():
        carried = [
            (line.request_no, line.line_no, line.qty) for delivery in option.deliveries for line in delivery.lines
        ]
        assert sorted(carried) == [("PR-0041", 3, D("60")), ("PR-0042", 2, D("100")), ("PR-0043", 1, D("50"))]
        assert sum((line.qty for delivery in option.deliveries for line in delivery.lines), D("0")) == D("210")


def test_an_empty_group_is_refused() -> None:
    _, price, costs = _oracle()

    with pytest.raises(ValueError):
        consolidation.evaluate([], price, costs)
    with pytest.raises(ValueError):
        consolidation.deliveries("Q", [], group_days=5)
