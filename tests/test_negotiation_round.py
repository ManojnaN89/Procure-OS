"""Negotiation rounds across items: the age of the last price paid, a reply that came late, one message a supplier with
every item asked of it, an item never bought, and terms a supplier changes in a round."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_negotiation_brief import _history
from test_negotiation_tab import _free_band
from test_orders import TODAY, _headers, _quote, _sent_rfq, shop  # noqa: F401 - fixture
from test_rfq_negotiation import NOW, _opening_quote, _respond, _send
from test_sourcing import Outbox, _sender, db, outbox  # noqa: F401 - fixtures

from p2p.ai_steps import negotiation_message as words
from p2p.ai_steps import negotiation_round_message as round_words
from p2p.formulas import message_leaks as leaks
from p2p.formulas import negotiation as fig
from p2p.formulas.calendar import IST
from p2p.main import app
from p2p.orders import quotes
from p2p.platform import emails, permissions, sod
from p2p.sourcing import negotiation_ask as ask
from p2p.sourcing import negotiation_map, negotiation_review, negotiations
from p2p.sourcing import negotiation_picks as picks_of

D = Decimal
client = TestClient(app)


# ---- the age of the last price paid ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("age", "old"), [(0, False), (89, False), (90, False), (91, True), (400, True)])
def test_a_last_price_is_old_after_ninety_days_and_not_on_the_ninetieth(age: int, old: bool) -> None:
    assert fig.aged(age, 90) is old


@pytest.mark.parametrize(("value", "days"), [(None, 90), ("", 90), ("120", 120), ("0", 90), ("-5", 90), ("abc", 90)])
def test_the_age_limit_is_the_company_setting_and_a_bad_value_falls_back_to_ninety(
    value: str | None, days: int
) -> None:
    assert fig.last_paid_max_days(value) == days


def test_the_age_counts_whole_days_from_the_order_to_today() -> None:
    assert fig.last_paid_age(date(2026, 8, 8), TODAY) == 90
    assert fig.last_paid_age(TODAY, TODAY) == 0


def _aged_world(shop: Session, outbox: Outbox, days: int) -> dict:  # noqa: F811
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "2000", None, "C1")])
    _history(shop, "150.00", TODAY - timedelta(days=days))
    for supplier, price in (("S1", "180"), ("S2", "190")):
        _quote(shop, rfq, supplier, price)
    shop.commit()
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    return item


@pytest.mark.parametrize(("days", "old"), [(90, False), (91, True)])
def test_the_tab_flags_a_last_price_older_than_ninety_days_and_changes_no_price(
    shop: Session,
    outbox: Outbox,
    days: int,
    old: bool,  # noqa: F811
) -> None:
    # Given the last price paid for 150.00 was paid 90 or 91 days ago
    item = _aged_world(shop, outbox, days)

    # Then only the flag differs: the figures stand
    assert item["last_paid"]["age_days"] == days and item["last_paid"]["aged"] is old
    assert item["last_paid"]["max_days"] == 90
    assert (item["plan"]["ask"], item["plan"]["target"], item["plan"]["walk_away"]) == ("150.00", "153.00", "157.50")


def test_the_age_limit_follows_the_company_setting(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    shop.execute(text("update org_setting set value = '30' where key = 'negotiation_last_paid_max_days'"))
    item = _aged_world(shop, outbox, 31)
    assert item["last_paid"]["aged"] is True and item["last_paid"]["max_days"] == 30


# ---- a reply that came late ---------------------------------------------------------------------------------------


NEXT_DAY = datetime.combine(TODAY + timedelta(days=1), time(10), IST)


def _record(shop: Session, rfq: str, offer_id: int, action: str = "revise", price: str | None = "170", **entry: Any):  # noqa: ANN202
    reply = negotiations.Answer(action=action, prices={1: D(price)} if price else {})
    done = negotiations.record_late(
        shop, rfq, offer_id, reply, negotiations.BuyerEntry(entry.get("how", "phone"), entry.get("note", "rang me")),
        sod.user(_sender(shop)), entry.get("now", NEXT_DAY),
    )  # fmt: skip
    shop.commit()
    return done


def test_a_reply_on_the_reply_by_day_is_taken_from_the_supplier_and_the_day_after_it_is_not(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given a counter-offer to be answered by TODAY
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)

    # Then the supplier's own path refuses the next day
    with pytest.raises(negotiations.NegotiationError, match="expired"):
        _respond(shop, rfq, offer["id"], "revise", price="170", now=NEXT_DAY)
    shop.rollback()

    # but takes the reply on the day itself
    assert _respond(shop, rfq, offer["id"], "revise", price="170") == f"{rfq}-S1-R2"


def test_the_buyer_records_a_reply_that_came_after_the_deadline_with_an_audit_row_saying_so(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given a final-round counter-offer whose deadline has passed, with no round left after it
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq, final_round=True)

    # When the buyer records the supplier's phone reply the day after
    quote_no = _record(shop, rfq, offer["id"], how="phone", note="Rang at 5 pm, agreed 170")

    # Then the revision is in, entered by the buyer, and the audit row says it came after the deadline
    assert quote_no == f"{rfq}-S1-R2"
    assert shop.execute(
        text("select unit_price, discount_pct from quote_line where quote_no = :q"), {"q": quote_no}
    ).one() == (D("170.00"), D(0))
    assert shop.execute(text("select channel, entered_by from quote where no = :q"), {"q": quote_no}).one() == (
        "entered", str(_sender(shop)),
    )  # fmt: skip
    row = shop.execute(
        text("select reason, after from audit_event where entity_id = :n and action = 'rfq.counter_offer.revise'"),
        {"n": rfq},
    ).one()
    assert "Entered by the buyer after the deadline (phone)" in row[0] and "Rang at 5 pm" in row[0]
    assert row[1]["entered_by_buyer"] is True and row[1]["after_deadline"] is True
    (history,) = negotiations.history(shop, rfq, TODAY + timedelta(days=1))
    assert (history["status"], history["response_quote_no"]) == ("revise", quote_no)


def test_the_buyer_can_key_in_the_answer_before_the_deadline_and_the_supplier_cannot_then_answer_the_same_offer(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given an offer still open to the supplier on its reply-by day
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    (row,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["rounds"]["rows"]
    assert row["can_record_late"] is True

    # When the buyer enters what the supplier said by phone
    assert _record(shop, rfq, offer["id"], now=NOW, how="phone", note="Rang at 11, agreed 170") == f"{rfq}-S1-R2"

    # Then the audit row says the buyer entered it, not that it was late, and the supplier's own answer is refused
    after = shop.execute(
        text("select reason, after from audit_event where entity_id = :n and action = 'rfq.counter_offer.revise'"),
        {"n": rfq},
    ).one()
    assert after[0].startswith("Entered by the buyer (phone)") and after[1]["after_deadline"] is False
    with pytest.raises(negotiations.NegotiationError, match="already has a response"):
        _respond(shop, rfq, offer["id"], "revise", price="160")
    shop.rollback()


def test_a_late_reply_cannot_be_recorded_twice_after_a_newer_round_or_once_the_rfq_is_awarded(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    assert _record(shop, rfq, offer["id"])
    with pytest.raises(negotiations.NegotiationError, match="already has a response"):
        _record(shop, rfq, offer["id"])
    shop.rollback()

    # Given a second offer in the next round, then the RFQ awarded
    second = _send(shop, rfq, final_round=True)
    shop.execute(text("update rfq set status = 'awarded' where no = :n"), {"n": rfq})
    shop.commit()
    with pytest.raises(negotiations.NegotiationError, match="stopped collecting offers"):
        _record(shop, rfq, second["id"], now=datetime.combine(TODAY + timedelta(days=3), time(10), IST))
    shop.rollback()


def test_only_someone_who_may_send_rfqs_records_a_late_reply(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    keeper = shop.execute(text("select user_id from user_profile where role = 'Requester' limit 1")).scalar()
    with pytest.raises(permissions.Refused):
        negotiations.record_late(
            shop, rfq, offer["id"], negotiations.Answer(action="decline"), negotiations.BuyerEntry("phone", ""),
            sod.user(int(keeper or 0)), NEXT_DAY,
        )  # fmt: skip
    shop.rollback()


def _stored_mail(shop: Session, rfq: str, subject: str) -> int:
    return int(
        shop.execute(
            text(
                "insert into email_message (message_id, direction, from_addr, to_addr, subject, body_text, sent_at, "
                "linked_type, linked_id) values (:m, 'in', 's1@supplier.example', 'p@x', :s, 'Revise 1=170', now(), "
                "'rfq', :r) returning id"
            ),
            {"m": f"<{subject}@x>", "s": subject, "r": rfq},
        ).scalar_one()
    )


def _draft_of(shop: Session, rfq: str, mail: int) -> None:
    shop.execute(
        text(
            "insert into quote_draft (rfq_no, supplier_code, email_id, status, problems) values "
            "(:n, 'S1', :e, 'needs_person', cast(:p as jsonb))"
        ),
        {"n": rfq, "e": mail, "p": '["This counter-offer has expired. Ask the buyer to open another round."]'},
    )


def test_the_emailed_copy_of_the_same_round_is_dealt_with_when_the_buyer_records_it_and_another_rounds_is_not(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given the supplier's late emails of round 1 and of round 2 were stored as drafts for a person
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    own = _stored_mail(shop, rfq, f"Re: [Counter-offer round 1] {rfq}")
    other = _stored_mail(shop, rfq, f"Re: [Counter-offer round 2] {rfq}")
    _draft_of(shop, rfq, own)
    _draft_of(shop, rfq, other)
    shop.commit()

    # When the buyer records the reply of round 1
    _record(shop, rfq, offer["id"])

    # Then only that round's draft is dismissed, with an audit row
    states = dict(shop.execute(text("select email_id, status from quote_draft")).all())
    assert states == {own: "dismissed", other: "needs_person"}
    assert shop.execute(text("select count(*) from audit_event where action = 'quote_draft.dismiss'")).scalar_one() == 1


def test_a_late_reply_of_an_earlier_round_can_still_be_recorded_after_a_newer_round_was_sent(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given round 1 went unanswered past its deadline and round 2 was sent the next day
    rfq = _opening_quote(shop, outbox)
    first = _send(shop, rfq)
    draft = negotiations.CounterOffer.model_validate(
        {"suppliers": ["S1"], "targets": {1: "175.50"}, "reply_by": NEXT_DAY.date()}
    )
    negotiations.send(shop, shop.info["slug"], rfq, draft, sod.user(_sender(shop)), NEXT_DAY)
    shop.commit()
    data = negotiation_map.build(shop, rfq, NEXT_DAY.date(), can_send=True)
    assert {(r["round"], r["can_record_late"]) for r in data["rounds"]["rows"]} == {(1, True), (2, True)}

    # When the buyer records the round 1 reply
    assert _record(shop, rfq, first["id"]) == f"{rfq}-S1-R2"


def test_nothing_is_ticked_for_an_item_that_is_inside_its_target_awarded_or_not_worth_a_negotiation(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given Shree's copper at 870.00 is inside its target of 875.16, and the other items are open
    rfq = _three_items(
        shop,
        outbox,
        {"S1": {1: "870", 2: "445", 3: "20"}, "S2": {1: "910", 2: "432", 3: "22"}, "S3": {2: "436", 3: "19.20"}},
    )
    items = {i["line"]: i for i in negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]}
    assert not items[1]["open"] and not any(lane["tick"] for lane in items[1]["lanes"])
    assert all(any(lane["tick"] for lane in items[n]["lanes"]) for n in (2, 3))

    # and an item the company does not negotiate has no ticks either
    shop.execute(text("update item set abc_class = 'C' where code = 'GK'"))
    shop.execute(
        text(
            "insert into org_setting (key, value) values ('negotiation_line_value', '1000000') on conflict (key) do update set value = excluded.value"
        )
    )
    shop.execute(
        text(
            "insert into org_setting (key, value) values ('negotiation_rfq_value', '100000000') on conflict (key) do update set value = excluded.value"
        )
    )
    shop.commit()
    items = {i["line"]: i for i in negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]}
    assert not items[3]["suggested"] and not any(lane["tick"] for lane in items[3]["lanes"])


# ---- one message a supplier, with every item ticked for it --------------------------------------------------------


# Copper 200 (last paid 858.00), bearing 100 (415.00), gasket 500 (18.50); Shree = S1, Pune = S2, Deccan = S3
PAID = {"CU": "858.00", "BR": "415.00", "GK": "18.50"}
QTY = {"CU": "200", "BR": "100", "GK": "500"}
FIRST = {
    "S1": {1: "900", 2: "445", 3: "20"},
    "S2": {1: "910", 2: "432", 3: "22"},
    "S3": {2: "436", 3: "19.20"},  # Deccan did not quote copper
}


def _multi_quote(db: Session, rfq: str, supplier: str, prices: dict[int, str]) -> None:
    quotes.enter_quote(
        db, rfq,
        quotes.QuoteInput(
            supplier_code=supplier, valid_until=date(2026, 12, 31),
            lines=[quotes.QuoteLineInput(line, D(price), D(18), delivery_days=5) for line, price in prices.items()],
        ),
        sod.user(1), now=datetime.combine(TODAY, time(12), IST),
    )  # fmt: skip
    db.commit()


def _three_items(
    shop: Session,
    outbox: Outbox,
    quoted: dict[str, dict[int, str]] | None = None,
    paid: dict[str, str] | None = None,  # noqa: F811
) -> str:
    """The owner's example RFQ: three items, three suppliers, last paid on each (or on the items of `paid`)."""
    paid = PAID if paid is None else paid
    for code, name in (("CU", "Copper winding wire"), ("BR", "Bearing 6205"), ("GK", "Gasket set")):
        shop.execute(
            text(
                "insert into item (code, name, category_code, base_uom, purchase_uom, active, stocked, abc_class) "
                "values (:c, :n, 'C1', 'NOS', 'NOS', true, true, 'A')"
            ),
            {"c": code, "n": name},
        )
        if paid.get(code):
            shop.execute(
                text(
                    "insert into order_history (po_no, line_no, item_code, location_code, ordered_on, qty, uom, unit_price) "
                    "values (:po, 1, :c, 'WH-BLR', :on, 10, 'NOS', :p)"
                ),
                {"po": f"OLD-{code}", "c": code, "on": date(2026, 10, 1), "p": paid[code]},
            )
    shop.commit()
    _, rfq = _sent_rfq(shop, outbox, lines=[(c, QTY[c], None, "C1") for c in ("CU", "BR", "GK")])
    for supplier, prices in (quoted or FIRST).items():
        _multi_quote(shop, rfq, supplier, prices)
    shop.execute(text("update ai_capability set enabled = false where code = 'sourcing'"))  # no live model call
    shop.commit()
    return rfq


