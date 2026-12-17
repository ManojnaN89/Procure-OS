"""The Negotiation tab of an RFQ: the figures (checked against the owner's mock), what a message may not hold, the round a
send takes, the Manager's approval of the plan, and the API."""

from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_negotiation_brief import _history
from test_orders import PASSWORD, TODAY, _headers, _quote, _sent_rfq, shop  # noqa: F401 - fixture
from test_sourcing import Outbox, _sender, db, outbox  # noqa: F401 - fixtures

from p2p.ai_steps import negotiation_message as words
from p2p.formulas import message_leaks as leaks
from p2p.formulas import negotiation as fig
from p2p.formulas.calendar import IST
from p2p.main import app
from p2p.platform import emails, proposals, sod, users
from p2p.sourcing import negotiation_ask as ask
from p2p.sourcing import negotiation_map, negotiations
from p2p.sourcing import negotiation_walk_away as walk

D = Decimal
NOW = datetime.combine(TODAY, time(10), IST)
client = TestClient(app)


# ---- the figures, against the mock (comparison-v3/negotiation.html) ------------------------------------------------


@pytest.mark.parametrize(
    ("last", "target"),
    [
        ("858.00", "875.16"),
        ("905.91", "924.03"),
        ("94.05", "95.93"),
        ("650.00", "663.00"),
        ("0.01", "0.01"),
    ],
)
def test_the_target_is_the_last_price_paid_plus_two_percent_to_the_paisa_half_up(last: str, target: str) -> None:
    got = fig.plan(D("1000"), D(2), [fig.Reference("last_paid", D(last), None, "PO-1")])
    assert got is not None and (got.ask, got.target) == (D(last), D(target))


@pytest.mark.parametrize(
    ("best", "target", "last", "qty", "at_target", "at_ask"),
    [
        ("927.00", "875.16", "858.00", "200", "10368.00", "13800.00"),
        ("945.00", "924.03", "905.91", "500", "10485.00", "19545.00"),
        ("97.92", "95.93", "94.05", "600", "1194.00", "2322.00"),
        (
            "651.74",
            "663.00",
            "650.00",
            "600",
            "0.00",
            "1044.00",
        ),  # inside the target: nothing to save at target
    ],
)
def test_the_savings_are_against_the_best_offer_on_the_quantity(
    best: str, target: str, last: str, qty: str, at_target: str, at_ask: str
) -> None:
    # (best offer - target) x quantity: the walk-away, the most we will pay, does not enter
    plan = fig.Plan(D(last), D(target), D("1000.00"), D(best))
    assert fig.saving_at_target(plan, D(qty)) == D(at_target)
    assert fig.saving_at_ask(plan, D(qty)) == D(at_ask)


def test_the_boxes_count_only_the_items_still_above_their_target() -> None:
    items = [
        fig.ItemFigures(D(500), fig.Plan(D("905.91"), D("924.03"), D("951.21"), D("945.00"))),
        fig.ItemFigures(D(600), fig.Plan(D("94.05"), D("95.93"), D("98.75"), D("97.92"))),
        fig.ItemFigures(D(600), fig.Plan(D("650.00"), D("663.00"), D("682.50"), D("651.74"))),  # inside: adds nothing
    ]
    got = fig.tiles(items)
    assert (got.best_offers, got.at_target, got.saving_at_target) == (
        D("531252.00"),
        D("519573.00"),
        D("11679.00"),
    )
    assert got.above_target_pct == D("2.2")


def test_a_target_is_met_when_the_best_offer_equals_it_and_not_before() -> None:
    assert not fig.above_target(fig.Plan(D("100"), D("102.00"), D("105.00"), D("102.00")))
    assert fig.above_target(fig.Plan(D("100"), D("102.00"), D("105.00"), D("102.01")))


def test_a_quote_that_moved_shows_its_change_on_its_first_price() -> None:
    got = fig.move(D("966.96"), D("948.60"), D(500))
    assert (got.delta, got.pct, got.value) == (D("-18.36"), D("-1.9"), D("-9180.00"))
    gap = fig.standing(D("927.00"), D("875.16"), D(200))
    assert (gap.gap, gap.gap_pct, gap.gap_value) == (
        D("51.84"),
        D("5.9"),
        D("10368.00"),
    )


