"""A counter-offer email sends the supplier its signed link, but the copy we keep in plain text never holds the key."""

from datetime import date
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import shop  # noqa: F401 - fixture
from test_rfq_negotiation import _opening_quote, _send
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.platform import emails
from p2p.platform import outbox as outbox_service
from p2p.sourcing import negotiations

LINES = [{"rfq_line_no": 1, "name": "Pump seal"}]


class FakeDb:
    def __init__(self) -> None:
        self.info: dict[str, Any] = {}


def test_the_counter_offer_link_is_sent_but_not_kept_in_the_record(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given the outbox records what it is asked to queue
    queued: list[dict[str, Any]] = []
    monkeypatch.setattr(outbox_service, "queue_email", lambda db, **kw: queued.append(kw) or "<m@p2p.example>")
    monkeypatch.setattr(outbox_service, "tenant_of", lambda db: "apex")
    draft = negotiations.CounterOffer(suppliers=["SUP-1"], targets={1: "150"}, reply_by=date(2026, 12, 20))

    # When a counter-offer is mailed
    targets = {"1": "150"}
    negotiations._mail(FakeDb(), "apex", "RFQ-0045", "SUP-1", "s@supplier.example", 7, 1, draft, targets, LINES)

    # Then the supplier gets the link (sent after the body, and in the button), and the stored text names it only
    (mail,) = queued
    assert "/counter-offer/" in mail["secret"] and "/counter-offer/" in mail["html"]
    assert "/counter-offer/" not in mail["body"] and "/counter-offer/" not in mail["record"]
    assert mail["record"].endswith("(the link in the email)") and "150.00 per unit" in mail["record"]


def test_the_stored_counter_offer_email_has_no_link_key(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    # Given a counter-offer sent to a supplier
    rfq = _opening_quote(shop, outbox)
    _send(shop, rfq)
    emails.send_queued(shop)

    # Then the supplier's mail has the link, and the email row we keep does not
    sent = next(message for message in outbox.sent if "Counter-offer round" in message["subject"])
    assert "/counter-offer/" in sent["body"]
    stored = shop.execute(
        text("select body_text from email_message where direction = 'out' and subject like '%Counter-offer round%'")
    ).scalar_one()
    assert "/counter-offer/" not in stored and stored.endswith("(the link in the email)")
