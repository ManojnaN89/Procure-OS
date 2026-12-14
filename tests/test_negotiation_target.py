"""The negotiation target from our own data (N-a, 14 Dec): the lowest of last paid + tolerance, the market index +
tolerance and the best other quote, with its basis; and the buyer lowering the walk-away (never above the best offer)."""

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_negotiation_tab import _free_band, _manager, _send, _world
from test_orders import PASSWORD, TODAY, _headers, _quote, _sent_rfq, shop  # noqa: F401 - fixture
from test_sourcing import Outbox, _sender, db, outbox  # noqa: F401 - fixtures

from p2p.formulas import negotiation as fig
from p2p.main import app
from p2p.platform import sod, users
from p2p.sourcing import benchmarks, negotiation_map
from p2p.sourcing import negotiation_ask as ask
from p2p.sourcing import negotiation_walk_away as walk

D = Decimal
client = TestClient(app)


def paid(price: str) -> fig.Reference:
    return fig.Reference("last_paid", D(price), date(2026, 11, 12), "PO-2627-00007")


def market(price: str) -> fig.Reference:
    return fig.Reference("market", D(price), date(2026, 11, 16), "Copper wire rate", 4)


def quote(price: str) -> fig.Reference:
    return fig.Reference("quote", D(price), None, "Pune Copper", code="S2")


# ---- the formula -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("candidates", "target", "basis"),
    [
        ([paid("858.00"), market("870.00"), quote("941.50")], "875.16", "last_paid"),  # 875.16 < 887.40 < 941.50
        ([paid("858.00"), market("828.00"), quote("941.50")], "844.56", "market"),  # 828 x 1.02
        ([paid("858.00"), market("870.00"), quote("860.00")], "860.00", "quote"),  # a quote takes no tolerance
    ],
)
def test_each_candidate_sets_the_target_when_it_is_the_lowest(
    candidates: list[fig.Reference], target: str, basis: str
) -> None:
    got = fig.plan(D("927.00"), D(2), candidates)
    assert got is not None and (got.target, got.basis.kind if got.basis else None) == (D(target), basis)
    assert (got.ask, got.walk_away, got.best) == (D("858.00"), D("927.00"), D("927.00"))


def test_a_tie_goes_to_the_last_price_paid_then_the_market() -> None:
    # 100 x 1.02 = 102.00 three ways
    got = fig.lowest([quote("102.00"), market("100"), paid("100")], D(2))
    assert got is not None and (got[0], got[1].kind) == (D("102.00"), "last_paid")
    got = fig.lowest([quote("102.00"), market("100")], D(2))
    assert got is not None and got[1].kind == "market"


def test_an_item_never_bought_here_takes_its_target_from_the_others_and_has_no_ask() -> None:
    got = fig.plan(D("927.00"), D(2), [market("828.00"), quote("941.50")])
    assert got is not None and (got.ask, got.target) == (None, D("844.56"))
    assert fig.saving_at_ask(got, D(200)) is None
    assert fig.saving_at_target(got, D(200)) == D("16488.00")  # (927.00 - 844.56) x 200


def test_no_candidate_at_all_gives_no_target() -> None:
    assert fig.plan(D("927.00"), D(2), []) is None
    assert fig.lowest([], D(2)) is None


def test_a_tolerance_of_zero_makes_the_target_the_reference_itself() -> None:
    got = fig.plan(D("927.00"), D(0), [paid("858.00"), market("860.00")])
    assert got is not None and (got.target, got.basis.kind if got.basis else None) == (D("858.00"), "last_paid")


@pytest.mark.parametrize(
    ("reference", "tolerance", "expected"),
    [
        ("94.05", "2", "95.93"),  # 95.931 rounds down
        ("0.25", "2", "0.26"),  # 0.255 rounds half up
        ("828.0000", "2", "844.56"),  # a four-place benchmark
        ("100.125", "0", "100.13"),
    ],
)
def test_targets_are_rounded_to_the_paisa_half_up(reference: str, tolerance: str, expected: str) -> None:
    assert fig.candidate_price(market(reference), D(tolerance)) == D(expected)
    assert fig.candidate_price(quote(reference), D(tolerance)) == D(reference).quantize(D("0.01"), "ROUND_HALF_UP")