def _panel(shop: Session, rfq: str, supplier: str, **changes: Any) -> dict[str, Any]:
    return ask.panel(shop, rfq, ask.AskRequest(line=1, supplier=supplier, **changes), _sender(shop), TODAY)


def _ask_send(shop: Session, rfq: str, supplier: str, message: str | None = None, **changes: Any) -> dict[str, Any]:
    panel = _panel(shop, rfq, supplier, **changes)
    request = ask.AskSend.model_validate({
        "line": 1, "supplier": supplier, "reply_by": panel["ask"]["reply_by"],
        "message": message if message is not None else panel["message"], "round": panel["round"], **changes,
    })  # fmt: skip
    done = ask.send(shop, shop.info["slug"], rfq, request, sod.user(_sender(shop)), NOW)
    shop.commit()
    return done


def _asked(shop: Session, rfq: str) -> dict[tuple[int, str], dict[str, Any]]:
    return {(o["round"], o["supplier"]): o["targets"] for o in negotiations.history(shop, rfq, TODAY)}


def _decline_all(shop: Session, rfq: str) -> None:
    for offer in negotiations.history(shop, rfq, TODAY):
        if offer["status"] == "pending":
            contact = shop.execute(
                text("select id from supplier_contact where supplier_code = :s"), {"s": offer["supplier"]}
            ).scalar_one()
            negotiations.respond(
                shop, rfq, offer["supplier"], offer["id"], negotiations.Answer(action="decline"),
                sod.Actor("service", "supplier-portal:1"), NOW, address=f"{offer['supplier'].lower()}@supplier.example",
                contact=contact,
            )  # fmt: skip
    shop.commit()


