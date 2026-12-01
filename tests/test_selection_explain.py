from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from p2p.formulas import selection as sel
from p2p.formulas.selection_explain import QuoteFacts, explain

D = Decimal
ON = date(2026, 11, 6)
NEED = ON + timedelta(days=5)
RULE = sel.SelectionRule(3, "total_cost", sel.Weights(D(10), D(40), D(40), D(10)), ("delivery", "vendor_score"), True)


def _offer(code: str, cost: str, days: int | None, rank: int | None) -> QuoteFacts:
    return QuoteFacts(
        sel.Candidate(code, D(cost), days, D("88.1")),
        f"Vendor {code}", f"Q-{code}", D("18.00"), D(cost) + D("18.00"), D(cost), "Net 30", 30, "active",
        rank=rank,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("days", "expected"),
    [(0, "Delivers 5 days before need-by"), (5, "Delivers on need-by date"), (6, "Delivers 1 day after need-by"),
     (None, "Delivery date unquoted")],
)  # fmt: skip
def test_delivery_compares_the_promise_to_need_by_at_the_boundary(days: int | None, expected: str) -> None:
    # Given a quote with a delivery promise at, before, or after the boundary (or no promise)
    offer = _offer("A", "100.00", days, 1)
    # When its facts are explained
    got = explain([offer], RULE, as_of=ON, need_by=NEED, input_credit=True, recommended=["A"], decision="")
    # Then the label is specific to the promise
    assert got["offers"][0]["delivery"] == expected


def test_a_paisa_cost_advantage_and_the_cheaper_late_quote_are_both_visible() -> None:
    # Given two ranked offers one paisa apart and a cheaper quote dropped for late delivery
    a, b = _offer("A", "100.00", 5, 1), _offer("B", "100.01", 2, 2)
    late = replace(_offer("C", "98.00", 11, None), dropped=("delivers 6 days after it is needed",))
    # When the cost recommendation is explained
    got = explain([a, b, late], RULE, as_of=ON, need_by=NEED, input_credit=True, recommended=["A"], decision="")
    # Then it preserves the paisa and shows why the cheaper quote was dropped
    assert got["reasons"] == ["Lowest total cost · ₹ 0.01 below next", "Delivers on need-by date"]
    assert any("Q-C" in line and "₹ 2 cheaper" in line and "6 days after need-by" in line for line in got["trade_offs"])
    assert got["offers"][2]["dropped"] == list(late.dropped)
    assert (got["offers"][0]["cost"], got["offers"][0]["gst"], got["offers"][0]["landed"]) == (
        "100.00",
        "18.00",
        "118.00",
    )


def test_the_weighted_winner_can_cost_more_with_a_clear_quality_advantage() -> None:
    # Given a weighted ranking that prefers quality, with no delivery advantage
    a, b = _offer("A", "110.00", 4, 1), _offer("B", "100.00", 4, 2)
    a = replace(a, candidate=replace(a.candidate, score=D("94.0")), parts={"quality": D("1")}, accepted="99.5")
    b = replace(b, candidate=replace(b.candidate, score=D("85.0")), parts={"quality": D("0.7")})
    # When its winner and runner-up are explained
    got = explain(
        [a, b], replace(RULE, method="weighted"), as_of=ON, need_by=NEED,
        input_credit=False, recommended=["A"], decision="",
    )  # fmt: skip
    # Then the actual weighted reason and the cost trade-off are both present
    assert got["reasons"][:2] == ["Top weighted score · 94.0/100", "Stronger quality history · 99.5% accepted"]
    assert got["trade_offs"][0].startswith("Next eligible · Vendor B (Q-B) · ₹ 10 cheaper")
    assert got["input_credit"] is False