def test_the_buyers_walk_away_stands_only_below_the_best_offer() -> None:
    got = fig.plan(D("927.00"), D(2), [paid("858.00")], lowered=D("900.00"))
    assert got is not None and (got.walk_away, got.best) == (D("900.00"), D("927.00"))
    assert fig.saving_at_target(got, D(200)) == D("4968.00")  # (900.00 - 875.16) x 200
    # a best offer that came down below the buyer's figure takes over
    got = fig.plan(D("890.00"), D(2), [paid("858.00")], lowered=D("900.00"))
    assert got is not None and got.walk_away == D("890.00")
    # a target that rose to or above the buyer's figure (a new tolerance, a newer order) sets it aside
    got = fig.plan(D("927.00"), D(5), [paid("858.00")], lowered=D("900.00"))  # target 900.90
    assert got is not None and (got.target, got.walk_away) == (D("900.90"), D("927.00"))


@pytest.mark.parametrize(
    ("price", "problem"),
    [
        ("927.00", None),  # the best offer itself
        ("875.17", None),  # a paisa above the target
        ("927.01", "above_best"),
        ("875.16", "not_above_target"),
        ("800.00", "not_above_target"),
        ("900.005", "paise"),
    ],
)
def test_a_lower_walk_away_stays_between_the_target_and_the_best_offer(price: str, problem: str | None) -> None:
    assert fig.lower_problem(D(price), D("875.16"), D("927.00")) == problem


# ---- the tab: the basis comes back -------------------------------------------------------------------------------------


def test_the_map_says_the_target_is_the_last_price_paid_with_its_order_and_day(shop: Session, outbox: Outbox) -> None:
    rfq = _world(shop, outbox)
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    plan = item["plan"]
    assert (plan["target"], plan["target_basis"]) == ("153.00", "last_paid")
    assert plan["basis_ref"] == {"price": "150.00", "on": "2026-10-01", "po_no": "OLD-1"}
    assert (plan["walk_away"], plan["best"], plan["walk_away_set"]) == ("180.00", "180.00", None)


def test_a_verified_market_index_below_the_last_price_paid_sets_the_target(shop: Session, outbox: Outbox) -> None:
    rfq = _world(shop, outbox)
    slug, sfx = shop.info["slug"], shop.info["sfx"]
    enter = users.create_user(slug, f"te{sfx}@x.example", PASSWORD, "Enterer", "Buyer")
    check = users.create_user(slug, f"tv{sfx}@x.example", PASSWORD, "Checker", "Approver")
    bid = benchmarks.add(shop, {"item_code": "B", "price": D("140"), "uom": "NOS", "effective_date": date(2026, 11, 1),
                                "region_code": None, "source_kind": "index", "source_name": "Seal index"},
                         enter, today=TODAY)  # fmt: skip
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    assert item["plan"]["target_basis"] == "last_paid"  # not verified yet: it does not count
    benchmarks.verify(shop, bid, check, "checked")
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    assert (item["plan"]["target"], item["plan"]["target_basis"]) == ("142.80", "market")
    assert item["plan"]["basis_ref"] == {"price": "140.00", "on": "2026-11-01", "source": "Seal index",
                                         "benchmark_id": bid}  # fmt: skip
    assert item["plan"]["ask"] == "150.00"  # the ask is still the last price paid


