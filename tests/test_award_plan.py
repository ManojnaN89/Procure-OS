"""The award of a whole RFQ as one plan (owner, 14 Dec): freight counted once for each supplier order, one supplier for
everything unless a mix saves the rule's percent, at most three suppliers, only prices inside each item's walk-away, a
supplier's minimum order value and all-or-none condition; and a price above the walk-away awarded only with a written
reason and the Manager's approval.

The worked example is the owner's copper, bearing and gasket (Shree, Pune and Deccan), before and after round 2."""

import json
from datetime import date, datetime, time
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import TODAY, _logins, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, _auto_send, _request, _source, db, outbox  # noqa: F401 - fixtures

from p2p.formulas import selection as sel
from p2p.formulas.calendar import IST
from p2p.orders import autopilot_release, award_plan, quotes, selection_rule
from p2p.orders import service as ordering
from p2p.platform import proposals, sod
from p2p.sourcing import award_walk_away, negotiation_walk_away
from p2p.sourcing.autopilot_buying import comparison_basis

D = Decimal
BUYER = sod.user(90007)  # a buyer who is nobody else in the test company, so the Manager may approve
NAMES = {"SH": "Shree", "PU": "Pune", "DE": "Deccan"}
TERMS = {
    "SH": sel.SupplierTerms("SH", D(3000), name="Shree"),
    "PU": sel.SupplierTerms("PU", D(2000), name="Pune"),
    "DE": sel.SupplierTerms("DE", D(1500), name="Deccan"),
}
LIMITS = {
    1: D("900.90"),
    2: D("435.75"),
    3: D("19.43"),
}  # last paid 858, 415 and 18.50, plus 5%


def offer(code: str, price: str, available: str | None = None, moq: str | None = None) -> sel.SplitOffer:
    return sel.SplitOffer(
        code,
        D(price),
        D(0),
        D(available) if available else None,
        D(moq) if moq else None,
        D(0),
    )


def example(
    copper: list[tuple[str, str]],
    bearing: list[tuple[str, str]],
    gasket: list[tuple[str, str]],
) -> list[sel.PlanItem]:
    def of(rows: list[tuple[str, str]]) -> tuple[sel.SplitOffer, ...]:
        return tuple(offer(c, p) for c, p in rows)

    return [
        sel.PlanItem(1, "Copper", D(200), of(copper), LIMITS[1]),
        sel.PlanItem(2, "Bearing", D(100), of(bearing), LIMITS[2]),
        sel.PlanItem(3, "Gasket", D(500), of(gasket), LIMITS[3]),
    ]


ROUND_2 = example(
    [("SH", "875"), ("PU", "910")],
    [("SH", "445"), ("PU", "418"), ("DE", "420")],
    [("SH", "20"), ("PU", "22"), ("DE", "17.50")],
)
ROUND_1 = example(
    [("SH", "900"), ("PU", "910")],
    [("SH", "445"), ("PU", "432"), ("DE", "436")],
    [("SH", "20"), ("PU", "22"), ("DE", "19.20")],
)


def plan(items: list[sel.PlanItem], terms: dict[str, sel.SupplierTerms] = TERMS, **kw: object) -> sel.AwardPlans:
    return sel.plan_award(items, terms, min_saving_pct=D(2), max_suppliers=3, names=NAMES, **kw)  # type: ignore[arg-type]


# ---- the owner's worked example ------------------------------------------------------------------------------


def test_after_round_two_copper_goes_to_shree_and_bearing_and_gasket_to_deccan_in_two_orders() -> None:
    got = plan(ROUND_2)

    best = got.recommended
    assert best is not None
    assert (best.total, best.orders) == (D("230250.00"), 2)
    assert {c: best.of_supplier(c) for c in best.suppliers} == {
        "SH": D("178000.00"),
        "DE": D("52250.00"),
    }
    assert best.of_item(1) == [("SH", D(200))] and best.of_item(2) == [("DE", D(100))]
    assert best.of_item(3) == [("DE", D(500))]
    assert got.reason == (
        "No one supplier can supply every item inside its walk-away and conditions: "
        "Copper to Shree, Bearing and Gasket to Deccan"
    )


def test_each_item_at_its_cheapest_price_would_cost_more_because_pune_adds_a_third_freight() -> None:
    got = plan(ROUND_2)

    assert got.cheapest is not None and got.cheapest.total == D("232050.00") and got.cheapest.orders == 3
    assert [got.cheapest.of_item(n)[0][0] for n in (1, 2, 3)] == ["SH", "PU", "DE"]


def test_a_line_with_no_name_is_called_by_its_number_in_the_reason_there_is_no_plan() -> None:
    line: Any = SimpleNamespace(rfq_line_no=4, name=None)  # an RFQ line typed without a name
    items = award_plan.items_of(
        [line], {4: (D(10), [offer("SH", "50")])}, {4: D(40)}
    )  # 50 is above its walk-away of 40

    got = sel.plan_award(items, TERMS)

    assert got.recommended is None
    assert got.reason == "No plan: line 4 has no price inside its walk-away"


def test_no_single_supplier_is_allowed_after_round_two() -> None:
    # Shree's bearing and gasket and Pune's copper and gasket are above the walk-away; Deccan has no copper
    got = plan(ROUND_2)

    assert got.single is None
    assert got.mix is got.recommended


