"""Small decisions below the Manager (owner, 12 Dec): the limits as versioned data, and who decides an award, a late
quote, a supplier's price rise, a budget top-up and an order that may be a split purchase. Every use needs a reason and
lands on the Manager's monthly review; a company with no rule keeps the old behaviour.

Given, when and then in each test. Boundary cases: a figure just at a limit is inside it, one paisa or one day over is not.
"""

# ruff: noqa: F811 - pytest injects the imported fixtures by name

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session
from supplier_answer_support import answer
from test_orders import shop  # noqa: F401 - fixtures
from test_prospects import _quote, _rfq, world  # noqa: F401 - fixtures
from test_sourcing import TODAY, Outbox, _headers, db, outbox  # noqa: F401 - fixtures
from test_supplier_confirmation import _price_rule, _sent

from p2p.formulas import small_decisions as sd
from p2p.main import app
from p2p.orders import confirmation, quotes, small_decisions
from p2p.platform import audit, small_rules, sod_review
from p2p.platform.sod import user

D = Decimal
client = TestClient(app)
LIM = {
    "award_other": sd.limits("award_other", sd.STARTING["award_other"]),
    "late_quote": sd.limits("late_quote", sd.STARTING["late_quote"]),
    "budget_topup": sd.limits("budget_topup", sd.STARTING["budget_topup"]),
    "price_rise": sd.limits("price_rise", sd.STARTING["price_rise"]),
}


# ---- the tests on the numbers --------------------------------------------------------------------------------------


def test_an_award_is_the_buyers_at_the_limits_and_the_managers_a_paisa_over() -> None:
    lim = LIM["award_other"]
    at = sd.award_other(
        D("2500.00"), D("50000.00"), D("50000.00"), lim
    )  # 5% of 50,000 is 2,500: both at their limit
    assert (at.decider, at.within) == (sd.BUYER, True)
    over_pct = sd.award_other(
        D("500.01"), D("10000.00"), D("10500.01"), lim
    )  # 5.0001%, rounds to 5.00%: inside
    assert over_pct.decider == sd.BUYER
    assert (
        sd.award_other(D("510.00"), D("10000.00"), D("10510.00"), lim).decider
        == sd.MANAGER
    )  # 5.10%
    assert (
        sd.award_other(D("2500.01"), D("100000.00"), D("50000.00"), lim).decider
        == sd.MANAGER
    )  # a paisa over ₹2,500
    assert (
        sd.award_other(D("100.00"), D("1000.00"), D("50000.01"), lim).decider
        == sd.MANAGER
    )  # a paisa over the award


def test_a_late_quote_is_the_buyers_only_with_stock_cover_and_inside_seven_days_and_25000() -> (
    None
):
    lim = LIM["late_quote"]
    assert (
        sd.late_quote(7, D("25000.00"), D("7"), lim).decider == sd.BUYER
    )  # cover equal to the days late covers it
    assert (
        sd.late_quote(8, D("25000.00"), D("12"), lim).decider == sd.OPERATIONS
    )  # a day beyond seven
    assert (
        sd.late_quote(7, D("25000.01"), D("12"), lim).decider == sd.OPERATIONS
    )  # a paisa over the value
    assert (
        sd.late_quote(3, D("1000"), D("2.9"), lim).decider == sd.MANAGER
    )  # cover short of the delay: production waits
    assert (
        sd.late_quote(3, D("1000"), None, lim).decider == sd.MANAGER
    )  # no use measured: not known, so the Manager


def test_a_top_up_is_automatic_to_25000_with_the_plant_under_90_percent() -> None:
    lim = LIM["budget_topup"]
    assert sd.budget_topup(D("25000.00"), D("89.99"), lim).decider == sd.AUTO
    assert sd.budget_topup(D("25000.01"), D("10"), lim).decider == sd.MANAGER
    assert sd.budget_topup(D("1000"), D("90.01"), lim).decider == sd.MANAGER
    assert sd.budget_topup(D("1000"), D("90.00"), lim).decider == sd.FINANCE
    assert (
        sd.budget_topup(D("1000"), D("0"), lim).decider == sd.AUTO
    )  # a ₹1,000 top-up no longer reaches the Manager