def test_a_cheaper_quote_for_part_of_the_quantity_sets_the_target_of_a_new_item(shop: Session, outbox: Outbox) -> None:
    # Given item B never bought here, S1 at 180 for the whole 2000 and S2 at 170 for 500 only
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "2000", None, "C1")])
    _quote(shop, rfq, "S1", "180")
    s2 = _quote(shop, rfq, "S2", "170")
    shop.execute(text("update quote_line set qty = 500 where quote_no = :q"), {"q": s2})
    shop.commit()

    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]

    # Then the best offer stays S1's (S2 cannot take it all), the target is S2's price, and nothing can be asked
    plan = item["plan"]
    assert (plan["walk_away"], plan["target"], plan["target_basis"], plan["ask"]) == ("180.00", "170.00", "quote", None)
    assert plan["basis_ref"]["supplier"] == "S2" and plan["saving_at_ask"] is None
    assert item["open"] and not item["can_draft"]


def test_an_item_with_one_quote_and_no_reference_has_no_target(shop: Session, outbox: Outbox) -> None:
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "2000", None, "C1")])
    _quote(shop, rfq, "S1", "180")
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    assert item["plan"] is None and not item["open"]


def test_the_api_returns_the_basis_of_the_target_and_whether_the_buyer_may_lower_the_walk_away(
    shop: Session, outbox: Outbox
) -> None:
    rfq = _world(shop, outbox)
    slug = shop.info["slug"]
    got = client.get(f"/api/rfqs/{rfq}/negotiation", headers=_headers(slug, _sender(shop), "Buyer")).json()
    assert got["items"][0]["plan"]["target_basis"] == "last_paid" and got["can_lower"] is True
    keeper = users.create_user(slug, f"tk{shop.info['sfx']}@x.example", PASSWORD, "Keeper", "Requester")
    got = client.get(f"/api/rfqs/{rfq}/negotiation", headers=_headers(slug, keeper, "Requester"))
    assert got.status_code == 403 or got.json()["can_lower"] is False


# ---- lowering the walk-away --------------------------------------------------------------------------------------------


def _lower(shop: Session, rfq: str, price: str, reason: str = "Budget for this order", who: int | None = None) -> None:
    walk.lower(shop, rfq, walk.LowerRequest(line=1, price=D(price), reason=reason), sod.user(who or _sender(shop)),
               TODAY)  # fmt: skip
    shop.commit()


def test_the_buyer_lowers_the_walk_away_with_a_reason_and_the_savings_follow(shop: Session, outbox: Outbox) -> None:
    rfq = _world(shop, outbox)

    _lower(shop, rfq, "170.00", "Budget holds 170 a unit")

    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    plan = item["plan"]
    assert (plan["walk_away"], plan["best"]) == ("170.00", "180.00")
    assert (
        plan["walk_away_set"]["reason"] == "Budget holds 170 a unit" and plan["walk_away_set"]["by"] == "Sending Buyer"
    )
    assert plan["saving_at_target"] == "34000.00"  # (170.00 - 153.00) x 2000
    row = shop.execute(
        text("select actor_id, reason, before, after from audit_event where action = 'rfq.negotiation.walk_away'")
    ).one()  # fmt: skip
    assert row.actor_id == str(_sender(shop)) and row.reason == "Budget holds 170 a unit"
    assert (row.before["walk_away"], row.after["walk_away"]) == ("180.00", "170.00")

    # a second change is a new row: the history keeps both
    _lower(shop, rfq, "165.00", "Second thoughts")
    assert shop.execute(text("select count(*) from rfq_walk_away where rfq_no = :n"), {"n": rfq}).scalar() == 2
    assert negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"][0]["plan"]["walk_away"] == "165.00"


@pytest.mark.parametrize(
    ("price", "reason", "words"),
    [
        ("180.01", "Too high", "above the best offer"),
        ("153.00", "At the target", "above the target"),
        ("170.00", "  ", "Say why"),
    ],
)
def test_a_walk_away_above_the_best_offer_at_the_target_or_without_a_reason_is_refused(
    shop: Session, outbox: Outbox, price: str, reason: str, words: str
) -> None:
    rfq = _world(shop, outbox)
    with pytest.raises(ask.AskError, match=words):
        _lower(shop, rfq, price, reason)
    shop.rollback()
    assert shop.execute(text("select count(*) from rfq_walk_away")).scalar() == 0
    assert (
        shop.execute(text("select count(*) from audit_event where action = 'rfq.negotiation.walk_away'")).scalar() == 0
    )