def test_before_round_two_each_item_has_one_supplier_inside_its_walk_away_so_there_are_three_orders() -> None:
    got = plan(ROUND_1)

    best = got.recommended
    assert best is not None and (best.total, best.orders) == (D("239300.00"), 3)
    assert [best.of_item(n)[0][0] for n in (1, 2, 3)] == ["SH", "PU", "DE"]
    assert {c: best.of_supplier(c) for c in best.suppliers} == {
        "SH": D("183000.00"), "PU": D("45200.00"), "DE": D("11100.00"),
    }  # fmt: skip


# ---- one supplier unless a mix saves the rule's percent -------------------------------------------------------


def two_items(second_best: str) -> list[sel.PlanItem]:
    """A quotes both items at 100; B quotes only the first, at `second_best`. No freight, no walk-away."""
    return [
        sel.PlanItem(1, "X", D(1), (offer("A", "100"), offer("B", second_best))),
        sel.PlanItem(2, "Y", D(1), (offer("A", "100"),)),
    ]


FREE = {c: sel.SupplierTerms(c, name=c) for c in ("A", "B", "C")}


def test_one_supplier_wins_when_a_mix_saves_less_than_the_rule_percent() -> None:
    got = plan(two_items("97"), FREE)  # the mix is 197 against 200: 1.5%

    assert got.recommended is got.single and got.recommended is not None
    assert got.recommended.suppliers == ("A",) and got.recommended.total == D(200)
    assert got.mix is not None and got.mix.total == D(197)
    assert (got.saving, got.saving_pct) == (D(3), D("1.50"))
    assert got.reason == "All to A: a mix of 2 suppliers saves ₹ 3.00 (1.50%), below the 2% the rule asks"


def test_a_mix_is_recommended_when_it_saves_at_least_the_percent() -> None:
    got = plan(two_items("90"), FREE)  # 190 against 200: 5%

    assert got.recommended is got.mix and got.recommended is not None and got.recommended.total == D(190)
    assert got.recommended.orders == 2
    assert got.reason.startswith("A mix of 2 suppliers (X to B, Y to A) saves ₹ 10.00 (5.00%) over all to A")


def test_a_saving_of_exactly_the_rule_percent_takes_the_mix_and_a_paisa_less_does_not() -> None:
    assert plan(two_items("96"), FREE).recommended is not None  # 196 against 200: exactly 2%
    assert plan(two_items("96"), FREE).recommended.orders == 2  # type: ignore[union-attr]
    just_under = plan(two_items("96.01"), FREE)  # 3.99 is under 4.00
    assert just_under.recommended is just_under.single and just_under.mix is not None


def test_a_mix_that_saves_nothing_is_never_recommended() -> None:
    got = plan(two_items("100"), FREE)  # B ties A on the first item: the cheaper set is the smaller one

    assert got.recommended is got.single and got.mix is None
    assert got.recommended is not None and got.recommended.orders == 1


def test_freight_counts_once_for_a_supplier_however_many_items_it_gets() -> None:
    # A charges 50 freight, B 10; B is cheaper on both items by 2 each, so B for both is 196 + 10, not 196 + 20
    terms = {
        "A": sel.SupplierTerms("A", D(50), name="A"),
        "B": sel.SupplierTerms("B", D(10), name="B"),
    }
    items = [
        sel.PlanItem(1, "X", D(1), (offer("A", "100"), offer("B", "98"))),
        sel.PlanItem(2, "Y", D(1), (offer("A", "100"), offer("B", "98"))),
    ]

    got = plan(items, terms)

    assert got.recommended is not None and got.recommended.suppliers == ("B",) and got.recommended.total == D(206)


def test_at_most_the_rules_number_of_suppliers_are_used() -> None:
    items = [sel.PlanItem(n, f"I{n}", D(1), (offer(f"S{n}", "10"),)) for n in range(1, 5)]  # four items, four suppliers
    terms = {f"S{n}": sel.SupplierTerms(f"S{n}") for n in range(1, 5)}

    got = sel.plan_award(items, terms, max_suppliers=3)

    assert got.recommended is None and got.reason.startswith("No plan: no set of at most 3 suppliers")
    assert sel.plan_award(items, terms, max_suppliers=4).recommended is not None


# ---- the walk-away --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("price", "allowed"), [("900.90", True), ("900.91", False), ("900.89", True)])
def test_a_price_exactly_at_the_walk_away_is_inside_it_and_a_paisa_over_is_not(price: str, allowed: bool) -> None:
    item = sel.PlanItem(1, "Copper", D(200), (offer("SH", price),), D("900.90"))

    assert (len(item.usable()) == 1) is allowed
    got = sel.plan_award([item], TERMS)
    assert (got.recommended is not None) is allowed
    if not allowed:
        assert got.uncovered == (1,) and got.reason == "No plan: Copper has no price inside its walk-away"


def test_an_item_without_a_walk_away_takes_any_price() -> None:
    item = sel.PlanItem(1, "Copper", D(200), (offer("SH", "5000"),), None)

    assert sel.plan_award([item], TERMS).recommended is not None


# ---- conditions on a quote --------------------------------------------------------------------------------------


def test_a_supplier_below_its_minimum_order_value_is_not_used_and_exactly_at_it_is() -> None:
    # B quotes only X at 96 (goods 96); its minimum is 96.00 or 96.01
    items = [
        sel.PlanItem(1, "X", D(1), (offer("A", "100"), offer("B", "96"))),
        sel.PlanItem(2, "Y", D(1), (offer("A", "100"),)),
    ]
    at = {**FREE, "B": sel.SupplierTerms("B", min_order_value=D("96.00"), name="B")}
    over = {**FREE, "B": sel.SupplierTerms("B", min_order_value=D("96.01"), name="B")}

    assert plan(items, at).recommended.orders == 2  # type: ignore[union-attr]
    got = plan(items, over)
    assert got.recommended is not None and got.recommended.suppliers == ("A",) and got.mix is None


