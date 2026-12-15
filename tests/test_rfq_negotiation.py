"""Buyer and supplier scenarios for RFQ counter-offers."""

from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_negotiation_brief import _history
from test_orders import TODAY, _quote, _sent_rfq, shop  # noqa: F401 - fixture
from test_sourcing import Outbox, _request, _sender, _source, db, outbox  # noqa: F401 - fixtures
from test_supplier_portal import (  # noqa: F401 - fixture
    CONTACT,
    PATH,
    _login,
    portal_world,
)
from test_supplier_portal import (
    client as portal_client,
)

from p2p.formulas.calendar import IST
from p2p.orders import quotes
from p2p.platform import emails, reports, sod
from p2p.sourcing import negotiation_review, negotiations, notes, replies

D = Decimal
NOW = datetime.combine(TODAY, time(10), IST)


def _opening_quote(shop: Session, outbox: Outbox, *, price: str = "200") -> str:
    _, rfq = _sent_rfq(shop, outbox)
    _quote(shop, rfq, "S1", price)
    return rfq


def _send(shop: Session, rfq: str, **changes: Any) -> dict[str, Any]:
    draft = negotiations.CounterOffer.model_validate(
        {
            "suppliers": ["S1"],
            "targets": {1: "175.50"},
            "reply_by": TODAY,
            **changes,
        }
    )
    negotiations.send(shop, shop.info["slug"], rfq, draft, sod.user(_sender(shop)), NOW)
    shop.commit()
    return negotiations.history(shop, rfq, TODAY)[-1]


def _respond(
    shop: Session,
    rfq: str,
    offer_id: int,
    action: str,
    *,
    price: str | None = None,
    now: datetime = NOW,
) -> str | None:
    contact = shop.execute(text("select id from supplier_contact where supplier_code = 'S1'")).scalar_one()
    answer = negotiations.Answer(action=action, prices={1: D(price)} if price else {})
    result = negotiations.respond(
        shop,
        rfq,
        "S1",
        offer_id,
        answer,
        sod.Actor("service", "supplier-portal:1"),
        now,
        address="s1@supplier.example",
        contact=contact,
    )
    shop.commit()
    return result


def test_a_buyer_can_send_two_rounds_and_a_final_round_cannot_be_followed(
    shop: Session,
    outbox: Outbox,
) -> None:
    # Given a supplier who quoted on time
    rfq = _opening_quote(shop, outbox)

    # When the buyer completes both of the company's default rounds
    for number in (1, 2):
        offer = _send(shop, rfq)
        assert offer["round"] == number
        assert _respond(shop, rfq, offer["id"], "decline") is None

    # Then the limit is enforced and declining preserved the only quote
    with pytest.raises(negotiations.NegotiationError, match="final negotiation round"):
        _send(shop, rfq)
    shop.rollback()
    assert shop.execute(text("select count(*) from quote where rfq_no = :n"), {"n": rfq}).scalar_one() == 1

    request = _request(shop, "R-FINAL", [("B", "5", None, "C1")])
    (another,) = _source(shop, request).rfqs
    _quote(shop, another, "S1", "200")
    final = _send(shop, another, final_round=True)
    _respond(shop, another, final["id"], "decline")
    with pytest.raises(negotiations.NegotiationError, match="final negotiation round"):
        _send(shop, another)


def test_accepting_the_target_creates_one_revision_and_writes_an_audit_row_per_step(
    shop: Session,
    outbox: Outbox,
) -> None:
    # Given a sent counter-offer
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    emails.send_queued(shop)

    # When the supplier accepts the target
    quote_no = _respond(shop, rfq, offer["id"], "accept")

    # Then the revised price is exact and the RFQ and quote changes have audit rows
    assert quote_no == f"{rfq}-S1-R2"
    assert shop.execute(
        text("select unit_price, discount_pct from quote_line where quote_no = :q"),
        {"q": quote_no},
    ).one() == (D("175.50"), D(0))
    assert negotiations.history(shop, rfq, TODAY)[0]["response_prices"] == {"1": "175.50"}
    actions = (
        shop.execute(
            text(
                "select action from audit_event where entity_id in (:n, :q) and "
                "(action like 'rfq.counter_offer.%' or action = 'quote.enter') order by id"
            ),
            {"n": rfq, "q": quote_no},
        )
        .scalars()
        .all()
    )
    assert actions == ["rfq.counter_offer.send", "quote.enter", "rfq.counter_offer.accept"]
    mail = next(message for message in outbox.sent if "Counter-offer round" in message["subject"])
    assert mail["to"] == "s1@supplier.example"
    token = mail["body"].split("/counter-offer/", 1)[1].split()[0]
    assert negotiations.LINK.read(token) == [shop.info["slug"], "S1", rfq, offer["id"], TODAY.isoformat()]
    with pytest.raises(negotiations.NegotiationError, match="already has a response"):
        _respond(shop, rfq, offer["id"], "accept")


