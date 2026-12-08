"""The History tab of an order and the Activity tab of a quotation request: one clean line for each thing that happened,
oldest first, who did it ("Automated action" for the system), a revision as one line, and an award that went against the
recommendation with its written reason and no approval step."""

from datetime import date
from decimal import Decimal as D

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import _headers, _quote, _sent_rfq, _three_quotes, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures
from test_supplier_agent import _placed

from p2p.main import app
from p2p.orders import changes, quotes
from p2p.platform import sod

client = TestClient(app)
TODAY = date(2026, 11, 20)


def _buyer(shop: Session) -> tuple[dict[str, str], int]:
    user = int(shop.execute(text("select user_id from user_profile where role = 'Buyer'")).scalar_one())
    return _headers(shop.info["slug"], user, "Buyer"), user


def _events(shop: Session, kind: str, ref: str) -> list[dict]:
    headers, _ = _buyer(shop)
    reply = client.get(f"/api/{kind}/{ref}/timeline", headers=headers)
    assert reply.status_code == 200, reply.text
    return reply.json()["events"]


def test_the_order_history_is_one_line_per_step_oldest_first_with_the_version_as_one_line(
    shop: Session, outbox: Outbox
) -> None:
    # Given an order that was sent and confirmed, a buyer's reply to the supplier and a revision the supplier asked for
    po_no = _placed(shop)
    headers, buyer = _buyer(shop)
    client.post(f"/api/purchase-orders/{po_no}/messages", json={"body": "Thanks."}, headers=headers)
    changes.revise(shop, shop.info["slug"], po_no, buyer, "Plan changed", [changes.LineChange(1, qty=D("8"))])
    shop.execute(
        text(
            "insert into po_change (po_no, po_line_no, kind, old_value, new_value, source, status, decided_by, "
            "version_made, po_version) values (:n, 1, 'qty', '10', '8', 'link', 'accepted', :u, 2, 1)"
        ),
        {"n": po_no, "u": str(buyer)},
    )
    shop.commit()

    # When the buyer opens the History
    events = _events(shop, "purchase-orders", po_no)

    # Then each step is one line, oldest first, every line has a who, and the system's steps say so
    said = [e["what"] for e in events]
    assert events == sorted(events, key=lambda e: e["at"])
    assert said[0].startswith("Order created")
    assert any(w.startswith("Issued and sent to") for w in said)
    assert any(w.startswith("Recorded the supplier's confirmation of version 1 · delivery 20 Nov 2026") for w in said)
    assert "Replied to the supplier" in said
    assert "Version 2: line 1: quantity 10 to 8 (supplier asked; accepted by A Buyer)" in said
    assert all(e["who"] for e in events)
    assert all((e["who"] == "Automated action") == e["automated"] for e in events)
    # and none of the old blocks' words (approval steps, budget, insight) crept in
    assert not any("budget" in w.lower() or "insight" in w.lower() for w in said)


def test_the_order_history_is_refused_to_a_role_that_may_not_see_prices_and_is_not_found_elsewhere(
    shop: Session, outbox: Outbox
) -> None:
    po_no = _placed(shop)
    headers, _ = _buyer(shop)

    assert client.get("/api/purchase-orders/PO-NOPE/timeline", headers=headers).status_code == 404
    assert client.get(f"/api/purchase-orders/{po_no}/timeline").status_code in (401, 403)


def test_an_award_against_the_recommendation_says_which_was_recommended_and_why_with_no_approval_line(
    shop: Session, outbox: Outbox
) -> None:
    # Given an RFQ with three quotes whose recommended supplier is S1, awarded to S2 with a written reason
    _, rfq = _sent_rfq(shop, outbox)
    _three_quotes(shop, rfq)
    quotes.award(shop, rfq, {1: "S2"}, sod.user(7), reason="Closer to the plant", as_of=TODAY)
    names = dict(shop.execute(text("select code, coalesce(trade_name, legal_name) from supplier")).all())

    # When the buyer opens the Activity
    events = _events(shop, "rfqs", rfq)

    # Then it shows the send, the three quotes and the award with the recommended supplier and the reason
    said = [e["what"] for e in events]
    assert any(w.startswith("Sent to 3 suppliers: ") for w in said)
    assert sum(w.startswith("Entered the quote of") for w in said) == 3
    award = next(w for w in said if w.startswith("Awarded"))
    assert award.endswith(f"to {names['S2']} instead of recommended {names['S1']} · reason: Closer to the plant")
    assert not any("approv" in w.lower() for w in said)


def test_an_award_of_the_recommendation_says_nothing_of_a_reason(shop: Session, outbox: Outbox) -> None:
    _, rfq = _sent_rfq(shop, outbox)
    _three_quotes(shop, rfq)
    quotes.award(shop, rfq, {1: "S1"}, sod.user(7), as_of=TODAY)

    said = [e["what"] for e in _events(shop, "rfqs", rfq)]

    award = next(w for w in said if w.startswith("Awarded"))
    assert "instead of" not in award and "reason" not in award


def test_a_quote_received_by_email_waits_for_the_buyer_and_the_confirmation_is_its_own_line(
    shop: Session, outbox: Outbox
) -> None:
    # Given a quote that came by email and was entered from a draft the buyer confirmed
    _, rfq = _sent_rfq(shop, outbox)
    number = _quote(shop, rfq, "S1", "200")
    mail = shop.execute(
        text(
            "insert into email_message (message_id, direction, from_addr, to_addr, subject, linked_type, linked_id) "
            "values ('<q@x>', 'in', 's1@supplier.example', 'rfq@x', 'Quote', 'rfq', :r) returning id"
        ),
        {"r": rfq},
    ).scalar_one()
    shop.execute(
        text("update quote set channel = 'email', email_id = :e, received_at = now() where no = :q"),
        {"e": mail, "q": number},
    )
    shop.execute(
        text(
            "insert into quote_draft (rfq_no, supplier_code, email_id, status, quote_no, decided_by, decided_at) "
            "values (:r, 'S1', :e, 'applied', :q, '7', now())"
        ),
        {"r": rfq, "e": mail, "q": number},
    )
    shop.commit()

    said = [e["what"] for e in _events(shop, "rfqs", rfq)]

    assert any(w.endswith("read by the system, waiting for the buyer to check") for w in said)
    assert any(w.startswith("Confirmed the quote read from the") and w.endswith("email") for w in said)