def test_the_minimum_order_value_counts_the_goods_before_gst_and_not_the_freight() -> None:
    # B's goods are 96; its freight of 10 does not help it reach a minimum of 100
    items = [
        sel.PlanItem(1, "X", D(1), (offer("A", "100"), offer("B", "96"))),
        sel.PlanItem(2, "Y", D(1), (offer("A", "100"),)),
    ]
    terms = {**FREE, "B": sel.SupplierTerms("B", D(10), D(100), name="B")}

    assert plan(items, terms).recommended.suppliers == ("A",)  # type: ignore[union-attr]


def test_an_all_or_none_supplier_takes_everything_it_quoted_or_is_not_used() -> None:
    items = [
        sel.PlanItem(1, "X", D(1), (offer("A", "100"), offer("C", "90"))),
        sel.PlanItem(2, "Y", D(1), (offer("A", "100"), offer("C", "105"))),
    ]
    free = plan(items, FREE)
    assert free.recommended is not None and free.recommended.orders == 2  # X to C, Y to A: 190 against 200 (5%)

    all_or_none = plan(items, {**FREE, "C": sel.SupplierTerms("C", all_or_none=True, name="C")})

    # C must take both X and Y (195) or nothing; that beats A for both (200) and no mix with A can be made
    assert all_or_none.recommended is not None and all_or_none.recommended.suppliers == ("C",)
    assert all_or_none.recommended.total == D(195) and all_or_none.mix is None


def test_an_all_or_none_supplier_with_a_price_above_a_walk_away_cannot_be_used() -> None:
    items = [
        sel.PlanItem(1, "X", D(1), (offer("A", "100"), offer("C", "90")), D("100")),
        sel.PlanItem(2, "Y", D(1), (offer("A", "100"), offer("C", "105")), D("100")),  # C is above the walk-away here
    ]
    terms = {**FREE, "C": sel.SupplierTerms("C", all_or_none=True, name="C")}

    got = plan(items, terms)

    assert got.recommended is not None and got.recommended.suppliers == ("A",) and got.mix is None


def test_the_conditions_are_reported_in_words() -> None:
    terms = sel.SupplierTerms("DE", D(1500), D("51000"), True, "Deccan")

    got = sel.condition_breaks(terms, {2: D(100), 3: D(500)}, {2: D(100)}, D("42000"))

    assert got == [
        "Deccan supplies only orders of ₹ 51,000.00 or more; this gives it ₹ 42,000.00",
        "Deccan quoted all items or none; this leaves 1 item of its quote out",
    ]
    assert sel.condition_breaks(terms, {2: D(100)}, {2: D(100)}, D("51000")) == []


def test_a_given_assignment_is_judged_with_the_same_rules() -> None:
    # Deccan for everything it quoted, Shree for copper: the plan the example recommends
    given = {1: [("SH", D(200))], 2: [("DE", D(100))], 3: [("DE", D(500))]}
    assert sel.evaluate(ROUND_2, TERMS, given).total == D("230250.00")  # type: ignore[union-attr]
    # Pune's bearing is fine, Pune's gasket is above the walk-away
    assert sel.evaluate(ROUND_2, TERMS, {**given, 3: [("PU", D(500))]}) is None
    # one supplier too many
    four = {1: [("SH", D(200))], 2: [("PU", D(100))], 3: [("DE", D(500))]}
    assert sel.evaluate(ROUND_2, TERMS, four, max_suppliers=2) is None
    assert sel.evaluate(ROUND_2, TERMS, four, max_suppliers=3).total == D("232050.00")  # type: ignore[union-attr]


# ---- the plan on a real RFQ ---------------------------------------------------------------------------------------

LAST_PAID = {"CU": "858.00", "BR": "415.00", "GK": "18.50"}
QTY = {"CU": "200", "BR": "100", "GK": "500"}
FREIGHT = {"S1": "3000", "S2": "2000", "S3": "1500"}  # Shree, Pune, Deccan


def _rfq(shop: Session, outbox: Outbox) -> str:
    """Copper 200, bearing 100 and gasket 500, needed in fourteen days, out to S1, S2 and S3, with the last prices paid
    that give the walk-aways 900.90, 435.75 and 19.43. S1 is Shree, S2 Pune, S3 Deccan."""
    _auto_send(shop)
    for code, name in (("CU", "Copper"), ("BR", "Bearing"), ("GK", "Gasket")):
        shop.execute(
            text(
                "insert into item (code, name, category_code, base_uom, purchase_uom, active, stocked, gst_rate_before, "
                "gst_rate_after) values (:c, :n, 'C1', 'NOS', 'NOS', true, true, 18, 18)"
            ),
            {"c": code, "n": name},
        )
        shop.execute(
            text(
                "insert into order_history (po_no, line_no, item_code, location_code, ordered_on, qty, uom, unit_price) "
                "values (:po, 1, :i, 'WH-BLR', '2026-10-01', 10, 'NOS', :p)"
            ),
            {"po": f"OLD-{code}", "i": code, "p": LAST_PAID[code]},
        )
    shop.execute(  # every line is worth negotiating, so each has the walk-away of the owner's example
        text(
            "insert into org_setting (key, value) values ('negotiation_line_value', '1') "
            "on conflict (key) do update set value = excluded.value"
        )
    )
    shop.commit()
    request = _request(
        shop,
        "R-PLAN",
        [(c, QTY[c], None, "C1") for c in ("CU", "BR", "GK")],
        total="250000",
    )
    _owner_rule(shop)
    return _source(shop, request).rfqs[0]