def test_a_revised_price_is_ranked_again_and_the_award_reports_savings_against_the_first_quote(
    shop: Session,
    outbox: Outbox,
) -> None:
    # Given the supplier's original quote ranks second
    rfq = _opening_quote(shop, outbox)
    _quote(shop, rfq, "S2", "185")
    assert quotes.comparison(shop, rfq, TODAY).lines[0].recommended == "S2"

    # When the supplier responds with a lower price
    offer = _send(shop, rfq)
    revised = _respond(shop, rfq, offer["id"], "revise", price="178.75")
    (line,) = quotes.comparison(shop, rfq, TODAY).lines

    # Then the revision now ranks first and its award records savings on the selected quantity
    assert line.recommended == "S1"
    assert line.offers[0].quote_no == revised
    quotes.award(shop, rfq, {1: "S1"}, sod.user(_sender(shop)), as_of=TODAY)
    assert shop.execute(
        text("select quote_no, first_quote_price, negotiation_saving from award where rfq_no = :n"),
        {"n": rfq},
    ).one() == (revised, D("200.00"), D("106.25"))
    result = reports._savings(shop, ["WH-BLR"], TODAY, TODAY)
    assert any(row["basis"] == "Negotiated vs. First Quote" and row["amount"] == D("106.25") for row in result)


def test_an_expired_counter_offer_is_refused_and_cannot_change_the_quote(shop: Session, outbox: Outbox) -> None:
    # Given a counter-offer that expired yesterday
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    later = NOW + timedelta(days=1)

    # When the supplier attempts to accept it
    with pytest.raises(negotiations.NegotiationError, match="expired"):
        _respond(shop, rfq, offer["id"], "accept", now=later)
    shop.rollback()

    # Then the previous price remains and the buyer sees an expired round
    assert negotiations.history(shop, rfq, later.date())[0]["status"] == "expired"
    assert quotes.comparison(shop, rfq, later.date()).lines[0].offers[0].net_price == D("200")


def test_targets_gaps_and_percentage_counter_offers_are_computed_from_quote_and_history(
    shop: Session,
    outbox: Outbox,
) -> None:
    # Given a quote at 180 before GST and a previous purchase at 149.97
    rfq = _opening_quote(shop, outbox, price="180")
    _history(shop, "149.97", TODAY - timedelta(days=2))
    (line,) = quotes.comparison(shop, rfq, TODAY).lines

    # When the buyer loads the card and sends a 10.25% reduction
    target = notes.negotiation_figures(shop, rfq, line, TODAY)
    offer = _send(shop, rfq, targets={}, percentage="10.25")

    # Then the figures use the code's paise arithmetic
    assert target is not None
    assert (target["target_basis"], target["target"], target["gap"], target["saving_at_target"]) == (
        "last_paid",
        "149.97",
        "30.03",
        "150.15",
    )
    assert offer["targets"] == {"1": "161.55"}


def test_a_counter_offer_can_be_answered_by_authenticated_email_without_a_model(
    shop: Session,
    outbox: Outbox,
) -> None:
    # Given an authenticated email from the invited supplier with the counter-offer round in its subject
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    shop.execute(
        text(
            "insert into email_message (direction, message_id, from_addr, subject, body_text, linked_type, "
            "linked_id, auth, received_on) values ('in', 'negotiation-reply@fixture.example', 's1@supplier.example', "
            "'Re: [Counter-offer round 1]', 'Revise 1=179.99', 'rfq', :n, '{\"verdict\":\"pass\"}', :d)"
        ),
        {"n": rfq, "d": TODAY},
    )
    shop.commit()
    message_id = shop.execute(
        text("select id from email_message where message_id = 'negotiation-reply@fixture.example'")
    ).scalar_one()

    # When the existing RFQ mail handler processes the reply
    replies.read_reply(shop, shop.info["slug"], message_id, None, as_of=TODAY)

    # Then a single revision records the supplier's exact price
    accepted = negotiations.history(shop, rfq, TODAY)[0]
    assert accepted["id"] == offer["id"]
    assert accepted["status"] == "revise" and accepted["response_prices"] == {"1": "179.99"}


def _emailed_answer(shop: Session, rfq: str, auth: str, body: str = "Revise 1=179.99") -> int:
    shop.execute(
        text(
            "insert into email_message (direction, message_id, from_addr, subject, body_text, linked_type, "
            "linked_id, auth, received_on) values ('in', :m, 's1@supplier.example', "
            "'Re: [Counter-offer round 1]', :b, 'rfq', :n, cast(:a as jsonb), :d)"
        ),
        {"m": f"reply-{auth}@fixture.example", "b": body, "n": rfq, "a": auth, "d": TODAY},
    )
    shop.commit()
    return int(
        shop.execute(
            text("select id from email_message where message_id = :m"), {"m": f"reply-{auth}@fixture.example"}
        ).scalar_one()
    )