def test_the_map_gives_the_three_figures_of_each_item_and_ticks_the_lead_and_next_two_suppliers(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _three_items(shop, outbox)
    items = {i["name"]: i for i in negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]}
    copper, bearing, gasket = items["Copper winding wire"], items["Bearing 6205"], items["Gasket set"]
    assert [(i["plan"]["ask"], i["plan"]["target"], i["plan"]["walk_away"]) for i in (copper, bearing, gasket)] == [
        ("858.00", "875.16", "900.90"), ("415.00", "423.30", "435.75"), ("18.50", "18.87", "19.43"),
    ]  # fmt: skip
    assert {lane["supplier"] for lane in copper["lanes"] if lane["tick"]} == {"S1", "S2"}  # nobody else quoted it
    assert {lane["supplier"] for lane in gasket["lanes"] if lane["tick"]} == {"S1", "S2", "S3"}


def test_a_four_supplier_item_ticks_only_the_lead_and_the_next_two_cheapest() -> None:
    quoted = [("S4", D("940")), ("S1", D("900")), ("S3", D("910")), ("S2", D("910"))]
    assert fig.default_ticks(quoted) == ["S1", "S2", "S3"]  # the tie of S2 and S3 goes to the earlier code
    assert fig.default_ticks([("S1", D("900"))]) == ["S1"]