def _owner_rule(shop: Session) -> None:
    selection_rule.save_rule(
        shop,
        sod.user(1),
        effective_from=TODAY,
        split_min_saving_pct=D("2"),
        max_suppliers=3,
        note="owner decision",
    )


def _quote(shop: Session, rfq: str, supplier: str, prices: dict[int, str], **kw: object) -> str:
    return quotes.enter_quote(
        shop,
        rfq,
        quotes.QuoteInput(
            supplier_code=supplier,
            valid_until=date(2026, 12, 31),
            freight=D(FREIGHT[supplier]),
            lines=[quotes.QuoteLineInput(n, D(p), D(18), delivery_days=5) for n, p in prices.items()],
            **kw,  # type: ignore[arg-type]
        ),
        sod.user(1),
    )


def _round_two(shop: Session, outbox: Outbox, **deccan: object) -> str:
    rfq = _rfq(shop, outbox)
    _quote(shop, rfq, "S1", {1: "875", 2: "445", 3: "20"})
    _quote(shop, rfq, "S2", {1: "910", 2: "418", 3: "22"})
    _quote(shop, rfq, "S3", {2: "420", 3: "17.50"}, **deccan)
    return rfq


def test_the_comparison_recommends_the_plan_and_the_api_shows_it(shop: Session, outbox: Outbox) -> None:
    rfq = _round_two(shop, outbox)

    comp = quotes.planned_comparison(shop, rfq, TODAY)

    assert comp.walk_aways == LIMITS
    assert [(x.rfq_line_no, x.recommended, x.walk_away) for x in comp.lines] == [
        (1, "S1", D("900.90")), (2, "S3", D("435.75")), (3, "S3", D("19.43")),
    ]  # fmt: skip
    got = comp.award_plan
    assert got is not None and got["applied"] is True and got["single"] is None
    assert (got["recommended"]["total"], got["recommended"]["orders"]) == (
        "230250.00",
        2,
    )
    assert {s["code"]: s["total"] for s in got["recommended"]["suppliers"]} == {
        "S3": "52250.00",
        "S1": "178000.00",
    }
    assert got["cheapest_per_item"]["total"] == "232050.00"
    assert got["reason"].endswith("Copper to Alpha Traders, Bearing and Gasket to Charlie Works")
    assert "for the whole RFQ" in comp.lines[1].why


def test_taking_the_recommended_plan_needs_no_reason_and_makes_two_orders_worth_the_plan(
    shop: Session, outbox: Outbox
) -> None:
    rfq = _round_two(shop, outbox)

    done = quotes.award(shop, rfq, {1: "S1", 2: "S3", 3: "S3"}, BUYER, as_of=TODAY)

    assert done.complete and done.overridden == [] and done.proposal_id is None
    rows = shop.execute(text("select rfq_line_no, supplier_code, overridden from award order by 1")).all()
    assert [tuple(r) for r in rows] == [
        (1, "S1", False),
        (2, "S3", False),
        (3, "S3", False),
    ]


def test_choosing_pune_for_the_bearing_changes_the_plan_so_it_needs_a_reason(shop: Session, outbox: Outbox) -> None:
    rfq = _round_two(shop, outbox)

    with pytest.raises(
        quotes.QuoteError,
        match="a reason is required: a choice is not the recommended offer",
    ):
        quotes.award(shop, rfq, {1: "S1", 2: "S2", 3: "S3"}, BUYER, as_of=TODAY)


def test_before_round_two_the_plan_is_three_orders(shop: Session, outbox: Outbox) -> None:
    rfq = _rfq(shop, outbox)
    _quote(shop, rfq, "S1", {1: "900", 2: "445", 3: "20"})
    _quote(shop, rfq, "S2", {1: "910", 2: "432", 3: "22"})
    _quote(shop, rfq, "S3", {2: "436", 3: "19.20"})

    comp = quotes.planned_comparison(shop, rfq, TODAY)

    assert [x.recommended for x in comp.lines] == ["S1", "S2", "S3"]
    assert comp.award_plan is not None and comp.award_plan["recommended"]["total"] == "239300.00"
    assert comp.award_plan["recommended"]["orders"] == 3


def test_a_mix_that_saves_under_the_rule_percent_leaves_everything_with_one_supplier(
    shop: Session, outbox: Outbox
) -> None:
    rfq = _rfq(shop, outbox)
    _quote(shop, rfq, "S1", {1: "880", 2: "430", 3: "19"})  # 176,000 + 43,000 + 9,500 + 3,000 = 231,500
    _quote(shop, rfq, "S2", {2: "385"})  # only the bearing: 38,500 + 2,000 freight, a mix of 229,000 saves 1.08%

    comp = quotes.planned_comparison(shop, rfq, TODAY)

    got = comp.award_plan
    assert got is not None and got["single"]["suppliers"][0]["code"] == "S1" and got["mix"] is not None
    assert [x.recommended for x in comp.lines] == ["S1", "S1", "S1"]
    assert D(got["mix_saving_pct"]) < D(2) and got["reason"].startswith(
        "All to Alpha Traders: a mix of 2 suppliers saves"
    )