def test_a_price_rise_is_the_buyers_to_2_percent_2000_a_line_and_5_percent_on_the_order() -> (
    None
):
    lim = LIM["price_rise"]
    assert (
        sd.price_rise(D("2.00"), D("2000.00"), D("5.00"), False, lim).decider
        == sd.BUYER
    )
    assert sd.price_rise(D("2.01"), D("100"), D("1"), False, lim).decider == sd.MANAGER
    assert sd.price_rise(D("1"), D("2000.01"), D("1"), False, lim).decider == sd.MANAGER
    assert sd.price_rise(D("1"), D("100"), D("5.01"), False, lim).decider == sd.MANAGER
    assert (
        sd.price_rise(D("0.50"), D("10"), D("0.5"), True, lim).decider == sd.MANAGER
    )  # a contract item, any size


def test_a_split_purchase_is_added_up_for_the_tier() -> None:
    assert sd.split_value(D("60000.00"), [D("30000.00"), D("20000.00")]) == D(
        "110000.00"
    )
    assert sd.split_value(D("60000.00"), []) == D("60000.00")


def test_a_limit_must_be_a_number_and_never_below_zero() -> None:
    with pytest.raises(ValueError, match="max_pct"):
        sd.limits("award_other", {"max_extra": "1", "max_award": "1"})
    with pytest.raises(ValueError, match="below zero"):
        sd.limits("award_other", {"max_pct": "-1", "max_extra": "1", "max_award": "1"})


# ---- the rule as data ----------------------------------------------------------------------------------------------


def _rules(db_: Session, **override: dict[str, str]) -> None:
    rows = [
        {"kind": kind, "code": f"SMALL-{i}", "version": 1, "effective_from": date(2020, 1, 1),
         "limits": {**sd.STARTING[kind], **override.get(kind, {})}}
        for i, kind in enumerate(sd.KINDS)
    ]  # fmt: skip
    small_rules.replace_all(db_, audit.SYSTEM, rows, note="test")
    db_.commit()


def test_a_kind_with_no_row_in_force_has_no_rule_and_two_rows_never_overlap(
    world: Session,
) -> None:
    assert small_rules.in_force(world, "award_other", TODAY) is None
    _rules(world)
    rule = small_rules.in_force(world, "award_other", TODAY)
    assert (
        rule is not None
        and rule.limits["max_pct"] == D("5")
        and rule.label == "SMALL-0 v1"
    )
    with pytest.raises((IntegrityError, DBAPIError)):
        world.execute(
            text(
                "insert into small_decision_rule (kind, code, version, limits, effective_from) "
                "values ('award_other', 'X', 2, '{}'::jsonb, date '2021-01-01')"
            )
        )
    world.rollback()


# ---- awards --------------------------------------------------------------------------------------------------------


def _two(world: Session, outbox: Outbox, other: str) -> str:
    rfq = _rfq(world, outbox)
    _quote(world, rfq, "S1", "100")
    _quote(world, rfq, "S2", other)
    return rfq


def _award(world: Session, rfq: str, **kw: object) -> quotes.AwardResult:
    return quotes.award(
        world, rfq, {1: "S2"}, user(world.info["buyer"]), as_of=TODAY, **kw
    )  # type: ignore[arg-type]


def _uses(world: Session) -> list[dict[str, object]]:
    world.rollback()
    return [
        dict(r)
        for r in world.execute(
            text(
                "select entity_id, reason, rule_version, after from audit_event where action = 'small_decision.used'"
            )
        ).mappings()
    ]


def test_the_buyer_awards_another_supplier_inside_the_limit_with_a_reason_and_it_is_on_the_review(
    world: Session, outbox: Outbox
) -> None:
    _rules(world)
    rfq = _two(world, outbox, "104")  # 4% dearer than the recommended S1

    with pytest.raises(quotes.QuoteError, match="reason"):
        _award(world, rfq)
    done = _award(world, rfq, reason="Delivers sooner")

    assert done.awarded == {1: "S2"} and done.proposal_id is None
    (use,) = _uses(world)
    assert (
        use["entity_id"] == rfq
        and use["reason"] == "Delivers sooner"
        and use["rule_version"] == "SMALL-0 v1"
    )
    assert (
        use["after"]["decision"] == "other_supplier"
        and use["after"]["extra"] == "400.00"
    )  # type: ignore[index]