def test_an_emailed_answer_from_a_sender_the_server_could_not_confirm_is_read_and_held_for_the_buyer(
    shop: Session,
    outbox: Outbox,
) -> None:
    # Given the mail server's setting is empty, so no mail is confirmed (as in the demo), and a registered supplier writes
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    mail = _emailed_answer(shop, rfq, "{}")

    # When the reply is read
    assert replies.read_reply(shop, shop.info["slug"], mail, None, as_of=TODAY) is None

    # Then the answer is read, but no quote revision exists until the buyer accepts it, and the buyer has a task
    (held,) = negotiations.history(shop, rfq, TODAY)
    assert held["id"] == offer["id"] and held["status"] == "review" and held["response_quote_no"] is None
    assert held["proposed_terms"]["unverified"] is True and held["proposed_terms"]["prices"] == {"1": "179.99"}
    assert shop.execute(text("select count(*) from quote where rfq_no = :n"), {"n": rfq}).scalar_one() == 1
    assert shop.execute(text("select count(*) from task where kind = 'quote_sender_check'")).scalar_one() == 1
    assert (
        negotiation_review.terms_words(held["proposed_terms"]) == "prices item 1 179.99 (email, sender not confirmed)"
    )
    quote_no = negotiation_review.decide(shop, rfq, offer["id"], "accept", "", sod.user(_sender(shop)), NOW)
    assert quote_no == f"{rfq}-S1-R2"


def _held_from_unconfirmed_email(
    shop: Session, outbox: Outbox
) -> tuple[str, dict[str, Any]]:
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    mail = _emailed_answer(shop, rfq, "{}")
    assert replies.read_reply(shop, shop.info["slug"], mail, None, as_of=TODAY) is None
    assert negotiations.history(shop, rfq, TODAY)[0]["status"] == "review"
    return rfq, offer


def _sender_tasks(shop: Session) -> list[str]:
    return [
        r[0]
        for r in shop.execute(
            text("select status from task where kind = 'quote_sender_check'")
        )
    ]


def test_a_portal_answer_replaces_an_answer_held_only_because_its_email_sender_was_not_confirmed(
    shop: Session, outbox: Outbox
) -> None:
    # Given an emailed answer from an unconfirmed sender, held for the buyer
    rfq, offer = _held_from_unconfirmed_email(shop, outbox)
    assert _sender_tasks(shop) == ["open"]

    # When the supplier answers on the portal
    quote_no = _respond(shop, rfq, offer["id"], "revise", price="170.00")

    # Then the portal answer is entered, the held one is set aside (audited) and the buyer's task ends
    assert quote_no == f"{rfq}-S1-R2"
    (done,) = negotiations.history(shop, rfq, TODAY)
    assert (
        done["status"] == "revise"
        and done["response_prices"] == {"1": "170.00"}
        and done["proposed_terms"] is None
    )
    assert _sender_tasks(shop) == ["done"]
    assert (
        shop.execute(
            text(
                "select count(*) from audit_event where action = 'rfq.counter_offer.unverified_answer_replaced'"
            )
        ).scalar_one()
        == 1
    )


def test_a_confirmed_email_replaces_an_answer_held_only_because_an_earlier_email_was_not_confirmed(
    shop: Session, outbox: Outbox
) -> None:
    # Given an emailed answer from an unconfirmed sender, held for the buyer
    rfq, _ = _held_from_unconfirmed_email(shop, outbox)

    # When the supplier's mail server confirms a second email
    mail = _emailed_answer(shop, rfq, '{"verdict": "pass"}', "Revise 1=170.00")
    assert replies.read_reply(shop, shop.info["slug"], mail, None, as_of=TODAY) is None

    # Then that answer is entered, the held one is set aside, and the buyer has no task left about it
    (done,) = negotiations.history(shop, rfq, TODAY)
    assert done["status"] == "revise" and done["response_prices"] == {"1": "170.00"} and done["proposed_terms"] is None
    assert _sender_tasks(shop) == ["done"]