def test_a_mix_saving_more_than_the_percent_is_recommended_over_one_supplier(shop: Session, outbox: Outbox) -> None:
    rfq = _rfq(shop, outbox)
    _quote(shop, rfq, "S1", {1: "880", 2: "430", 3: "19"})
    _quote(shop, rfq, "S2", {2: "350"})  # only the bearing: 35,000 + 2,000 freight, a mix of 225,500 saves 2.59%

    comp = quotes.planned_comparison(shop, rfq, TODAY)

    got = comp.award_plan
    assert got is not None and D(got["mix_saving_pct"]) >= D(2)
    assert [x.recommended for x in comp.lines] == ["S1", "S2", "S1"]
    assert got["recommended"]["total"] == got["mix"]["total"]


# ---- above the walk-away -------------------------------------------------------------------------------------------


def test_a_price_above_the_walk_away_needs_a_reason(shop: Session, outbox: Outbox) -> None:
    rfq = _round_two(shop, outbox)

    with pytest.raises(
        quotes.QuoteError,
        match="a reason is required: .*a price is above the walk-away",
    ):
        quotes.award(shop, rfq, {1: "S2", 2: "S3", 3: "S3"}, BUYER, as_of=TODAY)  # Pune's copper is 910 over 900.90
    assert shop.execute(text("select count(*) from award")).scalar_one() == 0


def test_a_price_above_the_walk_away_with_a_reason_waits_for_the_manager_and_is_awarded_on_approval(
    shop: Session, outbox: Outbox
) -> None:
    rfq = _round_two(shop, outbox)
    reason = "Pune is the only supplier with stock this month"

    got = quotes.award(shop, rfq, {1: "S2", 2: "S3", 3: "S3"}, BUYER, reason=reason, as_of=TODAY)

    assert got.proposal_id is not None and got.awarded == {}
    assert shop.execute(text("select count(*) from award")).scalar_one() == 0
    action, permission, status, always = shop.execute(
        text("select action, required_permission, status, payload->'manager_always'->>0 from proposal where id = :i"),
        {"i": got.proposal_id},
    ).one()
    assert (action, permission, status) == (
        "rfq.award_short",
        "sourcing.route_approve",
        "pending",
    )
    assert always == "a price above the walk-away (line 1: Bravo Supplies ₹ 910.00 is above the walk-away ₹ 900.90)"
    assert got.why == f"Waiting for the Manager: {always}"  # the screen is told the real reason, not "too few quotes"
    assert shop.execute(text("select status from rfq where no = :n"), {"n": rfq}).scalar_one() == "award_proposed"

    proposals.approve(shop, got.proposal_id, _logins(shop)["procurement"])

    rows = shop.execute(text("select rfq_line_no, supplier_code, reason from award order by 1")).all()
    assert [r[:2] for r in rows] == [(1, "S2"), (2, "S3"), (3, "S3")]
    assert rows[0][2] == reason
    audited = shop.execute(
        text("select after->'above_walk_away' from audit_event where action = 'rfq.award'")
    ).scalar_one()
    assert audited == ["line 1: Bravo Supplies ₹ 910.00 is above the walk-away ₹ 900.90"]


def test_a_service_never_selects_a_price_above_the_walk_away(shop: Session, outbox: Outbox) -> None:
    rfq = _round_two(shop, outbox)

    with pytest.raises(quotes.QuoteError, match="the Manager's approval are needed above the walk-away"):
        quotes.award(
            shop,
            rfq,
            {1: "S2", 2: "S3", 3: "S3"},
            quotes.SERVICE,
            reason="x",
            as_of=TODAY,
        )


@pytest.mark.parametrize(("price", "waits"), [("900.90", False), ("900.91", True)])
def test_a_price_exactly_at_the_walk_away_is_awarded_and_a_paisa_over_waits_for_the_manager(
    shop: Session, outbox: Outbox, price: str, waits: bool
) -> None:
    rfq = _rfq(shop, outbox)
    _quote(shop, rfq, "S1", {1: price, 2: "430", 3: "19"})
    _quote(shop, rfq, "S2", {1: "950", 2: "431", 3: "19"})

    done = quotes.award(shop, rfq, {1: "S1", 2: "S1", 3: "S1"}, BUYER, reason="the plan", as_of=TODAY)

    assert (done.proposal_id is not None) is waits


# ---- a supplier's conditions on its quote ----------------------------------------------------------------------------


def test_the_conditions_are_kept_with_the_quote_and_shown(shop: Session, outbox: Outbox) -> None:
    rfq = _round_two(shop, outbox, min_order_value=D("50000"), all_or_none=True)

    row = shop.execute(
        text("select min_order_value, all_or_none from quote where rfq_no = :n and supplier_code = 'S3'"),
        {"n": rfq},
    ).one()
    assert tuple(row) == (D("50000.00"), True)
    shown = {
        s["supplier_code"]: (s["min_order_value"], s["all_or_none"])
        for s in quotes.planned_comparison(shop, rfq, TODAY).suppliers
    }
    assert shown == {
        "S1": (None, False),
        "S2": (None, False),
        "S3": (D("50000.00"), True),
    }


def test_a_minimum_order_value_the_plan_cannot_meet_leaves_no_plan_and_the_award_is_refused(
    shop: Session, outbox: Outbox
) -> None:
    rfq = _round_two(shop, outbox, min_order_value=D("51000"))  # Deccan's bearing and gasket are 50,750 before freight

    comp = quotes.planned_comparison(shop, rfq, TODAY)

    assert comp.award_plan is not None and comp.award_plan["recommended"] is None
    assert comp.award_plan["reason"].startswith("No plan: no set of at most 3 suppliers")
    with pytest.raises(
        quotes.QuoteError,
        match="Charlie Works supplies only orders of ₹ 51,000.00 or more",
    ):
        quotes.award(shop, rfq, {2: "S3", 3: "S3"}, BUYER, reason="the plan", as_of=TODAY)