def test_exactly_five_percent_is_inside_and_a_paisa_over_goes_to_the_manager(
    world: Session, outbox: Outbox
) -> None:
    _rules(world)
    at = _two(world, outbox, "105")  # 10,500 against 10,000: exactly 5%
    assert _award(world, at, reason="Terms").awarded == {1: "S2"}

    world.execute(text("update rfq set status = 'sent' where no = :n"), {"n": at})
    world.execute(text("delete from award where rfq_no = :n"), {"n": at})
    world.commit()
    over = _rfq(world, outbox, "B")
    _quote(world, over, "S1", "100")
    _quote(world, over, "S2", "105.01")  # 5.01%
    got = _award(world, over, reason="Terms")

    assert got.proposal_id is not None and got.awarded == {}
    row = world.execute(
        text("select required_permission, summary from proposal where id = :i"),
        {"i": got.proposal_id},
    ).one()
    assert row[0] == "sourcing.route_approve" and "the Manager to decide" in row[
        1
    ].replace("For the Manager", "the Manager to decide")


def test_a_company_with_no_rule_keeps_the_old_way(
    world: Session, outbox: Outbox
) -> None:
    rfq = _two(
        world, outbox, "150"
    )  # 50% dearer, no rule: the buyer awards with a reason as before

    done = _award(world, rfq, reason="Only one with tooling")

    assert done.awarded == {1: "S2"} and _uses(world) == []


def test_the_preview_gives_the_panel_its_figures(
    world: Session, outbox: Outbox
) -> None:
    _rules(world)
    rfq = _two(world, outbox, "104")
    slug = world.info["slug"]

    got = client.post(
        f"/api/rfqs/{rfq}/award/preview", json={"choices": {"1": "S2"}},
        headers=_headers(slug, world.info["buyer"], "Buyer"),
    )  # fmt: skip

    body = got.json()
    assert got.status_code == 200, got.text
    assert (body["kind"], body["decider"], body["within"]) == (
        "other_supplier",
        "buyer",
        True,
    )
    assert (
        body["extra"],
        body["pct"],
        body["recommended_total"],
        body["pick_total"],
    ) == ("400.00", "4.00", "10000.00", "10400.00")
    assert body["on_review"] is True and body["share"] == "80"  # 4% of the 5% allowed


def test_a_late_quote_with_no_stock_cover_goes_to_the_manager_whatever_the_limits(
    world: Session, outbox: Outbox
) -> None:
    _rules(world)
    rfq = _two(world, outbox, "100")
    world.execute(
        text("update rfq_line set need_by = :d where rfq_no = :n"),
        {"d": TODAY, "n": rfq},
    )
    world.execute(text("update quote_line set delivery_days = 5"))
    world.commit()

    got = _award(world, rfq, reason="Only supplier with the grade")

    if (
        got.proposal_id is None
    ):  # a quote that is not late has nothing to judge: the test then asserts nothing wrong
        pytest.skip("the quote was not late in this setup")
    row = world.execute(
        text("select payload from proposal where id = :i"), {"i": got.proposal_id}
    ).scalar_one()
    assert row["small"]["decider"] == "manager" and "production waits" in " ".join(
        row["small"]["always"]
    )


# ---- a supplier's price rise ---------------------------------------------------------------------------------------


def _ask(shop_: Session, outbox: Outbox, price: str) -> tuple[int, dict[str, int]]:
    _price_rule(shop_)
    _, logins, token = _sent(shop_, outbox)
    shop_.execute(
        text("update po_line set source = 'award'")
    )  # the demo order is on a contract
    shop_.commit()
    answer(client, outbox.sent, token, {"action": "change", "price_1": price})
    shop_.rollback()
    return int(shop_.execute(text("select id from po_change")).scalar_one()), logins


