"""Small decisions below the Manager (owner, 12 Dec): the limits as versioned data, and who decides an award, a late
quote, a supplier's price rise, a budget top-up and an order that may be a split purchase. Every use needs a reason and
lands on the Manager's monthly review; a company with no rule keeps the old behaviour.

Given, when and then in each test. Boundary cases: a figure just at a limit is inside it, one paisa or one day over is not.
"""

# ruff: noqa: F811 - pytest injects the imported fixtures by name

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session
from supplier_answer_support import answer
from test_orders import shop  # noqa: F401 - fixtures
from test_prospects import _quote, _rfq, world  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, TODAY, Outbox, _headers, db, outbox  # noqa: F401 - fixtures
from test_supplier_confirmation import _price_rule, _sent

from p2p.formulas import small_decisions as sd
from p2p.formulas.calendar import business_today
from p2p.main import app
from p2p.orders import confirmation, quotes, small_decisions
from p2p.orders import workflow as po_workflow
from p2p.platform import audit, notifications, proposals, small_rules, sod_review, users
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
    at = sd.award_other(D("2500.00"), D("50000.00"), D("50000.00"), lim)  # 5% of 50,000 is 2,500: both at their limit
    assert (at.decider, at.within) == (sd.BUYER, True)
    over_pct = sd.award_other(D("500.01"), D("10000.00"), D("10500.01"), lim)  # a paisa over 5% (shown as 5.00%)
    assert over_pct.decider == sd.MANAGER and over_pct.pct == D("5.00")
    assert sd.award_other(D("500.00"), D("10000.00"), D("10500.00"), lim).decider == sd.BUYER  # exactly 5%
    assert sd.award_other(D("510.00"), D("10000.00"), D("10510.00"), lim).decider == sd.MANAGER  # 5.10%
    assert sd.award_other(D("2500.01"), D("100000.00"), D("50000.00"), lim).decider == sd.MANAGER  # a paisa over ₹2,500
    assert sd.award_other(D("100.00"), D("1000.00"), D("50000.01"), lim).decider == sd.MANAGER  # a paisa over the award


def test_a_late_quote_is_the_buyers_only_with_stock_cover_and_inside_seven_days_and_25000() -> None:
    lim = LIM["late_quote"]
    assert sd.late_quote(7, D("25000.00"), D("7"), lim).decider == sd.BUYER  # cover equal to the days late covers it
    assert sd.late_quote(8, D("25000.00"), D("12"), lim).decider == sd.OPERATIONS  # a day beyond seven
    assert sd.late_quote(7, D("25000.01"), D("12"), lim).decider == sd.OPERATIONS  # a paisa over the value
    assert (
        sd.late_quote(3, D("1000"), D("2.9"), lim).decider == sd.MANAGER
    )  # cover short of the delay: production waits
    assert sd.late_quote(3, D("1000"), None, lim).decider == sd.MANAGER  # no use measured: not known, so the Manager


def test_a_top_up_is_automatic_to_25000_finance_to_100000_and_the_manager_above_or_with_the_plant_at_90() -> None:
    lim = LIM["budget_topup"]
    assert sd.budget_topup(D("25000.00"), D("89.99"), lim).decider == sd.AUTO
    assert sd.budget_topup(D("25000.01"), D("10"), lim).decider == sd.FINANCE  # a paisa over the automatic limit
    assert sd.budget_topup(D("100000.00"), D("10"), lim).decider == sd.FINANCE  # Finance's cap, on it
    assert sd.budget_topup(D("100000.01"), D("10"), lim).decider == sd.MANAGER  # a paisa over Finance's cap
    assert sd.budget_topup(D("1000"), D("90.00"), lim).decider == sd.MANAGER  # the plant at 90% after it
    assert sd.budget_topup(D("1000"), D("89.999"), lim).decider == sd.AUTO  # just under, compared unrounded
    assert sd.budget_topup(D("50000"), D("90.01"), lim).decider == sd.MANAGER  # Finance's amount, the plant over
    assert sd.budget_topup(D("1000"), None, lim).decider == sd.MANAGER  # the plant's use is not known
    assert sd.budget_topup(D("1000"), D("0"), lim).decider == sd.AUTO  # a ₹1,000 top-up no longer reaches the Manager