def test_a_buyer_rejecting_an_answer_from_an_unconfirmed_sender_leaves_the_offer_open_for_the_supplier(
    shop: Session, outbox: Outbox
) -> None:
    rfq, offer = _held_from_unconfirmed_email(shop, outbox)

    assert (
        negotiation_review.decide(
            shop, rfq, offer["id"], "reject", "", sod.user(_sender(shop)), NOW
        )
        is None
    )
    shop.commit()

    (open_offer,) = negotiations.history(shop, rfq, TODAY)
    assert open_offer["status"] == "pending" and open_offer["proposed_terms"] is None
    assert _sender_tasks(shop) == ["done"]
    assert (
        shop.execute(
            text(
                "select count(*) from audit_event where action = 'rfq.counter_offer.terms_reject'"
            )
        ).scalar_one()
        == 1
    )
    assert (
        _respond(shop, rfq, offer["id"], "accept") == f"{rfq}-S1-R2"
    )  # the supplier's own answer still goes in


def test_a_price_rise_held_from_a_confirmed_sender_still_uses_up_the_answer(
    shop: Session, outbox: Outbox
) -> None:
    rfq = _opening_quote(shop, outbox)
    offer = _send(shop, rfq)
    assert (
        _respond(shop, rfq, offer["id"], "revise", price="250.00") is None
    )  # a rise: held for the buyer

    with pytest.raises(negotiations.NegotiationError, match="already has a response"):
        _respond(shop, rfq, offer["id"], "revise", price="170.00")


def test_an_emailed_answer_whose_sender_check_failed_is_still_refused(shop: Session, outbox: Outbox) -> None:
    rfq = _opening_quote(shop, outbox)
    _send(shop, rfq)
    mail = _emailed_answer(shop, rfq, '{"verdict": "fail", "failed": "dmarc"}')

    draft = replies.read_reply(shop, shop.info["slug"], mail, None, as_of=TODAY)

    assert draft is not None
    assert (
        shop.execute(text("select status from quote_draft where id = :i"), {"i": draft}).scalar_one() == "needs_person"
    )
    (offer,) = negotiations.history(shop, rfq, TODAY)
    assert offer["status"] == "pending"


def test_portal_counter_offers_are_isolated_by_supplier_and_tenant(portal_world: Any) -> None:  # noqa: F811
    # Given the same RFQ and supplier codes in two companies and a counter-offer sent to one of them
    make, clock, sent = portal_world
    apex, birch = make(), make("birch")
    rfq = "RFQ-SCOPE"
    for company in (apex, birch):
        session = company.db
        session.execute(
            text("insert into rfq (no, due_date, status, sent_at) values (:n, :d, 'sent', :at)"),
            {"n": rfq, "d": TODAY, "at": clock[0]},
        )
        session.execute(
            text(
                "insert into rfq_line (rfq_no, line_no, request_no, request_line_no, qty, description) "
                "values (:n, 1, 'REQ-SYNTH', 1, 5, 'Synthetic item')"
            ),
            {"n": rfq},
        )
        session.execute(
            text(
                "insert into rfq_supplier (rfq_no, supplier_code, email, invited_at) "
                "values (:n, 'A', :e, :at), (:n, 'B', :e, :at)"
            ),
            {"n": rfq, "e": CONTACT, "at": clock[0]},
        )
        session.commit()
    quotes.enter_quote(
        apex.db,
        rfq,
        quotes.QuoteInput("A", [quotes.QuoteLineInput(1, D("100"), D(0))]),
        sod.user(apex.buyer),
        now=clock[0],
        after_quote=False,
    )
    negotiations.send(
        apex.db,
        apex.slug,
        rfq,
        negotiations.CounterOffer(suppliers=["A"], targets={1: D("95")}, reply_by=TODAY),
        sod.user(apex.buyer),
        clock[0],
    )
    apex.db.commit()
    owner, other, external = _login(apex, sent), _login(apex, sent, "B"), _login(birch, sent)

    # When each supplier opens its RFQ and attempts to answer the buyer's counter-offer
    path = f"{PATH}/rfqs/{rfq}"
    (offer,) = portal_client.get(path, headers=owner).json()["counter_offers"]
    token = negotiations.LINK.sign([apex.slug, "A", rfq, offer["id"], TODAY.isoformat()])
    redirect = portal_client.get(f"{PATH}/counter-offer/{token}", follow_redirects=False)
    assert redirect.status_code == 303 and redirect.headers["location"].endswith(f"#/rfqs/{rfq}")
    assert portal_client.get(f"{PATH}/counter-offer/{token}x", follow_redirects=False).status_code == 404
    respond = f"{path}/counter-offers/{offer['id']}/respond"
    for headers in (other, external):
        assert portal_client.get(path, headers=headers).json()["counter_offers"] == []
        response = portal_client.post(respond, json={"action": "accept"}, headers={**headers, "Idempotency-Key": "x"})
        assert response.status_code == 404

    # Then only the invited supplier in the issuing company can accept it
    response = portal_client.post(respond, json={"action": "accept"}, headers={**owner, "Idempotency-Key": "x"})
    assert response.status_code == 200 and response.json()["quote_no"] == f"{rfq}-A-R2"