def test_an_all_or_none_quote_cannot_be_awarded_in_part(shop: Session, outbox: Outbox) -> None:
    rfq = _round_two(shop, outbox, all_or_none=True)

    with pytest.raises(
        quotes.QuoteError,
        match="Charlie Works quoted all items or none; this leaves 1 item",
    ):
        quotes.award(
            shop,
            rfq,
            {1: "S1", 2: "S3", 3: "S1"},
            BUYER,
            reason="gasket from Shree",
            as_of=TODAY,
        )
    # all of it is fine
    assert quotes.award(shop, rfq, {1: "S1", 2: "S3", 3: "S3"}, BUYER, as_of=TODAY).complete


def test_the_award_preview_names_a_price_above_the_walk_away_and_the_manager(shop: Session, outbox: Outbox) -> None:
    rfq = _round_two(shop, outbox)

    shown = quotes.award_preview(shop, rfq, {1: "S2", 2: "S3", 3: "S3"}, None, 7, TODAY)

    assert shown["above_walk_away"] == ["line 1: Bravo Supplies ₹ 910.00 is above the walk-away ₹ 900.90"]
    assert shown["decider"] == "manager" and shown["reason_required"] is True


def test_an_item_never_bought_here_has_no_walk_away_for_an_award(shop: Session, outbox: Outbox) -> None:
    rfq = _rfq(shop, outbox)
    shop.execute(text("delete from order_history where item_code = 'CU'"))
    shop.commit()
    _quote(shop, rfq, "S1", {1: "875", 2: "445", 3: "20"})
    _quote(shop, rfq, "S2", {1: "910", 2: "418", 3: "22"})

    comp = quotes.planned_comparison(shop, rfq, TODAY)

    assert comp.walk_aways == {
        2: D("435.75"),
        3: D("19.43"),
    }  # the copper has none, so any price is inside it
    assert comp.lines[0].walk_away is None
    done = quotes.award(shop, rfq, {1: "S2"}, BUYER, reason="Pune has stock", as_of=TODAY)
    assert done.proposal_id is None and done.awarded == {1: "S2"}


def test_a_revision_that_states_no_conditions_keeps_the_previous_ones(shop: Session, outbox: Outbox) -> None:
    rfq = _round_two(shop, outbox, min_order_value=D("50000"), all_or_none=True)

    _quote(shop, rfq, "S3", {2: "419", 3: "17.50"})  # Deccan's second round says nothing of its conditions

    row = shop.execute(
        text("select revision, min_order_value, all_or_none from quote where rfq_no = :n and supplier_code = 'S3' "
             "order by revision"), {"n": rfq},
    ).all()  # fmt: skip
    assert [tuple(r) for r in row] == [(1, D("50000.00"), True), (2, D("50000.00"), True)]


def test_a_revision_that_states_its_conditions_replaces_them(shop: Session, outbox: Outbox) -> None:
    rfq = _round_two(shop, outbox, min_order_value=D("50000"), all_or_none=True)

    _quote(shop, rfq, "S3", {2: "419", 3: "17.50"}, min_order_value=D("0"), all_or_none=False)

    row = shop.execute(
        text("select min_order_value, all_or_none from quote where no = :n"), {"n": f"{rfq}-S3-R2"}
    ).one()
    assert tuple(row) == (D("0.00"), False)


def test_a_first_quote_with_no_conditions_has_none(shop: Session, outbox: Outbox) -> None:
    rfq = _round_two(shop, outbox)

    row = shop.execute(
        text("select min_order_value, all_or_none from quote where no = :n"), {"n": f"{rfq}-S1-R1"}
    ).one()
    assert tuple(row) == (None, False)


def test_the_plan_taxes_a_suppliers_freight_at_each_items_own_rate_as_the_comparison_does(
    shop: Session, outbox: Outbox
) -> None:
    rfq = _rfq(shop, outbox)
    selection_rule.save_rule(shop, sod.user(1), effective_from=TODAY, input_credit=False, note="GST counted")
    shop.execute(text("update item set gst_rate_before = 5, gst_rate_after = 5 where code in ('BR', 'GK')"))
    shop.commit()
    quotes.enter_quote(
        shop,
        rfq,
        quotes.QuoteInput(
            supplier_code="S1",
            valid_until=date(2026, 12, 31),
            freight=D("3000"),
            lines=[
                quotes.QuoteLineInput(1, D("875"), D("18"), delivery_days=5),
                quotes.QuoteLineInput(2, D("420"), D("5"), delivery_days=5),
                quotes.QuoteLineInput(3, D("18"), D("5"), delivery_days=5),
            ],
        ),
        sod.user(1),
    )

    comp = quotes.planned_comparison(shop, rfq, TODAY)

    got = comp.award_plan
    assert got is not None and got["recommended"] is not None
    (shown,) = got["recommended"]["suppliers"]
    compared = next(s["total_compared"] for s in comp.suppliers if s["supplier_code"] == "S1")
    # the freight is shared over the items by value and each share taxed at its own rate (18, 5 and 5 percent), not all
    # of it at 18 percent: the plan and the comparison agree to the rupee
    assert abs(D(shown["total"]) - compared) < D("0.05")
    assert comp.plan_terms["S1"].fixed == D("3451.99")  # 3,000 plus 451.99 of GST


# ---- only a negotiated line has a walk-away ---------------------------------------------------------------------------