def test_a_price_rise_is_the_buyers_to_2_percent_2000_a_line_and_5_percent_on_the_order() -> None:
    lim = LIM["price_rise"]

    def rise(unit: str, line: str, order: str, contract: bool = False) -> str:
        # a unit price of ₹100 and an order first worth ₹10,000
        return sd.price_rise(D(unit), D("100"), D(line), D(order), D("10000"), contract, lim).decider

    assert rise("2.00", "2000.00", "500.00") == sd.BUYER  # each at its limit
    assert rise("2.01", "100", "100") == sd.MANAGER  # 0.01% over on the line
    assert rise("2.004", "100", "100") == sd.MANAGER  # 2.004% is over 2%, though it shows as 2.00%
    assert rise("1", "2000.01", "100") == sd.MANAGER  # a paisa over ₹2,000 on the line
    assert rise("1", "100", "500.01") == sd.MANAGER  # the order a paisa over 5% in all
    assert rise("0.50", "10", "50", contract=True) == sd.MANAGER  # a contract item, any size


def test_a_split_purchase_is_added_up_for_the_tier() -> None:
    assert sd.split_value(D("60000.00"), [D("30000.00"), D("20000.00")]) == D("110000.00")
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
    assert rule is not None and rule.limits["max_pct"] == D("5") and rule.label == "SMALL-0 v1"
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
    return quotes.award(world, rfq, {1: "S2"}, user(world.info["buyer"]), as_of=TODAY, **kw)  # type: ignore[arg-type]


