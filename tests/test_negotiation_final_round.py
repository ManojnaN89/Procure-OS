"""The walk-away as the most we will pay, round 2 asking for the target, and the outcome after the final round
(manager, 14 Dec). Copper wire, 200 kg: last paid 858.00, target 875.16, walk-away 900.90."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_negotiation_tab import NOW, _free_band, _request, _send, _world
from test_orders import TODAY, _headers, shop  # noqa: F401 - fixture
from test_sourcing import Outbox, _sender, db, outbox  # noqa: F401 - fixtures

from p2p.ai_steps import negotiation_message as words
from p2p.formulas import message_leaks as leaks
from p2p.formulas import negotiation as fig
from p2p.main import app
from p2p.platform import sod
from p2p.sourcing import negotiation_ask as ask
from p2p.sourcing import negotiation_map, negotiations

D = Decimal
client = TestClient(app)

# ---- the walk-away ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("paid", "target", "pct", "cap", "expected"),
    [
        ("858.00", "875.16", "5", None, "900.90"),  # last paid + 5%
        (None, "844.56", "5", None, "886.79"),  # nothing paid: the target + 5% (886.788)
        ("858.00", "875.16", "5", "890.00", "890.00"),  # never above the estimate
        ("858.00", "875.16", "5", "900.90", "900.90"),  # the estimate itself
        ("858.00", "875.16", "1", None, "875.16"),  # 866.58 is under the target: the target is the floor
        ("858.00", "875.16", "5", "800.00", "875.16"),  # an estimate under the target: the floor wins
        ("100.10", "100.00", "5", None, "105.11"),  # 105.105 rounds half up
        ("0.01", "0.01", "5", None, "0.01"),  # 0.0105 to the paisa
        ("858.00", "875.16", "0", None, "875.16"),  # a share of nothing is still never below the target
    ],
)
def test_the_default_walk_away_is_last_paid_plus_the_share_within_the_estimate_and_not_below_the_target(
    paid: str | None, target: str, pct: str, cap: str | None, expected: str
) -> None:
    got = fig.default_walk_away(D(paid) if paid else None, D(target), D(pct), D(cap) if cap else None)
    assert got == D(expected)


def test_with_neither_last_paid_nor_a_target_there_is_no_walk_away() -> None:
    assert fig.default_walk_away(None, None, D(5)) is None
    assert fig.default_walk_away(None, None, D(5), D("900")) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, "5"), ("", "5"), ("8", "8"), ("2.5", "2.5"), ("-1", "5"), ("101", "5"), ("abc", "5"), ("0", "0")],
)
def test_the_walk_away_percent_is_the_company_setting_and_a_bad_value_falls_back_to_five(
    raw: str | None, expected: str
) -> None:
    assert fig.walk_away_pct(raw) == D(expected)


def test_copper_has_a_walk_away_of_900_90_and_the_buyers_figure_replaces_it_within_bounds() -> None:
    paid = fig.Reference("last_paid", D("858.00"), None, "PO-1")
    got = fig.plan(D("927.00"), D(2), [paid], walk_pct=D(5))
    assert got is not None and (got.target, got.walk_away, got.best) == (D("875.16"), D("900.90"), D("927.00"))
    assert fig.saving_at_target(got, D(200)) == D("10368.00")  # (927.00 - 875.16) x 200
    got = fig.plan(D("927.00"), D(2), [paid], walk_pct=D(5), cap=D("920.00"), chosen=D("910.00"))
    assert got is not None and (got.walk_away, got.buyer_set) == (D("910.00"), True)


# ---- the outcome after the final round ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("price", "expected"),
    [
        ("870.00", "award"),
        ("875.16", "award"),  # at the target
        ("875.17", "can_award"),  # a paisa above it
        ("880.00", "can_award"),
        ("900.00", "can_award"),
        ("900.90", "can_award"),  # at the walk-away
        ("900.904", "can_award"),  # rounds to 900.90
        ("900.905", "drop"),  # rounds half up to 900.91
        ("900.91", "drop"),
        ("920.00", "drop"),
    ],
)
def test_a_price_is_award_at_or_below_the_target_can_award_to_the_walk_away_and_drop_above(
    price: str, expected: str
) -> None:
    assert fig.outcome(D(price), D("875.16"), D("900.90")) == expected


def test_the_outcome_words_and_the_next_supplier() -> None:
    assert fig.OUTCOMES == {"award": "Award", "can_award": "Can award", "drop": "Drop"}
    assert fig.next_supplier([("S3", D("941.50")), ("S2", D("927.00")), ("S4", D("927.00"))]) == ("S2", D("927.00"))
    assert fig.next_supplier([]) is None


# ---- what each round sends ---------------------------------------------------------------------------------------------


def _answer(
    shop: Session, rfq: str, supplier: str, price: str | None, action: str = "revise", at: datetime = NOW
) -> None:
    offer = [
        o for o in negotiations.history(shop, rfq, TODAY) if o["supplier"] == supplier and o["status"] == "pending"
    ][-1]
    contact = shop.execute(
        text("select id from supplier_contact where supplier_code = :s"), {"s": supplier}
    ).scalar_one()
    negotiations.respond(
        shop, rfq, supplier, offer["id"], negotiations.Answer(action=action, prices={1: D(price)} if price else {}),
        sod.Actor("service", "supplier-portal:1"), at, address=f"{supplier.lower()}@supplier.example", contact=contact,
    )  # fmt: skip
    shop.commit()


def _round_one(shop: Session, rfq: str) -> None:
    """S1 is asked in round 1 and revises to 170.00."""
    _send(shop, rfq, supplier="S1")
    _answer(shop, rfq, "S1", "170.00")


def test_round_one_asks_for_the_last_price_paid_and_says_so(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    panel = ask.panel(shop, rfq, ask.AskRequest(line=1, supplier="S1"), _sender(shop), TODAY)
    assert (panel["round"], panel["last_round"], panel["ask"]["price"], panel["ask"]["final"]) == (
        1,
        False,
        "150.00",
        False,
    )
    assert panel["ask"]["sends"] == "Round 1 asks for the last price paid, ₹150.00."
    assert (
        "₹150.00" in panel["message"] and "153.00" not in panel["message"] and "best and final" not in panel["message"]
    )


def test_the_final_round_asks_for_the_target_in_the_words_of_the_manager(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    _round_one(shop, rfq)

    panel = ask.panel(shop, rfq, ask.AskRequest(line=1, supplier="S2"), _sender(shop), TODAY)

    assert (panel["round"], panel["last_round"], panel["ask"]["price"], panel["ask"]["final"]) == (
        2,
        True,
        "153.00",
        False,  # the tick is the buyer's own mark; the last round asks for the target all the same
    )
    assert panel["ask"]["sends"] == "Round 2 asks for the target, ₹153.00."
    message = panel["message"]
    assert "We can close at ₹153.00 per piece" in message and "send your best and final offer by" in message
    assert "157.50" not in message and "150.00" not in message  # no walk-away, and the last price paid is not repeated
    assert words.problems(message, _facts_of(shop, rfq, panel)) == []


def _facts_of(shop: Session, rfq: str, panel: dict[str, Any]) -> words.Facts:
    item, lane = ask._find(shop, rfq, 1, panel["supplier"]["code"], TODAY)
    return ask._facts(shop, rfq, item, lane, ask.AskRequest(line=1, supplier=panel["supplier"]["code"]),
                      D(panel["ask"]["price"]), date.fromisoformat(panel["ask"]["reply_by"]), "",
                      panel["ask"]["final"] or panel["last_round"])  # fmt: skip


def test_the_final_round_is_sent_at_the_target_and_the_ask_cannot_go_above_it(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    _round_one(shop, rfq)
    panel = ask.panel(shop, rfq, ask.AskRequest(line=1, supplier="S2"), _sender(shop), TODAY)

    with pytest.raises(ask.AskError, match="153.00 or less"):
        ask.send(shop, shop.info["slug"], rfq,
                 _request(shop, rfq, supplier="S2", price="153.01", message=panel["message"].replace("153.00", "153.01"),
                          reply_by=panel["ask"]["reply_by"], final=True),
                 sod.user(_sender(shop)), NOW)  # fmt: skip
    shop.rollback()

    assert _send(shop, rfq, supplier="S2")["round"] == 2
    row = [o for o in negotiations.history(shop, rfq, TODAY) if o["supplier"] == "S2"][0]
    assert (
        row["targets"] == {"1": "153.00"} and row["final_round"] is False
    )  # the last round, not marked: others may join


def test_the_target_is_refused_in_round_one_and_the_walk_away_in_every_round(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)

    def refused(message: str, supplier: str, price: str) -> None:
        with pytest.raises(ask.AskError, match="cannot go"):
            ask.send(shop, shop.info["slug"], rfq,
                     _request(shop, rfq, supplier=supplier, price=price, message=message, final=price == "153.00"),
                     sod.user(_sender(shop)), NOW)  # fmt: skip
        shop.rollback()

    # round 1: the ask is 150.00, so the target 153.00 and the walk-away 157.50 are both secret
    for said in ("Could you do ₹153.00?", "We can go up to ₹157.50 a unit."):
        refused(f"Copper at ₹150.00 a unit before GST, please. {said} Reply by 14 Dec 2026.", "S1", "150.00")

    # the final round: the target is the ask, the walk-away is still secret
    _round_one(shop, rfq)
    panel = ask.panel(shop, rfq, ask.AskRequest(line=1, supplier="S2"), _sender(shop), TODAY)
    for said in ("We can go up to ₹157.50 a unit.", "Our walk away price is firm."):
        refused(f"{panel['message']}\n{said}", "S2", "153.00")
    assert not [o for o in negotiations.history(shop, rfq, TODAY) if o["supplier"] == "S2"]


def test_other_suppliers_prices_and_names_stay_secret_in_the_final_round_too(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    _round_one(shop, rfq)
    panel = ask.panel(shop, rfq, ask.AskRequest(line=1, supplier="S2"), _sender(shop), TODAY)
    other = shop.execute(text("select coalesce(trade_name, legal_name) from supplier where code = 'S3'")).scalar_one()
    for said in ("Another supplier quoted 195.", f"{other} is also quoting."):
        with pytest.raises(ask.AskError, match="cannot go"):
            ask.send(shop, shop.info["slug"], rfq,
                     _request(shop, rfq, supplier="S2", price="153.00", message=f"{panel['message']}\n{said}",
                              reply_by=panel["ask"]["reply_by"], final=True),
                     sod.user(_sender(shop)), NOW)  # fmt: skip
        shop.rollback()


def test_the_target_is_allowed_in_the_final_message_only_for_that_item() -> None:
    secrets = leaks.Secrets(amounts={D("900.90")}, allowed_amounts={D("875.16"), D("200")})  # the final round's secrets
    assert leaks.leaks("We can close at ₹875.16 per kg.", secrets) == []
    assert leaks.leaks("We can go to ₹900.90.", secrets)
    assert leaks.leaks(
        "We can close at ₹875.16 per kg.", leaks.Secrets(amounts={D("875.16")}, allowed_amounts={D("858.00")})
    )


# ---- after the final round --------------------------------------------------------------------------------------------


def _outcomes(data: dict[str, Any]) -> dict[str, Any]:
    (item,) = data["items"]
    return {lane["supplier"]: lane["outcome"] for lane in item["lanes"]}


def test_before_the_final_round_has_answered_no_lane_shows_an_outcome(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    assert set(_outcomes(negotiation_map.build(shop, rfq, TODAY, can_send=True)).values()) == {None}
    _round_one(shop, rfq)  # round 1 answered: still not the final round
    assert set(_outcomes(negotiation_map.build(shop, rfq, TODAY, can_send=True)).values()) == {None}
    _send(shop, rfq, supplier="S2")  # the final round is out, not answered
    assert set(_outcomes(negotiation_map.build(shop, rfq, TODAY, can_send=True)).values()) == {None}


def test_the_final_round_answered_gives_award_can_award_or_drop_with_the_next_supplier(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)  # S1 180, S2 190, S3 195; target 153.00, walk-away 157.50
    _round_one(shop, rfq)  # S1 comes down to 170.00
    _send(shop, rfq, supplier="S2")
    _answer(shop, rfq, "S2", "155.00")  # above the target, within the walk-away

    got = _outcomes(negotiation_map.build(shop, rfq, TODAY, can_send=True))

    assert got["S2"] == {"kind": "can_award", "label": "Can award", "next": None}
    # S1 and S3 were not asked in the final round, and nothing of it is waiting: their latest prices stand
    assert (got["S1"]["kind"], got["S1"]["label"]) == ("drop", "Drop")
    assert (got["S1"]["next"]["supplier"], got["S1"]["next"]["now"]) == ("S2", "155.00")
    assert (
        got["S3"]["kind"] == "drop" and got["S3"]["next"]["supplier"] == "S2" and got["S3"]["next"]["now"] == "155.00"
    )


def test_a_price_at_the_target_is_an_award_and_a_lane_answers_before_the_others(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    _round_one(shop, rfq)
    _send(shop, rfq, supplier="S2")
    _send(shop, rfq, supplier="S3")  # a second supplier in the open final round: still waiting for S3
    _answer(shop, rfq, "S2", "153.00")

    got = _outcomes(negotiation_map.build(shop, rfq, TODAY, can_send=True))

    assert got["S2"]["kind"] == "award"  # S2 answered the final round
    assert got["S1"] is None and got["S3"] is None  # the round is not settled: the others show nothing yet


def test_the_api_returns_the_outcome_and_the_price_a_round_sends(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    _round_one(shop, rfq)
    _send(shop, rfq, supplier="S2")
    _answer(shop, rfq, "S2", "180.00")  # above the walk-away 157.50
    slug = shop.info["slug"]
    buyer = _headers(slug, _sender(shop), "Buyer")

    data = client.get(f"/api/rfqs/{rfq}/negotiation", headers=buyer).json()

    lanes = {lane["supplier"]: lane for lane in data["items"][0]["lanes"]}
    assert lanes["S2"]["outcome"]["kind"] == "drop" and lanes["S2"]["outcome"]["label"] == "Drop"
    assert lanes["S2"]["outcome"]["next"] == {"supplier": "S1", "short": lanes["S1"]["short"], "now": "170.00"}
    assert data["items"][0]["plan"]["walk_away"] == "157.50"
