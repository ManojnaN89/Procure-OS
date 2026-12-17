from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from p2p.formulas import selection as sel
from p2p.formulas import selection_explain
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
    # Then the actual weighted reason and the cost trade-off are both present, the 99.5% only once
    assert got["reasons"] == [
        "Top weighted score · 94.0/100", "Delivers 1 day before need-by",
        "99.5% accepted across recorded receipts", "Stronger quality history",
    ]  # fmt: skip
    assert sum("99.5%" in reason for reason in got["reasons"]) == 1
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
        "Joint top weighted score · 80.0/100", "Delivers 1 day before need-by", "Tie-break · earlier delivery",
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
    assert got["reasons"][:3] == [
        "Joint lowest total cost · ₹ 100", "Delivers 1 day before need-by", "Tie-break · earlier delivery",
    ]  # fmt: skip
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


# ---- the short facts behind the recommendation of the whole RFQ -------------------------------------


def _facts(name: str, total: str, **given: object) -> selection_explain.SupplierFacts:
    base: dict[str, object] = {
        "credit_days": 30, "on_time_pct": Decimal("90"), "deliveries": 10, "delivery_date": date(2026, 12, 15),
        "must_met": 5, "must_total": 5,
    }  # fmt: skip
    return selection_explain.SupplierFacts(name=name, total=Decimal(total), **{**base, **given})  # type: ignore[arg-type]


def test_the_bullets_name_the_lead_in_cost_record_credit_and_must_haves() -> None:
    winner = _facts("Shree", "14900", credit_days=45, on_time_pct=Decimal("97"), deliveries=34)
    others = [_facts("Deccan", "16050"), _facts("Gujarat", "15550", credit_days=30)]

    assert selection_explain.why_bullets(winner, others) == [
        "Lowest delivered cost: ₹650 below the next",
        "On time 97% over 34 deliveries",
        "Longest credit: 45 days",
        "All 5 must-haves met",
    ]


def test_a_winner_that_costs_more_says_so_and_does_not_claim_the_lowest() -> None:
    winner = _facts("Shree", "15000")
    others = [_facts("Deccan", "14000")]

    bullets = selection_explain.why_bullets(winner, others)

    assert bullets[0].startswith("Delivered cost ₹1,000 above the lowest (Deccan)")


def test_a_new_supplier_is_named_as_new_not_given_a_made_up_record() -> None:
    winner = _facts("Pune", "100", on_time_pct=None, deliveries=0)

    bullets = selection_explain.why_bullets(winner, [_facts("Other", "120")])

    assert "New supplier: no delivery record yet" in bullets
    assert not any("On time" in b for b in bullets)


def test_the_only_qualifying_quote_has_no_lead_to_claim() -> None:
    bullets = selection_explain.why_bullets(_facts("Solo", "100"), [])

    assert bullets[0] == "The only quote that meets every must-have"
    assert not any(b.startswith(("Longest", "Earliest")) for b in bullets)


def test_never_more_than_four_bullets_and_the_must_haves_stay() -> None:
    winner = _facts("A", "100", credit_days=60, delivery_date=date(2026, 12, 11))
    others = [_facts("B", "200", delivery_date=date(2026, 12, 20))]

    bullets = selection_explain.why_bullets(winner, others)

    assert len(bullets) == 4
    assert bullets[-1] == "All 5 must-haves met"