def test_a_rounded_weighted_tie_names_the_tie_break() -> None:
    # Given equal weighted scores despite a difference in a component
    a, b = _offer("A", "100.00", 4, 1), _offer("B", "100.00", 5, 2)
    a = replace(a, candidate=replace(a.candidate, score=D("80.0")), parts={"quality": D("0.8002")})
    b = replace(b, candidate=replace(b.candidate, score=D("80.0")), parts={"quality": D("0.8")})
    # When the winner is explained
    got = explain(
        [a, b], replace(RULE, method="weighted"), as_of=ON, need_by=NEED,
        input_credit=True, recommended=["A"], decision="",
    )  # fmt: skip
    # Then earlier delivery accounts for the decision after the rounded scores tie
    assert got["reasons"] == [
        "Joint top weighted score · 80.0/100", "Tie-break · earlier delivery", "Delivers 1 day before need-by",
    ]  # fmt: skip


def test_the_lowest_cost_alternative_is_visible_even_when_it_ranks_third() -> None:
    # Given the weighted ranking's first two offers are dearer than its third
    offers = [
        replace(offer, candidate=replace(offer.candidate, score=D(score)))
        for offer, score in (
            (_offer("A", "110.00", 4, 1), "94.0"),
            (_offer("B", "105.00", 4, 2), "85.0"),
            (_offer("C", "101.00", 5, 3), "80.0"),
        )
    ]
    # When the decision is explained
    got = explain(
        offers, replace(RULE, method="weighted"), as_of=ON, need_by=NEED,
        input_credit=True, recommended=["A"], decision="",
    )  # fmt: skip
    # Then both the next eligible supplier and the cheapest one are named with their trade-offs
    assert got["trade_offs"][0].startswith("Next eligible · Vendor B (Q-B) · ₹ 5 cheaper")
    assert got["trade_offs"][1].startswith("Lowest-cost eligible · Vendor C (Q-C) · ₹ 9 cheaper")


def test_a_tie_ignores_a_ranked_supplier_that_cannot_be_awarded() -> None:
    # Given a ranked prospect that cannot count and two eligible quotes tied on cost
    prospect = replace(_offer("P", "99.00", 2, 1), status="prospect", dropped=("Identity check pending",))
    a, b = _offer("A", "100.00", 4, 2), _offer("B", "100.00", 5, 3)
    # When the actual eligible winner is explained
    got = explain([prospect, a, b], RULE, as_of=ON, need_by=NEED, input_credit=True, recommended=["A"], decision="")
    # Then the real tie-break is named and the prospect remains in view
    assert got["reasons"][:2] == ["Joint lowest total cost · ₹ 100", "Tie-break · earlier delivery"]
    assert got["offers"][0]["vendor_score"] is None and got["offers"][1]["recommended"]


def test_price_risks_preserve_document_and_low_price_flags_and_ignore_sub_paisa_gaps() -> None:
    # Given a quote with a document warning, a low-price question and two reference prices
    a = replace(
        _offer("A", "100.00", None, 1), net_price=D("100.004"),
        document_flags=("GST certificate missing",), price_questions=("40% below other quotes",),
    )  # fmt: skip
    # When the explanation compares the last paid price and the market
    got = explain(
        [a], RULE, as_of=ON, need_by=None, input_credit=True, recommended=["A"], decision="",
        last_paid=D("100.000"), market=D("99.994"),
    )  # fmt: skip
    # Then only the market premium is visible alongside the existing flags
    assert got["offers"][0]["risks"] == [
        "GST certificate missing",
        "Price 40% below other quotes",
        "₹ 0.01 per unit above market benchmark (₹ 99.99)",
    ]


def test_a_split_and_no_eligible_quotes_keep_the_engine_decision() -> None:
    # Given a recommended split and a separate line with no offers
    a = replace(_offer("A", "100.00", 2, None), partial=True)
    b = replace(_offer("B", "101.00", 3, None), partial=True)
    # When both are explained
    split = explain(
        [a, b],
        RULE,
        as_of=ON,
        need_by=NEED,
        input_credit=True,
        recommended=["A", "B"],
        decision="Split A and B",
    )
    empty = explain([], RULE, as_of=ON, need_by=None, input_credit=True, recommended=[], decision="No quotes yet")
    # Then the formula leaves the selection to the engine
    assert split["reasons"] == ["Split A and B"] and all(o["recommended"] for o in split["offers"])
    assert empty["reasons"] == ["No quotes yet"] and empty["offers"] == []