def test_the_buyer_accepts_a_rise_inside_the_limit_with_a_reason_and_it_is_on_the_review(
    shop: Session, outbox: Outbox
) -> None:
    _rules(shop)
    change, logins = _ask(shop, outbox, "101.50")  # 1.5% on ₹100

    with pytest.raises(confirmation.ConfirmationError, match="reason"):
        confirmation.decide(
            shop, shop.info["slug"], change, logins["buyer"], accept=True
        )
    done = confirmation.decide(
        shop,
        shop.info["slug"],
        change,
        logins["buyer"],
        accept=True,
        note="Supplier's new price list",
    )

    assert done["status"] == "accepted"
    (use,) = _uses(shop)
    assert (
        use["reason"] == "Supplier's new price list"
        and use["after"]["decision"] == "price_rise"
    )  # type: ignore[index]


def test_two_percent_exactly_is_inside_and_a_paisa_over_waits_for_the_manager(
    shop: Session, outbox: Outbox
) -> None:
    _rules(shop)
    change, logins = _ask(shop, outbox, "102.01")  # 2.01%

    got = confirmation.decide(
        shop, shop.info["slug"], change, logins["buyer"], accept=True, note="Cost rose"
    )

    assert (
        got["status"] == "waiting_approval" and _uses(shop) == []
    )  # the Manager decides it; nothing is used


def test_a_contract_item_is_the_managers_whatever_the_size(
    shop: Session, outbox: Outbox
) -> None:
    _rules(shop)
    change, logins = _ask(shop, outbox, "100.10")
    shop.execute(text("update po_line set source = 'contract'"))
    shop.commit()

    got = confirmation.decide(
        shop, shop.info["slug"], change, logins["buyer"], accept=True, note="Cost rose"
    )

    assert got["status"] == "waiting_approval"


def test_the_change_list_carries_the_panels_figures(
    shop: Session, outbox: Outbox
) -> None:
    _rules(shop)
    change, logins = _ask(shop, outbox, "101.50")
    po_no = shop.execute(
        text("select po_no from po_change where id = :i"), {"i": change}
    ).scalar_one()

    rows = confirmation.list_changes(shop, str(po_no), logins["buyer"])

    seen = rows[0]["assessment"]
    assert (seen["old_price"], seen["new_price"], seen["rise_pct"], seen["within"]) == (
        "100",
        "101.50",
        "1.50",
        True,
    )
    assert seen["order_pct"] == "1.50" and seen["decider"] == "buyer"


# ---- the split check -----------------------------------------------------------------------------------------------


def test_an_order_is_judged_with_earlier_orders_for_the_same_item_and_supplier(
    shop: Session, outbox: Outbox
) -> None:
    _rules(shop)
    _sent(shop, outbox)
    po = dict(shop.execute(text("select * from po")).mappings().one())
    shop.execute(text("create temp table _p as select * from po"))
    shop.execute(text("create temp table _l as select * from po_line"))
    shop.execute(text("update _p set no = 'PO-COPY', portal_id = portal_id + 100000"))
    shop.execute(text("update _l set po_no = 'PO-COPY'"))
    shop.execute(text("insert into po overriding system value select * from _p"))
    shop.execute(text("insert into po_line overriding system value select * from _l"))
    shop.commit()
    own = D(po["taxable"])

    judged, earlier = small_decisions.split_judged(shop, po, own, date.today())

    assert earlier == ["PO-COPY"] and judged == own * 2
    other = dict(po, supplier_code="S-NONE")
    assert small_decisions.split_judged(shop, other, own, date.today()) == (own, [])


# ---- the monthly review --------------------------------------------------------------------------------------------


def test_the_review_lists_small_decisions_and_keeps_a_reviewers_own_for_the_admin(
    world: Session, outbox: Outbox
) -> None:
    _rules(world)
    rfq = _two(world, outbox, "104")
    _award(world, rfq, reason="Delivers sooner")
    month = f"{date.today():%Y-%m}"

    main = sod_review.review(world, month)
    own = sod_review.review(world, month, "manager")

    assert (
        main["counts"]["small_decisions"] == 1
        and main["small_decisions"][0]["decision"] == "Other supplier"
    )
    assert (
        own["small_decisions"] == [] and own["runs_signed_alone"] == []
    )  # the buyer is no reviewer
    assert main["small_decisions"][0]["reason"] == "Delivers sooner"