def test_the_landed_price_a_unit_adds_the_charges_before_gst_and_rounds_half_up() -> None:
    assert fig.landed_unit(D("185400.00"), D("0"), D(200)) == D("927.00")
    assert fig.landed_unit(D("1000.00"), D("3.00"), D(3)) == D("334.33")
    assert fig.landed_unit(D("1000.00"), D("1.50"), D(3)) == D("333.83")  # 333.8333
    with pytest.raises(ValueError, match="quantity"):
        fig.landed_unit(D(1), D(0), D(0))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, "2"),
        ("", "2"),
        ("3.5", "3.5"),
        ("-1", "2"),
        ("abc", "2"),
        ("101", "2"),
        ("0", "0"),
    ],
)
def test_the_tolerance_is_the_company_setting_and_a_bad_value_falls_back_to_two_percent(
    raw: str | None, expected: str
) -> None:
    assert fig.tolerance(raw) == D(expected)


@pytest.mark.parametrize(
    ("rfq_value", "line_value", "abc", "expected"),
    [
        ("499999.99", "49999.99", "B", False),
        ("499999.99", "50000.00", "B", True),  # a line of Rs 50,000 is suggested
        ("500000.00", "100.00", "C", True),  # an RFQ of Rs 5 lakh suggests every line
        ("1000.00", "100.00", "A", True),  # an A item always
    ],
)
def test_a_negotiation_is_suggested_by_class_line_value_or_rfq_value(
    rfq_value: str, line_value: str, abc: str, expected: bool
) -> None:
    got = fig.suggested(
        rfq_value=D(rfq_value),
        line_value=D(line_value),
        abc_class=abc,
        rfq_min=D(500000),
        line_min=D(50000),
    )
    assert got is expected


def test_days_left_counts_the_last_valid_day_as_zero() -> None:
    assert fig.days_left(date(2026, 12, 11), date(2026, 12, 11)) == 0
    assert fig.days_left(date(2026, 12, 10), date(2026, 12, 11)) == -1
    assert fig.days_left(None, date(2026, 12, 11)) is None


# ---- what a message may not hold -----------------------------------------------------------------------------------


def test_amounts_are_read_through_commas_the_rupee_sign_and_document_numbers() -> None:
    found = leaks.amounts_in("RFQ-2627-00067: from ₹1,75,032.00, Rs. 875.16 or INR 927 for 200 kg")
    assert found == {D("175032.00"), D("875.16"), D("927"), D("200")}


def _secrets(**changes: Any) -> leaks.Secrets:
    return leaks.Secrets(
        **{"amounts": {D("875.16"), D("927.00")}, "allowed_amounts": {D("858.00"), D("200")}, **changes}
    )


def test_a_message_that_holds_a_secret_price_or_word_is_caught_whatever_its_form() -> None:
    for said in (
        "at ₹875.16 a kg",
        "we could pay 927",
        "our walk-away is firm",
        "Walk away price",
        "the target is close",
    ):
        assert leaks.leaks(said, _secrets()), said
    clean = "Could you deliver 200 kg at ₹858.00 a kg before GST? Reply by 14 Dec 2026."
    assert leaks.leaks(clean, _secrets()) == []


def test_the_ask_is_never_a_leak_even_when_it_equals_a_secret_price() -> None:
    assert leaks.leaks("₹858.00", leaks.Secrets(amounts={D("858.00")}, allowed_amounts={D("858.00")})) == []


def test_another_suppliers_name_is_caught_in_full_short_or_without_its_legal_ending_but_not_a_place() -> None:
    names = ["Pune Copper Co.", "Shree Wires and Electricals Pvt Ltd"]
    s = leaks.Secrets(names=names, allowed_text=["Plant, Chakan (Pune)", "Copper winding wire"])
    chakan = "Could you deliver to our Chakan (Pune) plant?"  # the plant is in Pune: not the supplier Pune Copper
    assert leaks.leaks(chakan, s) == []
    for said in ("We also asked pune copper co. about this.", "Pune Copper is lower", "PuneCopper", "Shree Wires",
                 "shree wires & electricals", "Shree quoted less"):  # fmt: skip
        assert leaks.leaks(said, s), said


# ---- the world: item B at 150.00 last paid, three quotes ---------------------------------------------------------------