def _negotiated(shop: Session, rfq: str, how: str) -> None:
    """Make line 1 (the copper) negotiated in one of the three ways, or leave it a direct buy."""
    if how == "abc":
        shop.execute(text("update item set abc_class = 'A' where code = 'CU'"))
    elif how == "buyer":
        negotiation_walk_away.change(
            shop, rfq, negotiation_walk_away.ChangeRequest(line=1, price=D("950"), reason="our limit"),
            sod.user(_logins(shop)["buyer"]), TODAY,
        )  # fmt: skip
    elif how == "round":
        quote_no = f"{rfq}-S1-R1"
        shop.execute(
            text(
                "insert into rfq_counter_offer (rfq_no, supplier_code, round, base_quote_no, targets, sent_by, sent_at, "
                "reply_by, response, responded_at) values (:n, 'S1', 1, :q, cast('{\"1\": \"900\"}' as jsonb), 'user:1', now(), :d, 'decline', now())"
            ),
            {"n": rfq, "q": quote_no, "d": TODAY},
        )
    shop.commit()


@pytest.mark.parametrize(("how", "gated"), [("none", False), ("abc", True), ("buyer", True), ("round", True)])
def test_only_a_negotiated_line_has_a_walk_away_and_a_direct_buy_is_awarded_at_any_price(
    shop: Session, outbox: Outbox, how: str, gated: bool
) -> None:
    rfq = _rfq(shop, outbox)
    shop.execute(  # no line or RFQ is worth negotiating by its value; the copper is dear against 858 last paid
        text("insert into org_setting (key, value) values ('negotiation_line_value', '100000000'), "
             "('negotiation_rfq_value', '100000000') on conflict (key) do update set value = excluded.value")
    )  # fmt: skip
    _quote(shop, rfq, "S1", {1: "1100", 2: "420", 3: "18"})
    _quote(shop, rfq, "S2", {1: "1150", 2: "418", 3: "22"})
    _negotiated(shop, rfq, how)

    walk = award_walk_away.for_rfq(shop, rfq, TODAY)
    done = quotes.award(shop, rfq, {1: "S1"}, BUYER, reason="the copper is needed", as_of=TODAY)

    assert (1 in walk) is gated
    assert (done.proposal_id is not None) is gated  # gated: the Manager decides; otherwise it is awarded
    if not gated:
        assert done.awarded == {1: "S1"}


def test_changing_an_autopilot_order_to_a_supplier_above_the_walk_away_is_refused_in_words_and_changes_nothing(
    shop: Session, outbox: Outbox
) -> None:
    rfq = _round_two(shop, outbox)
    assert quotes.award(shop, rfq, {1: "S1", 2: "S3", 3: "S3"}, BUYER, as_of=TODAY).complete
    tenant, now = shop.info["slug"], datetime.combine(TODAY, time(12), IST)
    ordering.order_request(shop, tenant, "R-PLAN", sod.user(1), as_of=TODAY, consolidate=False, now=now)
    po = shop.execute(text("select * from po where supplier_code = 'S1'")).mappings().one()
    shop.execute(
        text(
            "insert into autopilot_po_release (po_no, version, case_keys, basis, policy_revision, drafted_at, "
            "available_at, state) values (:n, :v, '{}', cast(:b as jsonb), 1, :at, :at, 'held')"
        ),
        {
            "n": po["no"],
            "v": po["version"],
            "at": now,
            "b": json.dumps(comparison_basis(shop, dict(po), TODAY), default=str),
        },
    )
    shop.commit()
    buyer = sod.user(_logins(shop)["buyer"])
    choice = [{"rfq_no": rfq, "line_no": 1, "supplier_code": "S2", "qty": D(200)}]  # Pune's copper is 910 over 900.90

    with pytest.raises(autopilot_release.ReleaseError, match="needs the Manager's approval") as raised:
        autopilot_release.override_selection(
            shop, tenant, po["no"], po["version"], buyer, "Pune has stock", choice, now=now
        )

    assert raised.value.status == 422
    assert "quote-count" not in str(raised.value)
    assert shop.execute(text("select status from po where no = :n"), {"n": po["no"]}).scalar_one() == po["status"]
    awards = shop.execute(
        text("select supplier_code, lapsed_at is null from award where rfq_no = :n and rfq_line_no = 1"), {"n": rfq}
    ).all()
    assert [tuple(a) for a in awards] == [("S1", True)]
    assert (
        shop.execute(text("select state from autopilot_po_release where po_no = :n"), {"n": po["no"]}).scalar_one()
        == "held"
    )
    assert shop.execute(text("select count(*) from proposal where action = 'rfq.award_short'")).scalar_one() == 0


# ---- the weighted rule: the plan is ranked by score, with the cost totals counted as ever --------------------------


WEIGHTS = sel.Weights(D(50), D(30), D(15), D(5))


def marked(strong: str, fair: str, weak: str) -> list[sel.PlanItem]:
    """Copper 200, bearing 100 and gasket 500 with no walk-away: Shree and Deccan's marks given as (delivery, quality,
    terms) all alike, `strong` the one the rule ranks first on bearing and gasket, copper only Shree or Pune quoted."""
    grade = {"strong": D(1), "fair": D("0.6"), "weak": D("0.3")}
    code = {"SH": "SH", "DE": "DE", "PU": "PU"}
    level = {strong: grade["strong"], fair: grade["fair"], weak: grade["weak"]}

    def marks(order: list[str]) -> tuple[sel.OfferMarks, ...]:
        return tuple(sel.OfferMarks(code[c], i, level[c], level[c], level[c]) for i, c in enumerate(order))

    items = example(
        [("SH", "875"), ("PU", "910")], [("SH", "445"), ("PU", "418"), ("DE", "420")],
        [("SH", "20"), ("PU", "22"), ("DE", "17.50")],
    )  # fmt: skip
    order = {1: [c for c in (strong, fair, weak) if c != "DE"], 2: [strong, fair, weak], 3: [strong, fair, weak]}
    return [
        sel.PlanItem(i.key, i.label, i.qty, i.offers, None, marks(order[i.key])) for i in items
    ]  # fmt: skip


