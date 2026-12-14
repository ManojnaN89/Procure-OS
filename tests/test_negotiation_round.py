"""Negotiation rounds across items: the age of the last price paid, a reply that came late, one message a supplier with
every item asked of it, an item never bought, and terms a supplier changes in a round."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_negotiation_brief import _history
from test_orders import TODAY, _quote, _sent_rfq, shop  # noqa: F401 - fixture
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas import negotiation as fig
from p2p.sourcing import negotiation_map

D = Decimal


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
    shop: Session, outbox: Outbox, days: int, old: bool  # noqa: F811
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

from datetime import datetime, time  # noqa: E402
from typing import Any  # noqa: E402

from test_negotiation_tab import _manager  # noqa: E402, F401
from test_rfq_negotiation import NOW, _opening_quote, _respond, _send  # noqa: E402
from test_sourcing import _sender  # noqa: E402

from p2p.formulas.calendar import IST  # noqa: E402
from p2p.platform import permissions, sod  # noqa: E402
from p2p.sourcing import negotiations  # noqa: E402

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
    shop: Session, outbox: Outbox  # noqa: F811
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
    shop: Session, outbox: Outbox  # noqa: F811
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


def test_the_buyer_cannot_record_a_reply_while_the_supplier_can_still_answer(
    shop: Session, outbox: Outbox  # noqa: F811
) -> None:
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    with pytest.raises(negotiations.NegotiationError, match="can still answer until"):
        _record(shop, rfq, offer["id"], now=NOW)  # the reply-by day itself
    shop.rollback()


def test_a_late_reply_cannot_be_recorded_twice_after_a_newer_round_or_once_the_rfq_is_awarded(
    shop: Session, outbox: Outbox  # noqa: F811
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


def test_the_emailed_copy_waiting_as_a_reply_to_check_is_dealt_with_when_the_buyer_records_it(
    shop: Session, outbox: Outbox  # noqa: F811
) -> None:
    # Given the supplier's late email was stored as a draft for a person
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    shop.execute(
        text(
            "insert into quote_draft (rfq_no, supplier_code, email_id, status, problems) values "
            "(:n, 'S1', 9001, 'needs_person', cast(:p as jsonb))"
        ),
        {"n": rfq, "p": '["This counter-offer has expired. Ask the buyer to open another round."]'},
    )
    shop.commit()

    # When the buyer records the reply
    _record(shop, rfq, offer["id"])

    # Then the draft is dismissed with a note and an audit row
    assert shop.execute(text("select status, decision_note from quote_draft where email_id = 9001")).one()[0] == "dismissed"
    assert shop.execute(text("select count(*) from audit_event where action = 'quote_draft.dismiss'")).scalar_one() == 1