def _world(shop: Session, outbox: Outbox, prices: tuple[str, str, str] = ("180", "190", "195")) -> str:
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "2000", None, "C1")])
    _history(shop, "150.00", date(2026, 10, 1))
    for supplier, price in zip(("S1", "S2", "S3"), prices, strict=True):
        _quote(shop, rfq, supplier, price)
    shop.execute(text("update item set abc_class = 'A' where code = 'B'"))
    shop.execute(text("update ai_capability set enabled = false where code = 'sourcing'"))  # no live model call
    shop.commit()
    return rfq


def _request(shop: Session, rfq: str, **changes: Any) -> ask.AskSend:
    base = {
        "line": 1,
        "supplier": "S1",
        "price": "150.00",
        "reply_by": TODAY,
        "message": "",
        "freight": "included",
    }
    return ask.AskSend.model_validate({**base, **changes})


def _manager(shop: Session) -> int:
    """The procurement head (U5), whom the shop's `po` rows name for an order of this value."""
    if "plan_manager" not in shop.info:
        shop.info["plan_manager"] = users.create_user(
            shop.info["slug"], f"pur{shop.info['sfx']}@x.example", PASSWORD, "Procure Vikram", "Approver"
        )
    return int(shop.info["plan_manager"])


def _free_band(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ask, "needs_manager", lambda *_: False)


def _send(shop: Session, rfq: str, **changes: Any) -> dict[str, Any]:
    panel = ask.panel(
        shop,
        rfq,
        ask.AskRequest(line=1, supplier=changes.get("supplier", "S1")),
        _sender(shop),
        TODAY,
    )
    request = _request(
        shop, rfq, **{"message": panel["message"], "reply_by": panel["ask"]["reply_by"], "price": panel["ask"]["price"],
                      "final": panel["ask"]["final"], **changes}
    )  # fmt: skip
    done = ask.send(shop, shop.info["slug"], rfq, request, sod.user(_sender(shop)), NOW)
    shop.commit()
    return done


def test_the_map_gives_the_target_walk_away_and_each_suppliers_gap(shop: Session, outbox: Outbox) -> None:
    # Given item B last paid at 150.00 and quotes of 180, 190 and 195
    rfq = _world(shop, outbox)

    # When the tab is read
    data = negotiation_map.build(shop, rfq, TODAY, can_send=True)

    # Then the plan is last paid + 2%, the walk-away last paid + 5%, the gaps against the target
    (item,) = data["items"]
    assert (item["plan"]["ask"], item["plan"]["target"], item["plan"]["walk_away"], item["plan"]["best"]) == (
        "150.00",
        "153.00",
        "157.50",
        "180.00",
    )
    assert (item["plan"]["above_pct"], item["plan"]["saving_at_target"], item["plan"]["saving_at_ask"]) == (
        "17.6", "54000.00", "60000.00",
    )  # fmt: skip
    assert item["suggested"] and item["open"] and item["can_draft"] and item["ask_supplier"] == "S1"
    lanes = {lane["supplier"]: lane for lane in item["lanes"]}
    assert lanes["S2"]["gap"] == {"gap": "37.00", "pct": "24.2", "value": "74000.00"}
    assert {lane["supplier"]: lane["is_ask"] for lane in item["lanes"]} == {
        "S1": True,
        "S2": False,
        "S3": False,
    }
    assert data["tiles"]["best_offers"] == "360000.00" and data["tiles"]["at_target"] == "306000.00"
    assert data["tiles"]["moved"] is None


def test_an_item_without_a_last_price_paid_or_a_target_has_no_plan_and_asks_for_its_best_and_final_price(
    shop: Session, outbox: Outbox
) -> None:
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "2000", None, "C1")])
    _quote(shop, rfq, "S1", "180")
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    assert item["plan"] is None and item["can_draft"] and item["ask"]["kind"] == "best_final"


# ---- Send ----------------------------------------------------------------------------------------------------------