def test_round_one_sends_each_supplier_one_message_with_every_item_at_its_last_price_paid(
    shop: Session,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    # Given the example RFQ and a plan inside the buyer's band
    _free_band(monkeypatch)
    rfq = _three_items(shop, outbox)

    # When the buyer sends Shree and Deccan their round 1 messages
    assert _ask_send(shop, rfq, "S1")["lines"] == [1, 2, 3]
    assert _ask_send(shop, rfq, "S3")["lines"] == [2, 3]  # Deccan did not quote copper
    emails.send_queued(shop)

    # Then each supplier got one counter-offer row and one mail; the asks are the last prices paid
    assert _asked(shop, rfq) == {
        (1, "S1"): {"1": "858.00", "2": "415.00", "3": "18.50"},
        (1, "S3"): {"2": "415.00", "3": "18.50"},
    }
    mails = [m for m in outbox.sent if "Counter-offer round 1" in m["subject"]]
    assert len(mails) == 2
    shree = next(m for m in mails if m["to"] == "s1@supplier.example")["body"]
    assert all(figure in shree for figure in ("₹858.00", "₹415.00", "₹18.50"))
    for secret in ("875.16", "423.30", "18.87", "900.90", "435.75", "19.43", "910", "19.20"):
        assert secret not in shree


def test_round_two_asks_the_targets_one_message_each_with_deccan_asked_about_two_items(
    shop: Session,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    _free_band(monkeypatch)
    rfq = _three_items(shop, outbox)
    for supplier in ("S1", "S2", "S3"):
        _ask_send(shop, rfq, supplier)
    _decline_all(shop, rfq)

    # When round 2, the final one, goes to each supplier
    for supplier in ("S1", "S2", "S3"):
        panel = _panel(shop, rfq, supplier)
        assert (panel["round"], panel["last_round"]) == (2, True)
        _ask_send(shop, rfq, supplier)

    # Then each gets the targets of the items it quoted, and no walk-away or other supplier appears
    assert {k: v for k, v in _asked(shop, rfq).items() if k[0] == 2} == {
        (2, "S1"): {"1": "875.16", "2": "423.30", "3": "18.87"},
        (2, "S2"): {"1": "875.16", "2": "423.30", "3": "18.87"},
        (2, "S3"): {"2": "423.30", "3": "18.87"},
    }


def test_the_final_message_names_each_item_with_its_own_ask_and_asks_for_the_best_and_final_offer(
    shop: Session,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    _free_band(monkeypatch)
    rfq = _three_items(shop, outbox)
    for supplier in ("S1", "S3"):
        _ask_send(shop, rfq, supplier)
    _decline_all(shop, rfq)

    shree = _panel(shop, rfq, "S1")["message"]
    deccan = _panel(shop, rfq, "S3")["message"]

    for name, price in (("Copper winding wire", "875.16"), ("Bearing 6205", "423.30"), ("Gasket set", "18.87")):
        assert name in shree and f"₹{price}" in shree
    assert "best and final" in shree.lower()
    assert "Copper" not in deccan and "875.16" not in deccan and "₹423.30" in deccan and "₹18.87" in deccan
    for message, others in ((shree, ("Bravo", "Charlie")), (deccan, ("Alpha", "Bravo"))):
        assert not any(w in message for w in ("900.90", "435.75", "19.43", *others))


@pytest.mark.parametrize(
    ("to", "leak"),
    [
        ("S1", "Deccan quoted ₹19.20 for the gaskets"),  # another supplier's price
        ("S1", "Pune is at ₹910.00 for the copper"),  # another supplier's price and short name
        ("S1", "our limit is ₹900.90 a kg"),  # the walk-away of copper
        ("S1", "we can go to ₹435.75 for the bearings"),  # the walk-away of bearings
        ("S1", "or even ₹19.43 for the gaskets"),  # the walk-away of gaskets
        ("S1", "Bravo Supplies quoted lower"),  # another supplier's name
        ("S3", "copper is ₹875.16 elsewhere"),  # the target of an item this message leaves out
        ("S3", "Alpha Traders is higher"),  # another supplier's name
    ],
)
def test_a_message_about_several_items_is_refused_when_it_gives_away_what_the_buyer_keeps_back(
    shop: Session,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,
    to: str,
    leak: str,  # noqa: F811
) -> None:
    _free_band(monkeypatch)
    rfq = _three_items(shop, outbox)
    for supplier in ("S1", "S3"):
        _ask_send(shop, rfq, supplier)
    _decline_all(shop, rfq)
    message = _panel(shop, rfq, to)["message"] + f"\n\n{leak}."

    with pytest.raises(ask.AskError, match="cannot go"):
        _ask_send(shop, rfq, to, message)
    shop.rollback()
    assert not [o for o in negotiations.history(shop, rfq, TODAY) if o["round"] == 2]


def test_the_targets_are_secret_in_round_one_even_for_the_items_in_the_message(
    shop: Session,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    _free_band(monkeypatch)
    rfq = _three_items(shop, outbox)
    for leak in ("₹875.16", "₹423.30", "₹18.87"):
        with pytest.raises(ask.AskError, match="cannot go"):
            _ask_send(shop, rfq, "S1", _panel(shop, rfq, "S1")["message"] + f"\n\nWe could do {leak}.")
        shop.rollback()


def test_a_supplier_with_one_item_gets_the_single_item_message_and_the_buyer_can_untick_the_rest(
    shop: Session,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    _free_band(monkeypatch)
    rfq = _three_items(shop, outbox)

    # When only the bearings are ticked for Shree
    one = _panel(shop, rfq, "S1", lines=[2])
    assert [(i["line"], i["ticked"]) for i in one["items"]] == [(1, False), (2, True), (3, False)]
    assert "Bearing 6205" in one["message"] and "Copper" not in one["message"] and "Gasket" not in one["message"]
    assert "₹415.00" in one["message"]
    # and three are ticked for Shree otherwise
    assert [i["ticked"] for i in _panel(shop, rfq, "S1")["items"]] == [True, True, True]

    # Then only that item goes
    assert _ask_send(shop, rfq, "S1", lines=[2])["lines"] == [2]
    assert _asked(shop, rfq) == {(1, "S1"): {"2": "415.00"}}


def test_the_ask_of_one_item_may_be_lowered_but_never_raised_above_the_round_ask(
    shop: Session,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    _free_band(monkeypatch)
    rfq = _three_items(shop, outbox)
    with pytest.raises(ask.AskError, match="858.00 or less"):
        _panel(shop, rfq, "S1", prices={1: D("858.01")})
    shop.rollback()
    panel = _panel(shop, rfq, "S1", prices={1: D("850.00")})
    assert "₹850.00" in panel["message"] and "₹415.00" in panel["message"]


def test_an_item_the_supplier_did_not_quote_or_that_is_already_inside_its_target_is_left_out_of_the_defaults(
    shop: Session,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    _free_band(monkeypatch)
    rfq = _three_items(shop, outbox)
    assert [i["line"] for i in _panel(shop, rfq, "S3")["items"]] == [2, 3]
    with pytest.raises(ask.AskError, match="no quote that can be awarded"):
        _panel(shop, rfq, "S3", lines=[1])
    shop.rollback()


def test_each_item_over_the_buyers_band_needs_the_managers_approval_before_the_message_goes(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given every order of the shop's `po` rows goes to the procurement head, so each item needs the Manager's approval
    rfq = _three_items(shop, outbox)
    assert ask.needs_manager(shop, D("180000"), TODAY) is True
    panel = _panel(shop, rfq, "S1")
    assert panel["approval"]["needed"] and panel["approval"]["state"] == "none"
    assert [i["approval"]["needed"] for i in panel["items"]] == [True, True, True]

    # When the buyer sends without it, then asks for it once per item that needs it
    with pytest.raises(
        ask.AskError,
        match="Manager has to approve the target and the walk-away of Copper winding wire, Bearing 6205, Gasket set",
    ):
        _ask_send(shop, rfq, "S1")
    shop.rollback()
    state = ask.ask_approval(
        shop, shop.info["slug"], rfq, ask.AskRequest(line=1, supplier="S1"), sod.user(_sender(shop)), TODAY
    )
    assert state["state"] == "pending"
    assert shop.execute(text("select count(*) from proposal where action = 'rfq.negotiation_plan'")).scalar_one() == 3


def test_the_multi_item_template_asks_each_price_the_date_and_the_best_and_final_offer() -> None:
    facts = round_words.RoundFacts(
        "Alpha Traders", "Bengaluru plant", date(2026, 11, 13),
        [round_words.Ask("Copper", D("200"), "NOS", D("875.16")), round_words.Ask("Gasket", D("500"), "NOS", D("18.87"))],
        final=True, buyer="A Buyer", company="Apex",
    )  # fmt: skip
    message = round_words.template(facts)
    assert round_words.problems(message, facts) == []
    assert round_words.problems(message.replace("18.87", "18.88"), facts)  # an ask is missing
    assert round_words.problems(message.replace("Gasket", "Washer"), facts)  # an item is not named
    assert round_words.problems(message.replace("best and final", "final"), facts)


# ---- an item never bought here --------------------------------------------------------------------------------------


def _single(shop: Session, outbox: Outbox, quoted: dict[str, str], partial: dict[str, int] | None = None) -> str:  # noqa: F811
    """One item, never bought here (no order history), with these quotes; `partial` quotes cover that quantity only (a
    cheaper part-quantity quote is what sets a target for an item never bought)."""
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "2000", None, "C1")])
    for supplier, price in quoted.items():
        no = _quote(shop, rfq, supplier, price)
        if supplier in (partial or {}):
            shop.execute(text("update quote_line set qty = :q where quote_no = :n"), {"q": partial[supplier], "n": no})
    shop.execute(text("update item set abc_class = 'A' where code = 'B'"))
    shop.execute(text("update ai_capability set enabled = false where code = 'sourcing'"))
    shop.commit()
    return rfq


def test_an_item_never_bought_with_no_target_either_asks_for_the_best_and_final_price_with_no_figure(
    shop: Session,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    # Given one quote, no last price paid, no market price and no other quote
    _free_band(monkeypatch)
    rfq = _single(shop, outbox, {"S1": "180"})
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    assert item["plan"] is None and item["can_draft"] and item["ask"] == {"kind": "best_final", "price": None}

    # When the buyer drafts and sends the ask
    panel = ask.panel(shop, rfq, ask.AskRequest(line=1, supplier="S1"), _sender(shop), TODAY)
    assert panel["ask"]["price"] is None and "best and final price" in panel["message"]
    assert "₹" not in panel["message"]
    request = ask.AskSend.model_validate(
        {"line": 1, "supplier": "S1", "reply_by": panel["ask"]["reply_by"], "message": panel["message"]}
    )
    ask.send(shop, shop.info["slug"], rfq, request, sod.user(_sender(shop)), NOW)
    shop.commit()
    emails.send_queued(shop)

    # Then the round holds the item with no figure, and the supplier can only answer with a price
    (offer,) = negotiations.history(shop, rfq, TODAY)
    assert offer["targets"] == {"1": None} and offer["final_round"] is False
    mail = next(m for m in outbox.sent if "Counter-offer round 1" in m["subject"])
    assert "best and final price" in mail["body"]
    contact = shop.execute(text("select id from supplier_contact where supplier_code = 'S1'")).scalar_one()
    actor = sod.Actor("service", "supplier-portal:1")
    with pytest.raises(negotiations.NegotiationError, match="names no price to accept"):
        negotiations.respond(shop, rfq, "S1", offer["id"], negotiations.Answer(action="accept"), actor, NOW,
                             address="s1@supplier.example", contact=contact)  # fmt: skip
    shop.rollback()
    quote_no = negotiations.respond(
        shop, rfq, "S1", offer["id"], negotiations.Answer(action="revise", prices={1: D("170")}), actor, NOW,
        address="s1@supplier.example", contact=contact,
    )  # fmt: skip
    assert quote_no == f"{rfq}-S1-R2"


def _send_message(shop: Session, rfq: str, supplier: str, message: str, **changes: Any) -> dict[str, Any]:
    panel = _panel(shop, rfq, supplier)
    request = ask.AskSend.model_validate(
        {"line": 1, "supplier": supplier, "reply_by": panel["ask"]["reply_by"], "message": message, **changes}
    )
    done = ask.send(shop, shop.info["slug"], rfq, request, sod.user(_sender(shop)), NOW)
    shop.commit()
    return done


def test_an_item_never_bought_whose_target_is_another_suppliers_quote_asks_for_its_best_and_final_price_with_no_figure(
    shop: Session,
    outbox: Outbox,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given never bought, S1 at 180, S3 at 195 and S2 at 170 for 500 only: the target is S2's price
    _free_band(monkeypatch)
    rfq = _single(shop, outbox, {"S1": "180", "S2": "170", "S3": "195"}, {"S2": 500})
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    assert (item["plan"]["ask"], item["plan"]["target"], item["plan"]["target_basis"]) == (None, "170.00", "quote")
    assert item["ask"] == {"kind": "best_final", "price": None}  # a competitor's price is never sent

    # When S1 is asked in round 1 (not the last round)
    panel = ask.panel(shop, rfq, ask.AskRequest(line=1, supplier="S1"), _sender(shop), TODAY)
    assert (panel["round"], panel["last_round"], panel["ask"]["price"]) == (1, False, None)
    assert "170" not in panel["message"] and "best and final price" in panel["message"]
    assert panel["approval"]["needed"] is False  # no target or walk-away goes out, so there is nothing to approve
    _send_message(shop, rfq, "S1", panel["message"])

    # Then the round holds the item with no figure; S2's price is refused in any message
    (offer,) = negotiations.history(shop, rfq, TODAY)
    assert offer["targets"] == {"1": None} and offer["final_round"] is False
    with pytest.raises(ask.AskError, match="cannot go"):
        _send_message(shop, rfq, "S3", _panel(shop, rfq, "S3")["message"] + "\n\nSomeone is at ₹170.00.")
    shop.rollback()

    # and S1 is not asked this item again; the next supplier is
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    assert item["ask_supplier"] == "S3"
    with pytest.raises(ask.AskError, match="already asked for its best and final price"):
        ask.panel(shop, rfq, ask.AskRequest(line=1, supplier="S1", lines=[1]), _sender(shop), TODAY)
    shop.rollback()


def test_an_item_never_bought_reads_award_can_award_or_drop_after_its_one_ask_is_answered(
    shop: Session,
    outbox: Outbox,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _free_band(monkeypatch)
    rfq = _single(shop, outbox, {"S1": "180", "S2": "170", "S3": "195"}, {"S2": 500})
    _send_message(shop, rfq, "S1", _panel(shop, rfq, "S1")["message"])
    _decline_all(shop, rfq)  # S1 keeps 180: above the walk-away of 178.50
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    lane = next(x for x in item["lanes"] if x["supplier"] == "S1")
    assert lane["outcome"]["kind"] == "drop"


def test_a_target_from_our_own_references_is_the_figure_of_a_best_and_final_ask_and_a_quote_is_not() -> None:
    def plan(kind: str, ask: str | None) -> fig.Plan:
        ref = fig.Reference(kind, D("170"), None, "x")
        return fig.Plan(D(ask) if ask else None, D("170.00"), D("178.50"), D("180.00"), ref)

    cases = [
        # (basis, last paid, final round) -> (figure, kind)
        ("market", None, False, ("170.00", "best_final")),  # never bought, a market benchmark: the figure is ours
        ("last_paid", None, False, ("170.00", "best_final")),
        ("quote", None, False, (None, "best_final")),  # never bought, a competitor's quote: no figure
        ("quote", "165.00", True, (None, "best_final")),  # the final round asks no figure either
        ("quote", "165.00", False, ("165.00", "last_paid")),  # round 1 asks the last price paid
        ("market", "165.00", True, ("170.00", "target")),
        ("last_paid", "165.00", True, ("170.00", "target")),
    ]
    for kind, ask_price, final, (figure, ask_kind) in cases:
        got = fig.round_ask(plan(kind, ask_price), final)
        assert (None if got.price is None else str(got.price), got.kind) == (figure, ask_kind), (kind, final)
        assert got.reveals_target is (got.price is not None and got.price == D("170.00"))
    assert fig.round_ask(None, False) == fig.RoundAsk(None, "best_final", False)


def test_the_picks_follow_the_target_basis_of_the_map_item() -> None:
    item = {
        "plan": {"ask": None, "target": "170.00", "walk_away": "178.50", "best": "180.00", "target_basis": "market"}
    }
    assert picks_of.round_ask(item, False).price == D("170.00")
    item["plan"]["target_basis"] = "quote"
    assert picks_of.round_ask(item, False).price is None


def test_an_ask_is_refused_whatever_its_origin_when_it_equals_a_figure_the_buyer_keeps_back_and_a_paisa_off_passes() -> (
    None
):
    secrets = leaks.Secrets(amounts={D("860.00"), D("172000.00")})
    base = {"supplier_name": "Alpha Traders", "location": "Plant", "reply_by": date(2026, 11, 13), "secrets": secrets}

    def facts(price: str) -> round_words.RoundFacts:
        return round_words.RoundFacts(asks=[round_words.Ask("Copper", D("200"), "NOS", D(price))], final=True, **base)

    # a price equal to another supplier's quote is refused, a last price paid that happens to equal it included
    message = round_words.template(facts("860.00"))
    assert any("price" in x for x in round_words.problems(message, facts("860.00")))
    # and one paisa either side is not that figure
    for price in ("859.99", "860.01"):
        assert round_words.problems(round_words.template(facts(price)), facts(price)) == []


def test_a_never_bought_item_whose_lead_is_inside_its_target_still_asks_once_for_the_best_and_final_price(
    shop: Session,
    outbox: Outbox,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given quotes of 100 and 110 for an item never bought: the target is 110 and the lead is inside it
    _free_band(monkeypatch)
    rfq = _single(shop, outbox, {"S1": "100", "S2": "110"})
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    assert (item["plan"]["target"], item["above_target"], item["open"], item["can_draft"]) == (
        "110.00",
        False,
        True,
        True,
    )
    assert negotiation_map.build(shop, rfq, TODAY, can_send=True)["tiles"]["open_lines"] == []  # not above a target

    # When the lead is asked, then the other supplier is, each once
    _send_message(shop, rfq, "S1", _panel(shop, rfq, "S1")["message"])
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    assert item["ask_supplier"] == "S2"
    _send_message(shop, rfq, "S2", _panel(shop, rfq, "S2")["message"])

    # Then nobody is left to ask
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    assert item["ask_supplier"] is None and not item["can_draft"]


def test_in_a_mixed_rfq_the_item_never_bought_is_asked_at_its_target_in_round_one_and_the_rest_at_last_paid(
    shop: Session,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    # Given the gaskets were never bought here
    _free_band(monkeypatch)
    rfq = _three_items(shop, outbox, paid={"CU": "858.00", "BR": "415.00"})
    # Deccan's 19.20 for the gaskets covers 100 of the 500 only: it is what sets their target
    shop.execute(text("update quote_line set qty = 100 where rfq_line_no = 3 and quote_no like '%-S3-R1'"))
    shop.commit()

    # When Shree is asked in round 1
    panel = _panel(shop, rfq, "S1")
    kinds = {i["name"]: (i["kind"], i["price"]) for i in panel["items"] if i["ticked"]}
    assert kinds == {
        "Copper winding wire": ("last_paid", "858.00"),
        "Bearing 6205": ("last_paid", "415.00"),
        "Gasket set": ("best_final", None),  # the target is Deccan's part-quantity quote: no figure
    }
    assert "best and final" in panel["message"].lower() and "Gasket set" in panel["message"]
    _ask_send(shop, rfq, "S1")
    _decline_all(shop, rfq)

    # Then round 2 asks the targets of the two bought items only: the gaskets were asked once
    assert [i["line"] for i in _panel(shop, rfq, "S1")["items"] if i["ticked"]] == [1, 2]


# ---- delivery and payment terms in a revise -----------------------------------------------------------------------


def _reply(shop: Session, rfq: str, offer_id: int, **answer: Any) -> str | None:
    contact = shop.execute(text("select id from supplier_contact where supplier_code = 'S1'")).scalar_one()
    done = negotiations.respond(
        shop, rfq, "S1", offer_id, negotiations.Answer.model_validate(answer), sod.Actor("service", "supplier-portal:1"),
        NOW, address="s1@supplier.example", contact=contact,
    )  # fmt: skip
    shop.commit()
    return done


def _decide(shop: Session, rfq: str, offer_id: int, decision: str, note: str = "") -> str | None:
    done = negotiation_review.decide(shop, rfq, offer_id, decision, note, sod.user(_sender(shop)), NOW)  # type: ignore[arg-type]
    shop.commit()
    return done


def _quote_count(shop: Session, rfq: str) -> int:
    return int(shop.execute(text("select count(*) from quote where rfq_no = :n"), {"n": rfq}).scalar_one())


def test_a_revise_that_changes_delivery_or_payment_days_is_held_and_nothing_enters_the_comparison(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given a counter-offer on a quote of 200.00 with delivery in 5 days and no payment term
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)

    # When the supplier revises its price and asks for 21 days delivery and 45 days payment
    assert _reply(shop, rfq, offer["id"], action="revise", prices={1: "170"}, delivery_days=21, payment_days=45) is None

    # Then no quote revision exists, the round is waiting for the buyer, and no new round can start
    assert _quote_count(shop, rfq) == 1
    (row,) = negotiations.history(shop, rfq, TODAY)
    assert row["status"] == "review" and row["response_quote_no"] is None
    assert (row["proposed_terms"]["delivery_days"], row["proposed_terms"]["payment_days"]) == (21, 45)
    assert row["proposed_terms"]["payment_code"] == "NET45" and row["proposed_terms"]["was_delivery_days"] == [5]
    assert negotiation_review.terms_words(row["proposed_terms"]) == "delivery 21 days (was 5), payment 45 days"
    assert negotiations.pending(shop, rfq, TODAY) is True
    held = shop.execute(
        text("select after from audit_event where entity_id = :n and action = 'rfq.counter_offer.revise'"), {"n": rfq}
    ).scalar_one()
    assert held["held_for_buyer"] is True


def test_the_buyer_accepts_the_terms_and_the_revision_enters_with_the_price_the_delivery_and_the_payment_term(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    _reply(shop, rfq, offer["id"], action="revise", prices={1: "170"}, delivery_days=21, payment_days=45)

    quote_no = _decide(shop, rfq, offer["id"], "accept", "Fine for this order")

    assert quote_no == f"{rfq}-S1-R2"
    assert shop.execute(text("select unit_price, delivery_days from quote_line where quote_no = :q"), {"q": quote_no}).one() == (
        D("170.00"), 21,
    )  # fmt: skip
    assert shop.execute(text("select payment_terms_code, channel from quote where no = :q"), {"q": quote_no}).one() == (
        "NET45", "entered",
    )  # fmt: skip
    (row,) = negotiations.history(shop, rfq, TODAY)
    assert (row["status"], row["terms_decision"], row["response_quote_no"]) == ("revise", "accepted", quote_no)
    assert negotiations.pending(shop, rfq, TODAY) is False
    actions = shop.execute(
        text("select action from audit_event where entity_id in (:n, :q) and (action like 'rfq.counter_offer.%' or action = 'quote.enter') order by id"),
        {"n": rfq, "q": quote_no},
    ).scalars().all()  # fmt: skip
    assert actions == [
        "rfq.counter_offer.send",
        "rfq.counter_offer.revise",
        "quote.enter",
        "rfq.counter_offer.terms_accept",
    ]


def test_the_buyer_rejects_the_terms_and_the_suppliers_last_quote_stands_with_its_prices(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    _reply(shop, rfq, offer["id"], action="revise", prices={1: "170"}, delivery_days=21)

    assert _decide(shop, rfq, offer["id"], "reject", "Too late for us") is None

    assert _quote_count(shop, rfq) == 1
    (row,) = negotiations.history(shop, rfq, TODAY)
    assert (row["status"], row["terms_decision"]) == ("rejected", "rejected")
    assert negotiations.pending(shop, rfq, TODAY) is False  # the buyer may open the next round
    with pytest.raises(negotiations.NegotiationError, match="already rejected"):
        _decide(shop, rfq, offer["id"], "accept")
    shop.rollback()


def test_a_revise_that_asks_for_the_terms_it_already_has_enters_at_once_as_a_price_change(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    # delivery 5 days is what the quote says: only the price changes
    assert _reply(shop, rfq, offer["id"], action="revise", prices={1: "170"}, delivery_days=5) == f"{rfq}-S1-R2"
    (row,) = negotiations.history(shop, rfq, TODAY)
    assert row["status"] == "revise" and row["proposed_terms"] is None


def test_payment_days_that_match_no_company_term_are_refused_and_terms_do_not_go_with_an_accept(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    with pytest.raises(negotiations.NegotiationError, match="No payment term of 17 days"):
        _reply(shop, rfq, offer["id"], action="revise", prices={1: "170"}, payment_days=17)
    shop.rollback()
    with pytest.raises(negotiations.NegotiationError, match="go with revised prices"):
        _reply(shop, rfq, offer["id"], action="accept", delivery_days=21)
    shop.rollback()
    assert _quote_count(shop, rfq) == 1


@pytest.mark.parametrize(("delivery", "ok"), [(0, True), (999, True), (1000, False), (-1, False)])
def test_delivery_days_have_the_bounds_of_a_quote(delivery: int, ok: bool) -> None:
    if ok:
        assert negotiations.Answer(action="revise", delivery_days=delivery).delivery_days == delivery
    else:
        with pytest.raises(ValueError):
            negotiations.Answer(action="revise", delivery_days=delivery)


def test_an_emailed_revise_carries_terms_only_in_the_strict_form() -> None:
    got = negotiations.email_answer("Revise 1=170, 2=95.50 delivery 21 days payment 45 days\nRegards")
    assert (got.action, got.prices, got.delivery_days, got.payment_days) == (
        "revise",
        {1: D("170"), 2: D("95.50")},
        21,
        45,
    )
    assert negotiations.email_answer("revise 1=170 payment 30 days").payment_days == 30
    assert negotiations.email_answer("Revise 1=170").delivery_days is None
    for bad in (
        "Revise 1=170 delivery soon",
        "Revise 1=170 delivery 21",
        "Revise 1=170 payment 45 days delivery 21 days",
    ):
        with pytest.raises(negotiations.NegotiationError):
            negotiations.email_answer(bad)


def test_only_a_buyer_who_may_send_rfqs_decides_on_terms_and_only_while_terms_are_held(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    with pytest.raises(negotiations.NegotiationError, match="no change of terms"):
        _decide(shop, rfq, offer["id"], "accept")
    shop.rollback()
    _reply(shop, rfq, offer["id"], action="revise", prices={1: "170"}, delivery_days=21)
    keeper = shop.execute(text("select user_id from user_profile where role = 'Requester' limit 1")).scalar()
    with pytest.raises(permissions.Refused):
        negotiation_review.decide(shop, rfq, offer["id"], "accept", "", sod.user(int(keeper or 0)), NOW)
    shop.rollback()
    with pytest.raises(negotiations.NegotiationError, match="must decide"):
        negotiation_review.decide(shop, rfq, offer["id"], "accept", "", sod.Actor("service", "agent"), NOW)
    shop.rollback()


def test_a_late_reply_the_buyer_records_with_new_terms_enters_with_them_as_the_buyers_own_entry(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq, final_round=True)
    reply = negotiations.Answer(action="revise", prices={1: D("170")}, delivery_days=14, payment_days=30)
    quote_no = negotiations.record_late(
        shop, rfq, offer["id"], reply, negotiations.BuyerEntry("phone", "agreed"), sod.user(_sender(shop)), NEXT_DAY
    )  # fmt: skip
    shop.commit()
    assert (
        shop.execute(text("select delivery_days from quote_line where quote_no = :q"), {"q": quote_no}).scalar_one()
        == 14
    )
    assert (
        shop.execute(text("select payment_terms_code from quote where no = :q"), {"q": quote_no}).scalar_one()
        == "NET30"
    )


def test_the_api_lets_the_buyer_decide_on_held_terms_and_record_a_late_reply_and_nobody_else(
    shop: Session,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    from test_orders import PASSWORD  # noqa: PLC0415

    from p2p.platform import users  # noqa: PLC0415

    slug = shop.info["slug"]
    buyer = _headers(slug, _sender(shop), "Buyer")
    rfq = _opening_quote(shop, outbox)
    held = _send(shop, rfq)
    _reply(shop, rfq, held["id"], action="revise", prices={1: "170"}, delivery_days=21)

    keeper = users.create_user(slug, f"k{shop.info['sfx']}@x.example", PASSWORD, "Keeper", "Requester")
    path = f"/api/rfqs/{rfq}/negotiation/offers/{held['id']}/terms"
    assert (
        client.post(path, json={"decision": "accept"}, headers=_headers(slug, keeper, "Requester")).status_code == 403
    )
    done = client.post(path, json={"decision": "accept", "note": "ok"}, headers=buyer)
    assert (done.status_code, done.json()["quote_no"]) == (200, f"{rfq}-S1-R2")
    assert client.post(path, json={"decision": "reject"}, headers=buyer).status_code == 409  # already decided
    read = client.get(f"/api/rfqs/{rfq}/negotiation", headers=buyer).json()
    (row,) = read["rounds"]["rows"]
    assert row["terms"]["decision"] == "accepted" and "delivery 21 days" in row["terms"]["words"]
    assert row["can_decide"] is False and row["can_record_late"] is False


def test_the_supplier_is_emailed_when_the_buyer_rejects_its_held_terms(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given a supplier's revise with changed delivery terms, held for the buyer, and a second one on another offer
    slug = shop.info["slug"]
    buyer = _headers(slug, _sender(shop), "Buyer")
    rfq = _opening_quote(shop, outbox)
    held = _send(shop, rfq)
    _reply(shop, rfq, held["id"], action="revise", prices={1: "170"}, delivery_days=21)
    path = f"/api/rfqs/{rfq}/negotiation/offers/{held['id']}/terms"
    before = len(outbox.sent)

    # When the buyer rejects the change
    done = client.post(path, json={"decision": "reject", "note": "Our plant needs it in 14 days"}, headers=buyer)

    # Then the supplier's registered address is told, in plain words, and not the buyer's private note
    assert done.status_code == 200
    (told,) = outbox.sent[before:]
    assert (
        told["to"]
        == shop.execute(
            text("select email from rfq_supplier where rfq_no = :n and supplier_code = 'S1'"), {"n": rfq}
        ).scalar_one()
    )
    assert rfq in told["subject"] and "cannot accept" in told["body"] and "delivery 21 days" in told["body"]
    assert "plant needs it" not in told["body"]
    assert told["subject"].startswith("[Counter-offer round 1]")


def test_the_supplier_is_emailed_when_the_buyer_accepts_its_held_terms(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    slug = shop.info["slug"]
    buyer = _headers(slug, _sender(shop), "Buyer")
    rfq = _opening_quote(shop, outbox)
    held = _send(shop, rfq)
    _reply(shop, rfq, held["id"], action="revise", prices={1: "170"}, delivery_days=21)
    before = len(outbox.sent)

    done = client.post(
        f"/api/rfqs/{rfq}/negotiation/offers/{held['id']}/terms",
        json={"decision": "accept", "note": "ok"},
        headers=buyer,
    )

    assert done.status_code == 200
    (told,) = outbox.sent[before:]
    assert "were accepted" in told["subject"] and f"{rfq}-S1-R2" in told["body"] and "delivery 21 days" in told["body"]


def test_the_api_records_a_reply_and_the_tab_offers_it_before_and_after_the_deadline(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    slug = shop.info["slug"]
    buyer = _headers(slug, _sender(shop), "Buyer")
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq, final_round=True)
    rows = client.get(f"/api/rfqs/{rfq}/negotiation", headers=buyer).json()["rounds"]["rows"]
    assert [r["can_record_late"] for r in rows] == [True]  # the buyer may key it in before the deadline too
    shop.execute(
        text("update rfq_counter_offer set reply_by = :d where id = :i"),
        {"d": TODAY - timedelta(days=1), "i": offer["id"]},
    )
    shop.commit()
    rows = client.get(f"/api/rfqs/{rfq}/negotiation", headers=buyer).json()["rounds"]["rows"]
    assert [r["can_record_late"] for r in rows] == [True]
    done = client.post(
        f"/api/rfqs/{rfq}/negotiation/offers/{offer['id']}/late-reply",
        json={"action": "revise", "prices": {"1": "170"}, "how": "phone", "note": "rang"}, headers=buyer,
    )  # fmt: skip
    assert (done.status_code, done.json()["quote_no"]) == (200, f"{rfq}-S1-R2")


# ---- a target that is another supplier's quote is never sent --------------------------------------------------------


def test_the_final_round_names_no_figure_for_an_item_whose_target_is_a_competitors_part_quantity_quote(
    shop: Session,
    outbox: Outbox,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given Deccan quoted copper at 860.00 for 50 kg of the 200: below Shree's last paid plus 2%, so it sets the target
    _free_band(monkeypatch)
    quoted = {**FIRST, "S3": {1: "860", 2: "436", 3: "19.20"}}
    rfq = _three_items(shop, outbox, quoted)
    shop.execute(text("update quote_line set qty = 50 where rfq_line_no = 1 and quote_no like '%-S3-R1'"))
    shop.commit()
    items = {i["line"]: i for i in negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]}
    assert (items[1]["plan"]["target"], items[1]["plan"]["target_basis"]) == ("860.00", "quote")
    for supplier in ("S1", "S2"):
        _ask_send(shop, rfq, supplier)
    _decline_all(shop, rfq)

    # When Shree gets the final round
    panel = _panel(shop, rfq, "S1")
    asks = {i["line"]: (i["kind"], i["price"]) for i in panel["items"] if i["ticked"]}

    # Then copper asks for the best and final price with no figure, the other items ask their targets
    assert asks == {1: ("best_final", None), 2: ("target", "423.30"), 3: ("target", "18.87")}
    assert "860" not in panel["message"] and "423.30" in panel["message"]
    with pytest.raises(ask.AskError, match="cannot go"):
        _ask_send(shop, rfq, "S1", panel["message"] + "\n\nSomeone offered ₹860.00.")
    shop.rollback()


# ---- the net basis: after discount, without freight or packing ----------------------------------------------------------


def test_every_figure_of_the_tab_is_a_net_price_without_the_freight_and_packing_of_the_quote(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given item B last paid 150.00; S1 quotes 200 less 10% with 5,000 freight, S2 190 with 20,000 freight and packing
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "2000", None, "C1")])
    _history(shop, "150.00", date(2026, 10, 1))
    _quote(shop, rfq, "S1", "200", discount="10", freight="5000")
    _quote(shop, rfq, "S2", "190", freight="15000", packing="5000")
    shop.execute(text("update item set abc_class = 'A' where code = 'B'"))
    shop.commit()

    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]

    # Then S1's net is 180.00 (landed it would be 182.50) and the lead; S2's is 190.00 (landed 200.00)
    lanes = {lane["supplier"]: lane for lane in item["lanes"]}
    assert (lanes["S1"]["now"], lanes["S2"]["now"]) == ("180.00", "190.00")
    assert item["plan"]["best"] == "180.00" and item["plan"]["above_pct"] == "17.6"  # (180 - 153) / 153
    assert (lanes["S2"]["gap"]["gap"], lanes["S2"]["gap"]["value"]) == ("37.00", "74000.00")  # 190.00 - 153.00, x 2000
    assert lanes["S1"]["is_ask"] and not lanes["S2"]["is_ask"]


def test_the_net_price_a_unit_is_the_value_over_the_quantity_to_the_paisa() -> None:
    assert fig.net_unit(D("1000.00"), D(3)) == D("333.33")
    assert fig.net_unit(D("185400.00"), D(200)) == D("927.00")


def test_the_leader_is_the_lowest_net_price_even_when_its_freight_makes_it_the_dearer_order(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "2000", None, "C1")])
    _history(shop, "150.00", date(2026, 10, 1))
    _quote(shop, rfq, "S1", "190")
    _quote(shop, rfq, "S2", "185", freight="40000")  # landed 205.00
    shop.execute(text("update item set abc_class = 'A' where code = 'B'"))
    shop.commit()
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    assert [lane["supplier"] for lane in item["lanes"]] == ["S2", "S1"] and item["plan"]["best"] == "185.00"


# ---- the round's wording: asks are net prices, freight stays as quoted --------------------------------------------------


def test_a_message_defaults_to_freight_as_quoted_shown_separately_for_one_item_and_for_several(
    shop: Session,
    outbox: Outbox,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _free_band(monkeypatch)
    rfq = _three_items(shop, outbox)
    many = _panel(shop, rfq, "S1")
    one = _panel(shop, rfq, "S1", lines=[2])
    for panel in (many, one):
        assert panel["ask"]["freight"] == "extra"
        assert "freight and packing as quoted, shown separately" in panel["message"]
        assert "freight and packing included" not in panel["message"]
    assert "freight and packing included" in _panel(shop, rfq, "S1", freight="included")["message"]


# ---- the message about one item holds no competitor's price either ---------------------------------------------------


def _bearing_world(shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch, s2: str = "400") -> str:  # noqa: F811
    """Three items; the bearings (item 2, last paid 415.00, 100 wanted) are quoted by S1 at 445 and S3 at 436, and by S2
    at `s2` for 50 only: that part-quantity quote is the target of the item and stays above no offer that can be
    awarded, so the item is open and S1 can be asked."""
    _free_band(monkeypatch)
    quoted = {"S1": {1: "900", 2: "445", 3: "20"}, "S2": {1: "910", 2: s2, 3: "22"}, "S3": {2: "436", 3: "19.20"}}
    rfq = _three_items(shop, outbox, quoted)
    shop.execute(
        text("update quote_line set qty = 50 where rfq_line_no = 2 and quote_no in "
             "(select no from quote where rfq_no = :n and supplier_code = 'S2')"),
        {"n": rfq},
    )  # fmt: skip
    shop.commit()
    return rfq


def _one_item_request(price: str | None = None) -> ask.AskRequest:
    """The single-item message to S1 about the bearings, at a price the buyer types (or the round's ask)."""
    return ask.AskRequest(line=2, lines=[2], supplier="S1", prices={2: D(price)} if price else {})


def _one_item_message(shop: Session, rfq: str, price: str | None = None) -> str:
    return str(ask.panel(shop, rfq, _one_item_request(price), _sender(shop), TODAY)["message"])


def _try_send(shop: Session, rfq: str, message: str, price: str | None = None) -> dict[str, Any]:
    panel = ask.panel(shop, rfq, _one_item_request(price), _sender(shop), TODAY)
    request = ask.AskSend.model_validate(
        {**_one_item_request(price).model_dump(), "message": message, "reply_by": panel["ask"]["reply_by"]}
    )
    done = ask.send(shop, shop.info["slug"], rfq, request, sod.user(_sender(shop)), NOW)
    shop.commit()
    return done


def test_a_single_item_message_at_a_price_the_buyer_types_equal_to_another_suppliers_quote_is_refused_at_the_check_and_at_send(
    shop: Session,
    outbox: Outbox,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given S2 quoted the bearings at 400.00 and the buyer types 400.00 as the ask to S1
    rfq = _bearing_world(shop, outbox, monkeypatch)
    message = _one_item_message(shop, rfq, "400.00")
    assert "₹400.00" in message
    items, _, final, picks = ask._picks(shop, rfq, _one_item_request("400.00"), TODAY)
    reply_by = date.fromisoformat(
        ask.panel(shop, rfq, _one_item_request("400.00"), _sender(shop), TODAY)["ask"]["reply_by"]
    )
    facts = ask._single_facts(shop, rfq, picks[0], _one_item_request("400.00"), reply_by, "", final, items)

    # When the message is checked, the price is a leak
    assert words.problems(message, facts) == ["a price the buyer keeps back"]

    # and Send refuses it with the usual words, and nothing is sent
    with pytest.raises(ask.AskError, match="The message cannot go: it holds a price the buyer keeps back") as refused:
        _try_send(shop, rfq, message, "400.00")
    assert refused.value.status == 422
    shop.rollback()
    assert not negotiations.history(shop, rfq, TODAY)


def test_the_same_price_one_paisa_off_another_suppliers_quote_goes(
    shop: Session,
    outbox: Outbox,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rfq = _bearing_world(shop, outbox, monkeypatch)
    assert "₹399.99" in _one_item_message(shop, rfq, "399.99")
    message = _one_item_message(shop, rfq, "400.01")
    assert _try_send(shop, rfq, message, "400.01")["lines"] == [2]
    assert _asked(shop, rfq) == {(1, "S1"): {"2": "400.01"}}


def test_a_last_price_paid_that_equals_another_suppliers_quote_by_coincidence_is_refused_and_a_paisa_less_goes(
    shop: Session,
    outbox: Outbox,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given S2 quoted the bearings at 415.00 (for 50), which is also the last price paid
    rfq = _bearing_world(shop, outbox, monkeypatch, s2="415")

    # When the buyer asks S1 for the bearings at the round's ask (the last price paid)
    message = _one_item_message(shop, rfq)
    assert "₹415.00" in message

    # Then it is refused (it would tell S1 what S2 quoted); the buyer changes it by a paisa
    with pytest.raises(ask.AskError, match="it holds a price the buyer keeps back"):
        _try_send(shop, rfq, message)
    shop.rollback()
    assert _try_send(shop, rfq, _one_item_message(shop, rfq, "414.99"), "414.99")["lines"] == [2]


# ---- the dates the Negotiation tab shows ------------------------------------------------------------------------


def test_a_round_sent_and_answered_after_midnight_ist_shows_the_ist_day_not_the_utc_day(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given a round sent at 00:40 IST (19:10 UTC the day before) and answered at 00:50 IST
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    sent = datetime.combine(TODAY, time(0, 40), IST)
    shop.execute(
        text("update rfq_counter_offer set sent_at = :s, responded_at = :r, response = 'decline' where id = :i"),
        {"s": sent, "r": sent + timedelta(minutes=10), "i": offer["id"]},
    )
    shop.commit()

    # When the tab is read
    (row,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["rounds"]["rows"]

    # Then both dates are the IST day
    day = f"{TODAY.day} {TODAY:%b}"
    assert (row["sent"], row["answered"]) == (day, day)


# ---- a supplier raises its price in a round --------------------------------------------------------------------------


def _limits(shop: Session, rfq: str) -> tuple[Any, Any]:
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    return item["plan"]["target"], item["plan"]["walk_away"]


def test_a_higher_price_in_a_round_is_held_for_the_buyer_and_the_earlier_quote_and_the_limits_stand(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given Shree at 200.00 and Pune at 210.00, so the target is 210.00, Pune's quote, and the walk-away follows it
    rfq = _opening_quote(shop, outbox)
    _quote(shop, rfq, "S2", "210")
    shop.commit()
    draft = negotiations.CounterOffer.model_validate({"suppliers": ["S2"], "targets": {1: "205"}, "reply_by": TODAY})
    negotiations.send(shop, shop.info["slug"], rfq, draft, sod.user(_sender(shop)), NOW)
    shop.commit()
    offer = negotiations.history(shop, rfq, TODAY)[-1]
    before = _limits(shop, rfq)
    assert before[0] == "210.00"

    # When Pune answers the round with 230.00
    contact = shop.execute(text("select id from supplier_contact where supplier_code = 'S2'")).scalar_one()
    got = negotiations.respond(
        shop, rfq, "S2", offer["id"], negotiations.Answer(action="revise", prices={1: D("230")}),
        sod.Actor("service", "supplier-portal:2"), NOW, address="s2@supplier.example", contact=contact,
    )  # fmt: skip
    shop.commit()

    # Then no revision exists, 210.00 is still its quote, and the target and walk-away have not moved
    assert got is None and _quote_count(shop, rfq) == 2
    (row,) = negotiations.history(shop, rfq, TODAY)
    assert row["status"] == "review" and row["proposed_terms"]["rises"] == {"1": {"was": "210.0000", "now": "230.00"}}
    assert negotiation_review.terms_words(row["proposed_terms"]) == "price 230.00 (was 210.0000) on item 1"
    assert _limits(shop, rfq) == before
    assert negotiations.pending(shop, rfq, TODAY) is True

    # and only when the buyer accepts it, with a reason, does it replace the quote and the limits follow
    negotiation_review.decide(shop, rfq, offer["id"], "accept", "supply is tight", sod.user(_sender(shop)), NOW)
    shop.commit()
    assert _limits(shop, rfq)[0] == "230.00"


def test_the_buyer_accepts_a_higher_price_only_with_a_reason_and_then_it_replaces_the_quote(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    _reply(shop, rfq, offer["id"], action="revise", prices={1: "230"})

    with pytest.raises(negotiations.NegotiationError, match="Say why the higher price is accepted"):
        _decide(shop, rfq, offer["id"], "accept")
    shop.rollback()
    quote_no = _decide(shop, rfq, offer["id"], "accept", "Copper moved this week; still the best on offer")

    assert quote_no == f"{rfq}-S1-R2"
    assert shop.execute(
        text("select unit_price from quote_line where quote_no = :q"), {"q": quote_no}
    ).scalar_one() == D("230.00")
    reason = shop.execute(
        text("select reason from audit_event where entity_id = :n and action = 'rfq.counter_offer.terms_accept'"),
        {"n": rfq},
    ).scalar_one()
    assert reason == "Copper moved this week; still the best on offer"


def test_the_buyer_rejects_a_higher_price_and_the_earlier_quote_stays_the_standing_one(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    _reply(shop, rfq, offer["id"], action="revise", prices={1: "230"})

    assert _decide(shop, rfq, offer["id"], "reject") is None

    assert _quote_count(shop, rfq) == 1 and negotiations.pending(shop, rfq, TODAY) is False
    assert negotiations.base_quote(shop, rfq, "S1")["no"] == f"{rfq}-S1-R1"


def test_the_same_price_enters_at_once_and_is_not_a_rise(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq, final_round=True)
    assert _reply(shop, rfq, offer["id"], action="revise", prices={1: "200"}) == f"{rfq}-S1-R2"


def test_a_higher_price_the_buyer_types_in_needs_a_note_and_then_enters_at_once(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq, final_round=True)
    shop.execute(
        text("update rfq_counter_offer set reply_by = :d where id = :i"),
        {"d": TODAY - timedelta(days=1), "i": offer["id"]},
    )
    shop.commit()
    with pytest.raises(negotiations.NegotiationError, match="Say why the higher price is taken"):
        _record(shop, rfq, offer["id"], price="230", note="")
    shop.rollback()
    assert _record(shop, rfq, offer["id"], price="230", note="rang, copper went up") == f"{rfq}-S1-R2"


def _lane(shop: Session, rfq: str, supplier: str = "S1") -> dict[str, Any]:
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    return next(lane for lane in item["lanes"] if lane["supplier"] == supplier)


def test_each_lane_gives_its_price_after_each_round_sent_and_not_the_quote_revision_number(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given a quote that was revised once by email before any round (revision 2), then answered round 1 with 190.00
    rfq = _opening_quote(shop, outbox)
    _quote(shop, rfq, "S1", "195")
    shop.commit()
    first = _send(shop, rfq)
    _reply(shop, rfq, first["id"], action="revise", prices={1: "190"})
    second = _send(shop, rfq)

    # When round 2 is declined (the supplier keeps 190.00)
    _reply(shop, rfq, second["id"], action="decline")

    # Then round 1 reads 190.00 and round 2 reads 190.00, and the first quote is revision 1 (200.00)
    lane = _lane(shop, rfq)
    assert lane["by_round"] == {"1": "190.00", "2": "190.00"} and lane["first"] == "200.00" and lane["held"] is None


def test_a_higher_price_waiting_for_the_buyer_is_in_no_round_column_but_shown_as_held(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    _reply(shop, rfq, offer["id"], action="revise", prices={1: "230"})

    lane = _lane(shop, rfq)

    assert lane["by_round"] == {} and lane["held"] == {"round": 1, "price": "230.00"} and lane["now"] == "200.00"
    (row,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["rounds"]["rows"]
    assert row["answer"] == "Revised · higher price for you to decide" and row["terms"]["needs_reason"] is True