def test_the_cost_rule_keeps_all_to_shree_because_the_mix_saves_under_two_percent() -> None:
    got = plan(marked("DE", "SH", "PU"))  # no weights: the marks are not used

    assert got.recommended is not None and got.recommended.orders == 1 and got.recommended.total == D("232500.00")
    assert got.recommended.score is None


def test_the_weighted_rule_recommends_the_mix_when_it_scores_higher_and_counts_freight_once_for_each_supplier() -> None:
    # Given Deccan marked best on delivery, quality and terms, then Shree, then Pune
    got = plan(marked("DE", "SH", "PU"), weights=WEIGHTS)

    # Then the mix of Shree and Deccan scores 84.5 against 79.5 for all to Shree, and its total has each freight once
    assert got.single is not None and got.mix is not None and got.recommended is got.mix
    assert (got.single.score, got.mix.score) == (D("79.5"), D("84.5"))
    assert (got.mix.total, got.mix.orders) == (D("230250.00"), 2)
    assert {c: got.mix.of_supplier(c) for c in got.mix.suppliers} == {"SH": D("178000.00"), "DE": D("52250.00")}
    assert got.single.total == D("232500.00")
    assert "scores 84.5 (₹ 2,30,250.00) against 79.5 for all to Shree" in got.reason


def test_the_weighted_rule_keeps_one_supplier_when_it_scores_higher_than_any_mix() -> None:
    got = plan(marked("SH", "DE", "PU"), weights=WEIGHTS)  # Shree is marked best everywhere

    assert got.recommended is got.single and got.single is not None
    assert got.single.score == D("99.5")  # 49.5 for the price part (230,250 over 232,500) and 50 for the marks
    assert got.mix is None or (got.mix.score or D(0)) < got.single.score  # the rule never gives Deccan an item
    assert got.reason.startswith("All to Shree scores 99.5")


def test_an_equal_score_goes_to_the_plan_with_fewer_orders_and_then_the_lower_total() -> None:
    flat = [sel.PlanItem(i.key, i.label, i.qty, i.offers, None, ()) for i in marked("SH", "DE", "PU")]  # nothing marked

    got = plan(flat, weights=sel.Weights(D(0), D(1), D(1), D(1)))  # the price does not count: every plan scores 0

    assert got.single is not None and got.mix is not None
    assert got.single.score == got.mix.score == D("0.0") and got.recommended is got.single


def test_the_weighted_rule_still_uses_only_prices_inside_the_walk_away() -> None:
    items = [
        sel.PlanItem(i.key, i.label, i.qty, i.offers, D("419") if i.key == 2 else None, i.marks)
        for i in marked("DE", "SH", "PU")
    ]  # Deccan's 420 for the bearing is above its walk-away

    got = plan(items, weights=WEIGHTS)

    assert got.recommended is not None and ("DE", D(100)) not in got.recommended.of_item(2)


def test_the_price_part_of_a_plan_is_the_cheapest_total_over_its_own_and_is_a_hundred_for_the_cheapest() -> None:
    got = plan(marked("DE", "SH", "PU"), weights=sel.Weights(D(1), D(0), D(0), D(0)))  # only the price counts

    assert got.single is not None and got.mix is not None
    assert (got.mix.total, got.mix.score) == (D("230250.00"), D("100.0"))  # the cheapest of all
    assert (got.single.total, got.single.score) == (D("232500.00"), D("99.0"))  # 230250 over 232500
    assert got.recommended is got.mix


def test_the_comparison_builds_the_plan_for_the_weighted_rule_too_with_scores_and_the_cost_totals(
    shop: Session, outbox: Outbox
) -> None:
    # Given a company whose selection rule is the weighted 50/30/15/5 and the owner's round 2 quotes
    selection_rule.save_rule(shop, sod.user(1), effective_from=TODAY, method="weighted", weights=WEIGHTS)
    rfq = _round_two(shop, outbox)

    # When the RFQ is compared
    comp = quotes.planned_comparison(shop, rfq, TODAY)

    # Then the whole-RFQ plan exists, is ranked by score and shows what each supplier's order costs with freight once
    got = comp.award_plan
    assert got is not None and got["method"] == "weighted"
    best = got["recommended"]
    assert best is not None and best["score"] is not None and 0 <= D(best["score"]) <= 100
    assert best["total"] == str(sum((D(s["total"]) for s in best["suppliers"]), D(0)))
    assert all(D(s["charges"]) >= 0 and s["items"] for s in best["suppliers"])
    for plan_name in ("single", "mix"):
        other = got[plan_name]
        assert other is None or D(other["score"]) <= D(best["score"])  # the recommended one scores most
    # and the lines recommend what the plan says
    assert {x.rfq_line_no: x.recommended for x in comp.lines if x.recommended} == {
        int(line): parts[0]["supplier"] for line, parts in best["lines"].items() if len(parts) == 1
    }


def test_the_cost_rule_plan_has_no_score(shop: Session, outbox: Outbox) -> None:
    rfq = _round_two(shop, outbox)

    got = quotes.planned_comparison(shop, rfq, TODAY).award_plan

    assert got is not None and got["method"] == "total_cost" and got["recommended"]["score"] is None