def _uses(world: Session) -> list[dict[str, object]]:
    world.rollback()
    return [
        dict(r)
        for r in world.execute(
            text("select entity_id, reason, rule_version, after from audit_event where action = 'small_decision.used'")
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
    assert use["entity_id"] == rfq and use["reason"] == "Delivers sooner" and use["rule_version"] == "SMALL-0 v1"
    assert use["after"]["decision"] == "other_supplier" and use["after"]["extra"] == "400.00"  # type: ignore[index]


def test_exactly_five_percent_is_inside_and_a_paisa_over_goes_to_the_manager(world: Session, outbox: Outbox) -> None:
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
    assert got.why.startswith("Waiting for the Manager: ") and "too few" not in got.why  # the real reason, in words
    row = world.execute(
        text("select required_permission, summary from proposal where id = :i"),
        {"i": got.proposal_id},
    ).one()
    assert row[0] == "sourcing.route_approve" and "the Manager to decide" in row[1].replace(
        "For the Manager", "the Manager to decide"
    )


def test_a_company_with_no_rule_keeps_the_old_way(world: Session, outbox: Outbox) -> None:
    rfq = _two(world, outbox, "150")  # 50% dearer, no rule: the buyer awards with a reason as before

    done = _award(world, rfq, reason="Only one with tooling")

    assert done.awarded == {1: "S2"} and _uses(world) == []


def test_the_preview_gives_the_panel_its_figures(world: Session, outbox: Outbox) -> None:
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


# ---- a supplier's price rise ---------------------------------------------------------------------------------------


def _ask(shop_: Session, outbox: Outbox, price: str) -> tuple[int, dict[str, int]]:
    _price_rule(shop_)
    _, logins, token = _sent(shop_, outbox)
    shop_.execute(text("update po_line set source = 'award'"))  # the demo order is on a contract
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
        confirmation.decide(shop, shop.info["slug"], change, logins["buyer"], accept=True)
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
    assert use["reason"] == "Supplier's new price list" and use["after"]["decision"] == "price_rise"  # type: ignore[index]


def test_two_percent_exactly_is_inside_and_a_paisa_over_waits_for_the_manager(shop: Session, outbox: Outbox) -> None:
    _rules(shop)
    change, logins = _ask(shop, outbox, "102.01")  # 2.01%

    got = confirmation.decide(shop, shop.info["slug"], change, logins["buyer"], accept=True, note="Cost rose")

    assert got["status"] == "waiting_approval" and _uses(shop) == []  # the Manager decides it; nothing is used
    (check,) = shop.execute(
        text("select rule_version, after from audit_event where action = 'small_decision.escalated'")
    ).all()
    assert check[0] == "SMALL-3 v1" and "2.01% (limit 2%)" in check[1]["why"]


def test_a_contract_item_is_the_managers_whatever_the_size(shop: Session, outbox: Outbox) -> None:
    _rules(shop)
    change, logins = _ask(shop, outbox, "100.10")
    shop.execute(text("update po_line set source = 'contract'"))
    shop.commit()

    got = confirmation.decide(shop, shop.info["slug"], change, logins["buyer"], accept=True, note="Cost rose")

    assert got["status"] == "waiting_approval"


def test_the_change_list_carries_the_panels_figures(shop: Session, outbox: Outbox) -> None:
    _rules(shop)
    change, logins = _ask(shop, outbox, "101.50")
    po_no = shop.execute(text("select po_no from po_change where id = :i"), {"i": change}).scalar_one()

    rows = confirmation.list_changes(shop, str(po_no), logins["buyer"])

    seen = rows[0]["assessment"]
    assert (seen["old_price"], seen["new_price"], seen["rise_pct"], seen["within"]) == (
        "100",
        "101.50",
        "1.50",
        True,
    )
    assert seen["order_pct"] == "1.50" and seen["decider"] == "buyer"


def test_the_change_list_has_one_answer_on_whether_a_rise_is_within_the_limit(shop: Session, outbox: Outbox) -> None:
    # given a 1.5% rise (inside the percent limits) whose rupees on the line are over the order's amount limit
    _rules(shop, price_rise={"max_line": D("1")})
    over, logins = _ask(shop, outbox, "101.50")
    po_no = shop.execute(text("select po_no from po_change where id = :i"), {"i": over}).scalar_one()

    # when the change list is read
    (row,) = confirmation.list_changes(shop, str(po_no), logins["buyer"])

    # then the flag and the assessment agree: both say it is not within the limit, not one yes and one no
    assert row["assessment"]["within"] is False and row["within_tolerance"] is False


# ---- the split check -----------------------------------------------------------------------------------------------


def test_an_order_is_judged_with_earlier_orders_for_the_same_item_and_supplier(shop: Session, outbox: Outbox) -> None:
    _rules(shop)
    _sent(shop, outbox)
    po = dict(shop.execute(text("select * from po")).mappings().one())
    for table, key in (("po", "no"), ("po_line", "po_no")):
        cols = ", ".join(
            f'"{c}"'
            for (c,) in shop.execute(
                text(
                    "select column_name from information_schema.columns where table_name = :t "
                    "and is_generated = 'NEVER' order by ordinal_position"
                ),
                {"t": table},
            )
        )
        shop.execute(text(f"create temp table _{table} as select {cols} from {table}"))  # noqa: S608
        shop.execute(text(f"update _{table} set {key} = 'PO-COPY'"))  # noqa: S608
        if table == "po":
            shop.execute(text("update _po set portal_id = portal_id + 100000"))
        shop.execute(text(f"insert into {table} ({cols}) overriding system value select {cols} from _{table}"))  # noqa: S608
    shop.execute(text("update po set created_at = cast(:d as timestamptz)"), {"d": f"{business_today()} 10:00+05:30"})
    shop.commit()
    own = D(po["taxable"])

    judged, earlier, rule = small_decisions.split_judged(shop, po, own, business_today())

    assert earlier == ["PO-COPY"] and judged == own * 2 and rule == "SMALL-4 v1"
    other = dict(po, supplier_code="S-NONE")
    assert small_decisions.split_judged(shop, other, own, business_today())[:2] == (own, [])


# ---- the monthly review --------------------------------------------------------------------------------------------


def test_the_review_lists_small_decisions_and_keeps_a_reviewers_own_for_the_admin(
    world: Session, outbox: Outbox
) -> None:
    _rules(world)
    rfq = _two(world, outbox, "104")
    _award(world, rfq, reason="Delivers sooner")
    month = f"{datetime.now(UTC):%Y-%m}"  # the audit row carries the real clock

    main = sod_review.review(world, month)
    own = sod_review.review(world, month, "manager")

    assert main["counts"]["small_decisions"] == 1 and main["small_decisions"][0]["decision"] == "Other supplier"
    assert own["small_decisions"] == [] and own["runs_signed_alone"] == []  # the buyer is no reviewer
    assert main["small_decisions"][0]["reason"] == "Delivers sooner"


# ---- review fixes (w4-small review, 12 Dec) ------------------------------------------------------------------------


def _late_two(world: Session, outbox: Outbox, late_days: int) -> str:
    """S1 on time at ₹100 and S2 at ₹99 that delivers `late_days` after the need-by (the line needs it in ten days)."""
    rfq = _two(world, outbox, "99")
    world.execute(text("update rfq_line set need_by = :d where rfq_no = :n"), {"d": date(2026, 11, 16), "n": rfq})
    world.execute(text("update quote set received_on = :d where rfq_no = :n"), {"d": TODAY, "n": rfq})
    world.execute(
        text(
            "update quote_line set delivery_days = :days where quote_no in "
            "(select no from quote where rfq_no = :n and supplier_code = 'S2')"
        ),
        {"days": 10 + late_days, "n": rfq},
    )
    world.commit()
    return rfq


def _person(db_: Session, code: str, user_id: int) -> str:
    """The organisation's person behind a login (found by email)."""
    db_.execute(
        text("insert into org_user (code, name, email, active) values (:c, :c, :e, true)"),
        {"c": code, "e": notifications.email_of(user_id)},
    )
    db_.commit()
    return code


def _manager(db_: Session) -> int:
    """A Manager login who decides awards (the company gives the role that permission)."""
    db_.execute(text("insert into role_permission (role, action) values ('Manager', 'sourcing.route_approve') "
                     "on conflict do nothing"))  # fmt: skip
    db_.commit()
    return users.create_user(db_.info["slug"], f"m{db_.info['sfx']}@x.example", PASSWORD, "M", "Manager")


def _payload(db_: Session, pid: int | None) -> dict:  # type: ignore[type-arg]
    assert pid is not None
    db_.rollback()
    return dict(db_.execute(text("select payload from proposal where id = :i"), {"i": pid}).scalar_one())


def test_a_late_quote_with_no_stock_cover_is_the_managers_and_his_sign_off_is_on_the_admins_list(
    world: Session, outbox: Outbox
) -> None:
    # Given a quote 3 days late on an item with no stock measured (its cover is not known)
    _rules(world)
    rfq = _late_two(world, outbox, 3)
    manager = _manager(world)

    # When the buyer selects it with a reason, and the Manager agrees with a note
    got = _award(world, rfq, reason="Only supplier with the grade")
    small = _payload(world, got.proposal_id)["small"]
    proposals.approve(world, int(got.proposal_id or 0), manager, note="Production can wait")

    # Then it went to the Manager for the stoppage risk, and his sign-off is on the Admin's list, not on his own
    assert got.awarded == {}
    assert small["decider"] == "manager" and "production waits" in " ".join(small["always"])
    month = f"{datetime.now(UTC):%Y-%m}"
    own = sod_review.review(world, month, "manager")["small_decisions"]
    assert [r["kind"] for r in own] == ["manager_decision"] and own[0]["reason"] == "Production can wait"
    assert sod_review.review(world, month)["small_decisions"] == []


def test_a_late_quote_beyond_seven_days_with_cover_is_operations_in_their_inbox_and_on_the_review(
    world: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a quote 8 days late (a day beyond the buyer's seven) and stock that lasts 30 days
    _rules(world)
    rfq = _late_two(world, outbox, 8)
    monkeypatch.setattr(small_decisions, "stock_cover", lambda *_a, **_k: D("30"))
    slug = world.info["slug"]
    ops = users.create_user(slug, f"o{world.info['sfx']}@x.example", PASSWORD, "Ops", "Operations")
    manager = _manager(world)
    world.execute(text("insert into role_permission (role, action) values ('Operations', 'award.decide_late')"))
    world.commit()

    # When the buyer selects it with a reason
    got = _award(world, rfq, reason="Stock covers the wait")

    # Then Operations decides it: it is in Operations' inbox and not the Manager's, and the Manager may not decide it
    row = world.execute(text("select required_permission from proposal where id = :i"), {"i": got.proposal_id}).one()
    assert row[0] == "award.decide_late" and _payload(world, got.proposal_id)["small"]["decider"] == "operations"
    seen = client.get("/api/approvals", headers=_headers(slug, ops, "Operations")).json()
    assert any(r.get("proposal_id") == got.proposal_id for r in seen["rows"]), seen
    theirs = client.get("/api/approvals", headers=_headers(slug, manager, "Manager")).json()
    assert not any(r.get("proposal_id") == got.proposal_id for r in theirs["rows"])
    refused = client.post(f"/api/admin/proposals/{got.proposal_id}/approve", json={"note": "x"},
                          headers=_headers(slug, manager, "Manager"))  # fmt: skip
    assert refused.status_code == 403

    page = client.get(f"/api/approvals/decision/award/{rfq}", headers=_headers(slug, ops, "Operations"))
    assert page.status_code == 200, page.text
    assert page.json()["can"]["approve"] is True and "Above the Buyer's limit" in page.json()["why"]
    assert client.get(f"/api/rfqs/{rfq}", headers=_headers(slug, ops, "Operations")).status_code == 200  # its details

    # And when Operations agrees, the award is made and the use is on the Manager's monthly review
    done = client.post(f"/api/admin/proposals/{got.proposal_id}/approve", json={"note": "We hold 30 days"},
                       headers=_headers(slug, ops, "Operations"))  # fmt: skip
    assert done.status_code == 200, done.text
    (use,) = _uses(world)
    assert use["reason"] == "We hold 30 days" and use["rule_version"] == "SMALL-1 v1"
    assert use["after"]["kind"] == "late_quote"  # type: ignore[index]


def test_a_late_quote_inside_seven_days_with_cover_is_the_buyers(
    world: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _rules(world)
    rfq = _late_two(world, outbox, 7)  # seven days late: on the limit
    monkeypatch.setattr(small_decisions, "stock_cover", lambda *_a, **_k: D("7"))  # cover equal to the delay

    done = _award(world, rfq, reason="Stock covers the wait")

    assert done.awarded == {1: "S2"} and done.proposal_id is None
    (use,) = _uses(world)
    assert use["after"]["decision"] == "late_quote" and use["after"]["days_late"] == 7  # type: ignore[index]


def test_a_related_supplier_or_the_buyers_own_request_goes_to_the_manager_inside_the_limit(
    world: Session, outbox: Outbox
) -> None:
    _rules(world)
    rfq = _two(world, outbox, "101")  # 1% dearer: inside the buyer's limit
    world.execute(
        text("insert into supplier_flag (supplier_code, kind, detail) values ('S2', 'staff_contact', 'a cousin')")
    )
    world.commit()

    related = _award(world, rfq, reason="Delivers sooner")

    assert related.proposal_id is not None
    assert _payload(world, related.proposal_id)["small"]["always"] == ["a related supplier"]

    other = _rfq(world, outbox, "B")
    _quote(world, other, "S1", "100")
    _quote(world, other, "S3", "101")
    me = _person(world, "UB1", world.info["buyer"])
    world.execute(text("update request set requester = :p where no = (select request_no from rfq where no = :n)"),
                  {"p": me, "n": other})  # fmt: skip
    world.commit()
    own = quotes.award(world, other, {1: "S3"}, user(world.info["buyer"]), as_of=TODAY, reason="Delivers sooner")
    assert own.proposal_id is not None
    assert _payload(world, own.proposal_id)["small"]["always"] == ["the buyer's own request"]


def test_a_waived_must_have_is_the_managers_and_his_sign_off_is_on_the_admins_list(
    world: Session, outbox: Outbox
) -> None:
    _rules(world)
    rfq = _rfq(world, outbox)
    _quote(world, rfq, "S1", "100")
    world.execute(text("update rfq_supplier set responded_at = now() where rfq_no = :r and supplier_code = 'S2'"),
                  {"r": rfq})  # fmt: skip
    line = quotes.QuoteLineInput(1, D("99"), D("18"), delivery_days=1, moq=D("1000"))  # 1,000 at least; 100 asked
    quotes.enter_quote(world, rfq, quotes.QuoteInput("S2", [line]), user(1))  # a must-have other than lateness fails
    manager = _manager(world)

    got = _award(world, rfq, reason="Supplier will reissue the quote")
    assert got.proposal_id is not None and _uses(world) == []
    assert "must-have waived" in _payload(world, got.proposal_id)["manager_always"][0]
    proposals.approve(world, int(got.proposal_id), manager, note="Reissued quote seen")

    own = sod_review.review(world, f"{datetime.now(UTC):%Y-%m}", "manager")["small_decisions"]
    assert len(own) == 1 and "must-have waived" in own[0]["decision"] and own[0]["reason"] == "Reissued quote seen"


# ---- the price rise on the buyer's own order (decision C1 changed for the limit) ----------------------------------


def _own_order(shop_: Session, outbox: Outbox, price: str) -> tuple[int, dict[str, int]]:
    """The buyer made the order (its buyer is the buyer's person) and the supplier asks for `price` instead of ₹100."""
    _price_rule(shop_)
    _, logins, token = _sent(shop_, outbox)
    _person(shop_, "U9", logins["buyer"])
    shop_.execute(text("update po set buyer = 'U9'"))
    shop_.execute(text("update po_line set source = 'award'"))
    shop_.commit()
    answer(client, outbox.sent, token, {"action": "change", "price_1": price})
    shop_.rollback()
    po = dict(shop_.execute(text("select * from po")).mappings().one())
    assert "U9" in po_workflow.makers(shop_, po)  # the buyer is one who made the order
    return int(shop_.execute(text("select id from po_change")).scalar_one()), logins


def test_a_rise_inside_the_limit_on_the_buyers_own_order_is_the_buyers_with_a_reason(
    shop: Session, outbox: Outbox
) -> None:
    _rules(shop)
    change, logins = _own_order(shop, outbox, "102.00")  # 2%: on the limit

    done = confirmation.decide(shop, shop.info["slug"], change, logins["buyer"], accept=True, note="Price list")

    assert done["status"] == "accepted"
    (use,) = _uses(shop)
    assert use["rule_version"] == "SMALL-3 v1" and use["reason"] == "Price list"


def test_a_rise_above_the_limit_on_the_buyers_own_order_waits_for_another_person(shop: Session, outbox: Outbox) -> None:
    _rules(shop)
    change, logins = _own_order(shop, outbox, "102.01")  # a paisa over 2% on ₹100

    got = confirmation.decide(shop, shop.info["slug"], change, logins["buyer"], accept=True, note="Price list")

    assert got["status"] == "waiting_approval" and _uses(shop) == []


def test_a_rise_inside_the_limit_from_a_related_supplier_or_on_the_buyers_own_request_waits(
    shop: Session, outbox: Outbox
) -> None:
    _rules(shop)
    change, logins = _ask(shop, outbox, "101.00")
    supplier = shop.execute(text("select supplier_code from po")).scalar_one()
    shop.execute(text("insert into supplier_flag (supplier_code, kind) values (:s, 'staff_contact')"), {"s": supplier})
    shop.commit()

    got = confirmation.decide(shop, shop.info["slug"], change, logins["buyer"], accept=True, note="Price list")

    assert got["status"] == "waiting_approval" and _uses(shop) == []
    shop.rollback()
    shop.execute(text("update supplier_flag set cleared_at = now()"))
    shop.execute(text("update po_change set status = 'proposed', proposal_id = null"))
    shop.execute(text("update proposal set status = 'rejected' where status = 'pending'"))
    buyer = _person(shop, "UB2", logins["buyer"])
    shop.execute(text("update request set requester = :p"), {"p": buyer})
    shop.commit()
    call = small_decisions.judge_price(shop, dict(shop.execute(text("select * from po_change")).mappings().one()),
                                       business_today(), logins["buyer"])  # fmt: skip
    assert call is not None and call.decider == sd.MANAGER and call.always == ["an order for the decider's own request"]


# ---- the split check: the window, the line order, the category -----------------------------------------------------


def _copy_order(shop_: Session, source: str, no: str, days_ago: int) -> None:
    """A copy of order `source` under another number, made `days_ago` days before today, its lines numbered apart and
    described otherwise (the check goes by item code, whatever the category or the line order)."""
    temp = f"_{no.replace('-', '_').lower()}"
    for table, key in (("po", "no"), ("po_line", "po_no")):
        cols = ", ".join(
            f'"{c}"'
            for (c,) in shop_.execute(
                text(
                    "select column_name from information_schema.columns where table_name = :t "
                    "and is_generated = 'NEVER' order by ordinal_position"
                ),
                {"t": table},
            )
        )
        copy = f"{temp}_{table}"
        shop_.execute(text(f"create temp table {copy} as select {cols} from {table} where {key} = :s"), {"s": source})  # noqa: S608
        shop_.execute(text(f"update {copy} set {key} = :n"), {"n": no})  # noqa: S608
        if table == "po":
            shop_.execute(text(f"update {copy} set portal_id = portal_id + :k"), {"k": 100000 + days_ago})  # noqa: S608
        else:
            shop_.execute(text(f"update {copy} set line_no = line_no + 50, description = 'Another name'"))  # noqa: S608
        shop_.execute(text(f"insert into {table} ({cols}) overriding system value select {cols} from {copy}"))  # noqa: S608
    shop_.execute(
        text("update po set created_at = cast(:d as timestamptz) where no = :n"),
        {"d": f"{business_today() - timedelta(days=days_ago)} 10:00+05:30", "n": no},
    )
    shop_.commit()


def test_the_split_window_counts_seven_days_back_not_eight_whatever_the_line_numbers(
    shop: Session, outbox: Outbox
) -> None:
    _rules(shop)
    _sent(shop, outbox)
    po = dict(shop.execute(text("select * from po")).mappings().one())
    own = D(po["taxable"])
    _copy_order(shop, po["no"], "PO-D7", 7)
    _copy_order(shop, po["no"], "PO-D8", 8)

    judged, earlier, _ = small_decisions.split_judged(shop, po, own, business_today())

    assert earlier == ["PO-D7"] and judged == own * 2


# ---- who may approve without a person, and the top-up tiers --------------------------------------------------------


def test_only_a_top_up_the_rule_found_automatic_is_approved_by_the_rule(world: Session) -> None:
    def made(action: str, decider: str) -> int:
        return proposals.propose(
            world, user(world.info["buyer"]), action=action, summary="x", required_permission="budget.manage",
            payload={"kind": "supplement", "small": {"decider": decider}},
        )  # fmt: skip

    for action, decider in (("budget.adjust", "finance"), ("budget.adjust", "manager"), ("supplier.activate", "auto")):
        pid = made(action, decider)
        with pytest.raises(proposals.ProposalError, match="needs a person"):
            proposals.approve_by_rule(world, pid, "SMALL-2 v1")
        world.rollback()
        assert world.execute(text("select status from proposal where id = :i"), {"i": pid}).scalar_one() == "pending"


def _budget_world(db_: Session, plant_budget: str, used: str = "0") -> None:
    """A plant WH-BLR with a cost centre and its budget this month; `used` is already on order there."""
    x = db_.execute
    period = business_today().strftime("%Y-%m")
    x(text("insert into gl_account (code, name) values ('5240', 'Repairs') on conflict do nothing"))
    x(text("insert into cost_centre (code, name, location_code, active) values ('CC-T', 'Tools', 'WH-BLR', true)"))
    x(text("insert into budget (location_code, gl_code, period, amount, version, kind) "
           "values ('WH-BLR', '5240', :p, :a, 1, 'plan')"), {"p": period, "a": plant_budget})  # fmt: skip
    db_.commit()


def _top_up(db_: Session, who: int, amount: str) -> dict:  # type: ignore[type-arg]
    from p2p.approvals import budget_periods  # noqa: PLC0415

    pid = budget_periods.propose_adjustment(db_, who, {
        "kind": "supplement", "cost_centre_code": "CC-T", "gl_code": "5240", "amount": amount,
        "period": business_today().strftime("%Y-%m"), "reason": "More tooling",
    })  # fmt: skip
    db_.rollback()
    row = db_.execute(text("select status, required_permission, payload from proposal where id = :i"), {"i": pid}).one()
    return {"id": pid, "status": row[0], "permission": row[1], "small": row[2].get("small")}


def test_a_top_up_is_made_by_itself_to_25000_then_finance_then_the_manager(world: Session) -> None:
    _rules(world)
    _budget_world(world, "1000000")  # ₹10 L for the plant, nothing used
    slug, sfx = world.info["slug"], world.info["sfx"]
    finance = users.create_user(slug, f"f{sfx}@x.example", PASSWORD, "F", "Finance")
    finance2 = users.create_user(slug, f"f2{sfx}@x.example", PASSWORD, "F2", "Finance")

    auto = _top_up(world, finance, "25000.00")
    to_finance = _top_up(world, finance, "25000.01")
    cap = _top_up(world, finance, "100000.00")
    over = _top_up(world, finance, "100000.01")

    assert auto["status"] == "approved" and auto["small"]["decider"] == "auto"
    assert (to_finance["status"], to_finance["permission"]) == ("pending", "budget.approve_small")
    assert cap["permission"] == "budget.approve_small" and over["permission"] == "budget.approve_large"
    (use,) = _uses(world)  # the automatic one is on the review, by Autopilot
    assert use["after"]["automatic"] is True and use["rule_version"] == "SMALL-2 v1"  # type: ignore[index]

    proposals.approve(world, to_finance["id"], finance2, note="Within the quarter")
    assert [u["after"]["kind"] for u in _uses(world)] == ["budget_topup", "budget_topup"]  # type: ignore[index]


def test_a_top_up_that_takes_the_plant_to_90_percent_is_the_managers(world: Session) -> None:
    _rules(world)
    _budget_world(world, "100000")  # ₹1 L for the plant
    finance = users.create_user(world.info["slug"], f"f{world.info['sfx']}@x.example", PASSWORD, "F", "Finance")

    under = _top_up(world, finance, "89999.99")  # 89.99999%
    at = _top_up(world, finance, "90000.00")  # 90% after it

    assert under["small"]["decider"] == "manager"  # Finance's amount, but Finance alone asked: nobody else in Finance
    assert "nobody else in Finance" in under["small"]["why"]
    assert at["small"]["decider"] == "manager" and "90.00% used" in at["small"]["why"]


# ---- the monthly review's scopes -----------------------------------------------------------------------------------


def test_the_manager_cannot_read_the_admins_list_nor_the_admin_the_managers(world: Session) -> None:
    slug, sfx = world.info["slug"], world.info["sfx"]
    manager = users.create_user(slug, f"m{sfx}@x.example", PASSWORD, "M", "Manager")
    admin = users.create_user(slug, f"a{sfx}@x.example", PASSWORD, "A", "Admin")
    month = f"{datetime.now(UTC):%Y-%m}"
    h_m, h_a = _headers(slug, manager, "Manager"), _headers(slug, admin, "Admin")

    assert client.get(f"/api/sod-review?month={month}", headers=h_m).status_code == 200
    assert client.get(f"/api/sod-review?month={month}&scope=manager", headers=h_m).status_code == 403
    assert client.get(f"/api/sod-review?month={month}&scope=manager", headers=h_a).status_code == 200
    assert client.get(f"/api/sod-review?month={month}", headers=h_a).status_code == 403
    marked = client.post(f"/api/sod-review/{month}/reviewed", json={"scope": "manager"}, headers=h_m)
    assert marked.status_code == 403