def test_only_the_buyer_or_a_person_who_prepares_rfqs_may_lower_the_walk_away(shop: Session, outbox: Outbox) -> None:
    rfq = _world(shop, outbox)
    slug, sfx = shop.info["slug"], shop.info["sfx"]
    keeper = users.create_user(slug, f"tw{sfx}@x.example", PASSWORD, "Keeper", "Requester")
    with pytest.raises(ask.AskError, match="Only this request's buyer") as refused:
        _lower(shop, rfq, "170.00", who=keeper)
    assert refused.value.status == 403
    shop.rollback()

    body = {"line": 1, "price": "170.00", "reason": "Budget"}
    url = f"/api/rfqs/{rfq}/negotiation/walk-away"
    assert client.post(url, json=body, headers=_headers(slug, keeper, "Requester")).status_code == 403
    done = client.post(url, json=body, headers=_headers(slug, _sender(shop), "Buyer"))
    assert (done.status_code, done.json()["walk_away"]) == (200, "170.00")
    assert (
        client.post(url, json={**body, "price": "190"}, headers=_headers(slug, _sender(shop), "Buyer")).status_code
        == 422
    )


def test_a_lowered_walk_away_closes_a_plan_waiting_for_the_manager_and_never_goes_in_a_message(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    rfq = _world(shop, outbox)
    state = ask.ask_approval(shop, shop.info["slug"], rfq, ask.AskRequest(line=1, supplier="S1"),
                             sod.user(_sender(shop)), TODAY)  # fmt: skip
    _manager(shop)

    _lower(shop, rfq, "171.50")

    assert shop.execute(text("select status from proposal where id = :i"), {"i": state["proposal_id"]}).scalar() != (
        "pending"
    )
    _free_band(monkeypatch)
    with pytest.raises(ask.AskError, match="cannot go"):
        _send(shop, rfq, message="We can go up to ₹171.50 a unit if you move.")
    shop.rollback()


def test_a_target_that_rises_past_the_lowered_walk_away_brings_back_the_best_offer(
    shop: Session, outbox: Outbox
) -> None:
    rfq = _world(shop, outbox)
    _lower(shop, rfq, "155.00")
    shop.execute(text("update org_setting set value = '5' where key = 'negotiation_tolerance_pct'"))
    shop.commit()
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    assert (item["plan"]["target"], item["plan"]["walk_away"], item["plan"]["walk_away_set"]) == (
        "157.50",
        "180.00",
        None,
    )
    assert item["open"]


def test_a_lowered_walk_away_does_not_bring_the_plan_inside_the_buyers_band(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    rfq = _world(shop, outbox)
    _lower(shop, rfq, "155.00")
    seen: list[Decimal] = []
    monkeypatch.setattr(ask, "needs_manager", lambda _db, value, _today: seen.append(value) or True)
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    ask.approval_state(shop, rfq, item, TODAY)
    assert seen == [D("360000.00")]  # the best offer, 180.00 x 2000, not 155.00 x 2000


def test_the_market_index_behind_a_target_never_goes_in_a_message(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    slug, sfx = shop.info["slug"], shop.info["sfx"]
    enter = users.create_user(slug, f"me{sfx}@x.example", PASSWORD, "Enterer", "Buyer")
    check = users.create_user(slug, f"mv{sfx}@x.example", PASSWORD, "Checker", "Approver")
    bid = benchmarks.add(shop, {"item_code": "B", "price": D("140"), "uom": "NOS", "effective_date": date(2026, 11, 1),
                                "region_code": None, "source_kind": "index", "source_name": "Seal index"},
                         enter, today=TODAY)  # fmt: skip
    benchmarks.verify(shop, bid, check, "checked")
    with pytest.raises(ask.AskError, match="cannot go"):
        _send(shop, rfq, message="The index is at ₹140.00 a unit, so please ask for less.")
    shop.rollback()
    assert _send(shop, rfq)["round"] == 1  # the drafted message passes its own check