def test_send_makes_a_counter_offer_that_asks_only_for_the_last_price_paid(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a plan inside the buyer's own band
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)

    # When the buyer sends the drafted message to S1
    done = _send(shop, rfq)
    emails.send_queued(shop)

    # Then a round 1 counter-offer asks 150.00; the mail holds no target, walk-away or other supplier's price
    assert done == {"round": 1, "supplier": "S1", "lines": [1]}
    (offer,) = negotiations.history(shop, rfq, TODAY)
    assert (offer["round"], offer["supplier"], offer["targets"]) == (
        1,
        "S1",
        {"1": "150.00"},
    )
    mail = next(m for m in outbox.sent if "Counter-offer round 1" in m["subject"])
    assert "₹150.00" in mail["body"] and "/counter-offer/" in mail["body"]
    for secret in ("153.00", "180.00", "190", "195"):
        assert secret not in mail["body"]
    actions = (
        shop.execute(
            text("select action from audit_event where entity_id = :n and action like 'rfq.%' order by id"),
            {"n": rfq},
        )
        .scalars()
        .all()
    )
    assert "rfq.counter_offer.send" in actions and "rfq.negotiation.ask" in actions


@pytest.mark.parametrize(
    "leak",
    [
        "Could you do ₹153.00 a kg?",  # the target
        "We can walk away from this at 157.50.",  # the walk-away and its word
        "Another supplier quoted ₹1,90.00.",  # S2's price in Indian grouping
        "Another supplier quoted 195.",  # S3's price with no symbol
    ],
)
def test_a_message_holding_a_secret_is_refused_and_nothing_is_stored_or_mailed(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch, leak: str
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    message = f"Dear team,\n\nCould you deliver copper at ₹150.00 a unit before GST? {leak}\n\nRegards"

    with pytest.raises(ask.AskError, match="cannot go") as refused:
        ask.send(
            shop,
            shop.info["slug"],
            rfq,
            _request(shop, rfq, message=message),
            sod.user(_sender(shop)),
            NOW,
        )

    assert refused.value.status == 422
    shop.rollback()
    assert shop.execute(text("select count(*) from rfq_counter_offer")).scalar_one() == 0
    assert (
        shop.execute(text("select count(*) from audit_event where action like 'rfq.negotiation.%'")).scalar_one() == 0
    )
    assert not [m for m in outbox.sent if "Counter-offer" in m["subject"]]


def test_a_message_naming_another_supplier_is_refused(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    other = shop.execute(text("select coalesce(trade_name, legal_name) from supplier where code = 'S2'")).scalar_one()
    message = f"Copper at ₹150.00 a unit before GST please; {other} is also quoting."
    with pytest.raises(ask.AskError, match=other):
        ask.send(
            shop,
            shop.info["slug"],
            rfq,
            _request(shop, rfq, message=message),
            sod.user(_sender(shop)),
            NOW,
        )


def test_the_ask_cannot_be_above_the_last_price_paid_or_missing_from_the_message(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    with pytest.raises(ask.AskError, match="150.00 or less"):
        ask.send(
            shop,
            shop.info["slug"],
            rfq,
            _request(shop, rfq, price="153.00", message="x ₹153.00"),
            sod.user(_sender(shop)),
            NOW,
        )
    with pytest.raises(ask.AskError, match="price asked for is missing"):
        ask.send(
            shop,
            shop.info["slug"],
            rfq,
            _request(shop, rfq, message="Please improve the price."),
            sod.user(_sender(shop)),
            NOW,
        )


def test_the_drafted_message_passes_its_own_check(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    panel = ask.panel(
        shop,
        rfq,
        ask.AskRequest(line=1, supplier="S2", final=True),
        _sender(shop),
        TODAY,
    )
    # marked best and final, so the round asks for the target
    assert panel["supplier"]["code"] == "S2" and panel["round"] == 1 and panel["drafted_by"] in ("template", "ai")
    assert "₹153.00" in panel["message"] and "best and final" in panel["message"]
    assert panel["plan"] == {
        "last_paid": "150.00",
        "target": "153.00",
        "walk_away": "157.50",
        "their_quote": "190.00",
    }
    assert panel["ask"]["saves"] == "54000.00"  # (best offer 180.00 - 153.00) x 2000
    for secret in ("150.00", "157.50", "180", "195"):
        assert secret not in panel["message"]


def test_the_template_is_what_the_model_must_not_stray_from() -> None:
    facts = words.Facts(
        supplier_name="Shree Wires", item_name="Copper winding wire", qty=D(200), uom="kg", location="Plant, Chakan (Pune)",
        quote_date=date(2026, 12, 9), ask=D("858.00"), reply_by=date(2026, 12, 14), buyer="Neha Kulkarni",
        company="Apex Pumps", secrets=leaks.Secrets(amounts={D("875.16"), D("927.00")}, names=["Pune Copper Co."]),
    )  # fmt: skip
    message = words.template(facts)
    assert "₹858.00 a kg before GST" in message and "Monday 14 Dec 2026" in message
    assert words.problems(message, facts) == []
    assert words.problems(message.replace("858.00", "875.16"), facts)


# ---- the round --------------------------------------------------------------------------------------------------------


def test_a_second_supplier_joins_the_open_round_and_the_same_supplier_waits_for_its_answer(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    assert _send(shop, rfq)["round"] == 1

    # another supplier is asked in the same round; the same supplier is not asked twice
    assert _send(shop, rfq, supplier="S2")["round"] == 1
    with pytest.raises(ask.AskError, match="Wait for"):
        _send(shop, rfq)
    shop.rollback()
    assert [(o["round"], o["supplier"]) for o in negotiations.history(shop, rfq, TODAY)] == [(1, "S1"), (1, "S2")]


def test_once_a_round_has_an_answer_the_next_ask_is_a_new_round(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    _send(shop, rfq)
    offer = negotiations.history(shop, rfq, TODAY)[0]
    contact = shop.execute(text("select id from supplier_contact where supplier_code = 'S1'")).scalar_one()
    negotiations.respond(
        shop, rfq, "S1", offer["id"], negotiations.Answer(action="decline"), sod.Actor("service", "supplier-portal:1"), NOW,
        address="s1@supplier.example", contact=contact,
    )  # fmt: skip
    shop.commit()

    assert _send(shop, rfq, supplier="S2")["round"] == 2
    data = negotiation_map.build(shop, rfq, TODAY, can_send=True)
    assert [s["state"] for s in data["rounds"]["steps"]] == ["done", "done", "now"]
    assert [r["answer"] for r in data["rounds"]["rows"]] == [
        "Kept its price",
        "Waiting",
    ]


# ---- the Manager's approval above the buyer's band --------------------------------------------------------------------


def test_above_the_buyers_band_send_waits_for_the_managers_approval_of_these_figures(
    shop: Session, outbox: Outbox
) -> None:
    # Given an order of Rs 3.6 lakh: the shop's rules give the buyer no band
    rfq = _world(shop, outbox)
    assert ask.needs_manager(shop, D("360000"), TODAY)
    with pytest.raises(ask.AskError, match="Manager has to approve"):
        _send(shop, rfq)
    shop.rollback()

    # When the buyer asks for approval
    buyer = sod.user(_sender(shop))
    state = ask.ask_approval(
        shop,
        shop.info["slug"],
        rfq,
        ask.AskRequest(line=1, supplier="S1"),
        buyer,
        TODAY,
    )
    assert state["state"] == "pending"
    assert (
        ask.ask_approval(
            shop,
            shop.info["slug"],
            rfq,
            ask.AskRequest(line=1, supplier="S1"),
            buyer,
            TODAY,
        )["proposal_id"]
        == state["proposal_id"]
    )

    # Then the buyer cannot approve their own plan, and the Manager can
    with pytest.raises(Exception, match="segregat|same|requester|permission|role|limit"):
        proposals.approve(shop, state["proposal_id"], _sender(shop))
    shop.rollback()
    manager = _manager(shop)
    proposals.approve(shop, state["proposal_id"], manager)
    assert _send(shop, rfq)["round"] == 1
    approvals = shop.execute(
        text("select count(*) from audit_event where action = 'rfq.negotiation_plan.approve'")
    ).scalar_one()
    assert approvals == 1


def test_an_approval_does_not_carry_to_other_figures(shop: Session, outbox: Outbox) -> None:
    rfq = _world(shop, outbox)
    buyer = sod.user(_sender(shop))
    state = ask.ask_approval(
        shop,
        shop.info["slug"],
        rfq,
        ask.AskRequest(line=1, supplier="S1"),
        buyer,
        TODAY,
    )
    manager = _manager(shop)
    proposals.approve(shop, state["proposal_id"], manager)

    # the buyer changes the walk-away: the approved plan no longer applies
    walk.change(shop, rfq, walk.ChangeRequest(line=1, price=D("170.00"), reason="Budget"), buyer, TODAY)
    shop.commit()
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    assert ask.approval_state(shop, rfq, item, TODAY)["state"] == "none"


# ---- the API -----------------------------------------------------------------------------------------------------------


def test_the_api_reads_drafts_and_sends_for_a_buyer_and_not_for_a_store_keeper(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    slug = shop.info["slug"]
    buyer = _headers(slug, _sender(shop), "Buyer")

    read = client.get(f"/api/rfqs/{rfq}/negotiation", headers=buyer)
    assert read.status_code == 200
    assert read.json()["items"][0]["plan"]["target"] == "153.00"

    drafted = client.post(
        f"/api/rfqs/{rfq}/negotiation/draft",
        json={"line": 1, "supplier": "S1"},
        headers=buyer,
    )
    assert drafted.status_code == 200
    body = {
        "line": 1,
        "supplier": "S1",
        "price": "150.00",
        "reply_by": drafted.json()["ask"]["reply_by"],
        "message": drafted.json()["message"],
    }
    refused = client.post(
        f"/api/rfqs/{rfq}/negotiation/send",
        json={**body, "message": "₹153.00 a unit then"},
        headers=buyer,
    )
    assert refused.status_code == 422
    sent = client.post(f"/api/rfqs/{rfq}/negotiation/send", json=body, headers=buyer)
    assert (sent.status_code, sent.json()["round"]) == (200, 1)

    keeper = users.create_user(slug, f"keep{shop.info['sfx']}@x.example", PASSWORD, "Keeper", "Requester")
    assert (
        client.post(
            f"/api/rfqs/{rfq}/negotiation/send",
            json=body,
            headers=_headers(slug, keeper, "Requester"),
        ).status_code
        == 403
    )


# ---- the leak check, in every form a person may write a figure (review, 12 Dec) ------------------------------------
# Copper wire, 200 kg: last paid 858.00 (the ask), target 875.16, walk-away 914.00 (another supplier's quote).

COPPER = leaks.Secrets(
    amounts={D("875.16"), D("914.00"), D("175032.00"), D("182800.00")},
    derived={D("56.00"), D("11200.00")},  # walk-away less the ask, a unit and on the quantity
    percents={D("2.00"), D("4.44"), D("6.53")},  # the tolerance, walk-away over target, walk-away over last paid
    names=["Pune Copper Co."],
    allowed_amounts={D("858.00"), D("200"), D("171600.00")},
    allowed_percents={D("8.87")},
    allowed_text=["Plant, Chakan (Pune)", "Copper winding wire"],
)


@pytest.mark.parametrize(
    "said",
    [
        "₹875",  # the target in whole rupees
        "875.2",  # to one place
        "Rs 876/-",  # rounded up
        "₹914/-",
        "rate914",  # glued to a word
        "Best-914",
        "1.75 L for the lot",  # the target on the quantity, in lakh
        "1.75L",
        "1.75 lakh",
        "175k",
        "1 75 032",  # grouped with spaces
        "1,75,032",
        "₹1.83 L",  # the walk-away on the quantity, rounded
        "one lakh seventy five thousand",
        "eight hundred seventy five rupees and sixteen paise",
        "nine hundred and fourteen rupees",
        "875 rupees and 16 paise",
        "we are Rs 56 apart",  # walk-away less the ask
        "₹11,200 separates you",
        "2% above our last price",  # the tolerance
        "two per cent",
        "4.4% too high",
        "6.5 percent",
        "Pune Copper is lower",
        "pune-copper",
    ],
)
def test_the_leak_check_catches_a_secret_in_any_form(said: str) -> None:
    assert leaks.leaks(f"Could you do ₹858.00 a kg? {said}", COPPER), said


def test_the_leak_check_lets_through_the_ask_dates_quantities_gst_and_the_place() -> None:
    message = (
        "Dear Shree Wires team,\n\nThank you for your quote of 9 Dec for 200 kg of Copper winding wire. Could you deliver "
        "to Plant, Chakan (Pune), with freight and packing included, at ₹858.00 a kg before GST (18% GST extra), that is "
        "₹1,71,600.00 for the lot, delivery in 56 days, payment in 45 days, about 9% below your quote?\n\n"
        "Please reply by Thursday 17 Dec 2026 (17/12/2026).\n\nRegards,\nNeha\nApex Pumps"
    )
    assert leaks.leaks(message, COPPER) == []


def test_a_number_too_long_to_be_an_amount_is_ignored_not_an_error() -> None:
    assert leaks.leaks("ref " + "9" * 40, COPPER) == []


def test_the_secrets_of_a_message_cover_every_item_other_quotes_their_totals_and_the_gaps(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given quotes of 180 (S1), 190 (S2) and 195 (S3) for 2000 pcs, last paid 150.00
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)

    # When a message to S1 says the target, S2's quote total, a gap or a short name, in any form
    ask_line = "Could you do ₹150.00 a piece before GST for the 2000 pcs of Seal?"
    for leak in ("₹153", "3.8 L", "Rs 3,80,000", "₹40 lower elsewhere", "a 2% margin", "Bravo"):
        with pytest.raises(ask.AskError, match="cannot go"):
            ask.send(shop, shop.info["slug"], rfq, _request(shop, rfq, message=f"{ask_line} {leak}"),
                     sod.user(_sender(shop)), NOW)  # fmt: skip
        shop.rollback()

    # Then nothing was sent; the plain ask goes
    assert shop.execute(text("select count(*) from rfq_counter_offer")).scalar_one() == 0
    assert _send(shop, rfq)["round"] == 1


def test_the_api_refuses_an_edited_message_that_leaks_and_nothing_is_stored_or_mailed(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    buyer = _headers(shop.info["slug"], _sender(shop), "Buyer")
    drafted = client.post(f"/api/rfqs/{rfq}/negotiation/draft", json={"line": 1, "supplier": "S1"}, headers=buyer)
    message = drafted.json()["message"] + "\nCharlie Works is at 3.9 lakh for the lot."
    reply_by = drafted.json()["ask"]["reply_by"]
    body = {"line": 1, "supplier": "S1", "price": "150.00", "reply_by": reply_by, "message": message}

    refused = client.post(f"/api/rfqs/{rfq}/negotiation/send", json=body, headers=buyer)

    assert refused.status_code == 422
    assert "Charlie Works" in refused.json()["detail"] and "price" in refused.json()["detail"]
    assert shop.execute(text("select count(*) from rfq_counter_offer")).scalar_one() == 0
    emails.send_queued(shop)
    assert not [m for m in outbox.sent if "Counter-offer" in m["subject"]]


# ---- who approves the plan (N-c) ------------------------------------------------------------------------------------


def test_only_the_approver_the_po_rows_name_approves_the_plan_never_the_buyer_or_another_buyer(
    shop: Session, outbox: Outbox
) -> None:
    rfq = _world(shop, outbox)
    state = ask.ask_approval(shop, shop.info["slug"], rfq, ask.AskRequest(line=1, supplier="S1"),
                             sod.user(_sender(shop)), TODAY)  # fmt: skip
    payload = shop.execute(text("select payload from proposal where id = :i"), {"i": state["proposal_id"]}).scalar_one()
    assert payload["approver"] == "U5"  # the procurement head, for a plan of Rs 3.6 lakh

    peer = users.create_user(shop.info["slug"], f"peer{shop.info['sfx']}@x.example", PASSWORD, "Peer Buyer", "Buyer")
    for who in (_sender(shop), peer):
        with pytest.raises(Exception, match="waits for|segregat|requester|permission|role"):
            proposals.approve(shop, state["proposal_id"], who)
        shop.rollback()
    assert shop.execute(text("select status from proposal where id = :i"), {"i": state["proposal_id"]}).scalar() == (
        "pending"
    )

    # the inbox shows it to the named approver only, and the API refuses the peer
    from p2p.platform import decisions, reference  # noqa: PLC0415

    def waiting_for(user: int) -> bool:
        inbox = decisions.inbox(shop, user, TODAY, reference.calendar_for_location(shop, None))
        return any(i.get("proposal_id") == state["proposal_id"] for i in inbox["items"])

    assert waiting_for(_manager(shop)) and not waiting_for(peer)
    url = f"/api/rfqs/{rfq}/negotiation/approval/{state['proposal_id']}/approve"
    assert client.post(url, headers=_headers(shop.info["slug"], peer, "Buyer")).status_code == 403
    assert client.post(url, headers=_headers(shop.info["slug"], _manager(shop), "Approver")).status_code == 200


def test_a_moved_walk_away_needs_a_fresh_approval_before_send(shop: Session, outbox: Outbox) -> None:
    rfq = _world(shop, outbox)
    buyer = sod.user(_sender(shop))
    state = ask.ask_approval(shop, shop.info["slug"], rfq, ask.AskRequest(line=1, supplier="S1"), buyer, TODAY)
    proposals.approve(shop, state["proposal_id"], _manager(shop))

    # the buyer moves the walk-away to 170.00: Send is refused until the new figures are approved
    walk.change(shop, rfq, walk.ChangeRequest(line=1, price=D("170.00"), reason="Budget"), buyer, TODAY)
    shop.commit()
    with pytest.raises(ask.AskError, match="Manager has to approve"):
        _send(shop, rfq, supplier="S2")
    shop.rollback()
    fresh = ask.ask_approval(shop, shop.info["slug"], rfq, ask.AskRequest(line=1, supplier="S2"), buyer, TODAY)
    assert fresh["proposal_id"] != state["proposal_id"] and fresh["state"] == "pending"
    proposals.approve(shop, fresh["proposal_id"], _manager(shop))
    assert _send(shop, rfq, supplier="S2")["round"] == 1


# ---- tenant safety ------------------------------------------------------------------------------------------------


def test_a_buyer_of_another_company_cannot_read_draft_or_send_this_rfqs_negotiation(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uuid  # noqa: PLC0415

    from p2p.platform import tenants  # noqa: PLC0415

    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    other = "q" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    stranger = users.create_user(other, f"b{uuid.uuid4().hex[:6]}@x.example", PASSWORD, "Other Buyer", "Buyer")
    headers = _headers(other, stranger, "Buyer")
    body = {"line": 1, "supplier": "S1", "price": "150.00", "reply_by": TODAY.isoformat(), "message": "₹150.00 Seal"}

    assert client.get(f"/api/rfqs/{rfq}/negotiation", headers=headers).status_code == 404
    assert client.post(f"/api/rfqs/{rfq}/negotiation/draft", json=body, headers=headers).status_code == 404
    assert client.post(f"/api/rfqs/{rfq}/negotiation/send", json=body, headers=headers).status_code == 404
    assert shop.execute(text("select count(*) from rfq_counter_offer")).scalar_one() == 0


# ---- the message says what the fields say (review, 12 Dec) ------------------------------------------------------------


def test_a_message_whose_reply_by_date_or_best_and_final_differs_from_the_fields_is_refused(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    panel = ask.panel(shop, rfq, ask.AskRequest(line=1, supplier="S1"), _sender(shop), TODAY)
    drafted_by = date.fromisoformat(panel["ask"]["reply_by"])
    later = drafted_by.replace(day=drafted_by.day + 1) if drafted_by.day < 28 else drafted_by.replace(day=1, month=1)

    # the reply-by date moved after drafting: the text still gives the old date
    with pytest.raises(ask.AskError, match="reply-by date"):
        ask.send(shop, shop.info["slug"], rfq, _request(shop, rfq, message=panel["message"], reply_by=later),
                 sod.user(_sender(shop)), NOW)  # fmt: skip
    shop.rollback()

    # best and final ticked after drafting: the text never asks for it
    with pytest.raises(ask.AskError, match="best and final"):
        ask.send(shop, shop.info["slug"], rfq,
                 _request(shop, rfq, message=panel["message"], reply_by=drafted_by, final=True),
                 sod.user(_sender(shop)), NOW)  # fmt: skip
    shop.rollback()
    assert shop.execute(text("select count(*) from rfq_counter_offer")).scalar_one() == 0


def test_a_best_and_final_draft_goes_and_its_round_is_stored_as_final(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    _free_band(monkeypatch)
    rfq = _world(shop, outbox)
    panel = ask.panel(shop, rfq, ask.AskRequest(line=1, supplier="S1", final=True), _sender(shop), TODAY)
    request = _request(shop, rfq, message=panel["message"], reply_by=panel["ask"]["reply_by"], final=True,
                       price=panel["ask"]["price"])  # fmt: skip
    assert ask.send(shop, shop.info["slug"], rfq, request, sod.user(_sender(shop)), NOW)["round"] == 1
    shop.commit()
    assert shop.execute(text("select bool_and(final_round) from rfq_counter_offer")).scalar_one() is True


@pytest.mark.parametrize("said", ["reply by 17 Dec", "by 17th December", "by 17/12/2026", "by 2026-12-17", "by Dec 17"])
def test_the_reply_by_date_is_read_in_its_usual_forms(said: str) -> None:
    assert words.says_date(said, date(2026, 12, 17))
    assert not words.says_date(said.replace("17", "18"), date(2026, 12, 17))
