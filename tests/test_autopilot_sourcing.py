"""Autopilot RFQ deadlines, ingress and automatic award decisions."""

from datetime import timedelta

from sqlalchemy import text
from test_autopilot_policy import NOW, TODAY
from test_orders import _sent_rfq, shop  # noqa: F401 - shared company fixture
from test_sourcing import db, outbox  # noqa: F401 - shared company and mail fixtures

from p2p.agents.autopilot import ACTOR
from p2p.formulas.calendar import IST
from p2p.sourcing import autopilot_buying as buying


def test_pure_rfq_accepts_until_the_last_instant_of_the_due_date():
    # Given an RFQ due today using the location's business date
    rfq = {"due_date": TODAY}
    # When the service computes the cutoff
    cutoff = buying.cutoff_of(rfq)
    # Then the last microsecond of the due date is before it.
    assert cutoff.tzinfo == IST
    assert cutoff.date() == TODAY + timedelta(days=1)
    assert (cutoff - timedelta(microseconds=1)).date() == TODAY


def test_pure_an_explicit_cutoff_takes_precedence_over_the_due_date():
    # Given a stored explicit closing instant
    rfq = {"due_date": TODAY, "autopilot_cutoff": NOW}
    # When checking the cutoff, then use the stored instant.
    assert buying.cutoff_of(rfq) == NOW


def test_quote_from_the_same_source_is_written_once(shop, outbox):
    # Given a sent RFQ and an authenticated, complete quote from its invited supplier
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "5", None, "C1")])
    payload = {
        "actor": ACTOR,
        "source": "mail",
        "source_ref": "synthetic-message-1",
        "lines": [{"line_no": 1, "qty": "5", "unit_price": "120.0000", "lead_days": 5, "gst_rate": "18"}],
        "evidence": {"authenticated": True, "registered": True, "grounded": True},
        "now": NOW,
    }
    # When the same reply arrives twice
    first = buying.accept_quote(shop, shop.info["slug"], rfq, "S1", **payload)
    repeat = buying.accept_quote(shop, shop.info["slug"], rfq, "S1", **payload)
    # Then both calls identify the same accepted quote.
    assert first == repeat
    assert first.status == "accepted" and first.quote_no
    assert shop.execute(text("select count(*) from quote where rfq_no = :n"), {"n": rfq}).scalar_one() == 1


def test_unauthenticated_quote_is_held_for_review(shop, outbox):
    # Given the RFQ has been sent but the mail server did not authenticate the sender
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "5", None, "C1")])
    # When the mail adapter passes along the reply
    result = buying.accept_quote(
        shop,
        shop.info["slug"],
        rfq,
        "S1",
        actor=ACTOR,
        source="mail",
        source_ref="unverified",
        lines=[{"line_no": 1, "qty": "5", "unit_price": "120.0000", "lead_days": 5, "gst_rate": "18"}],
        evidence={"authenticated": False, "registered": True, "grounded": True},
        now=NOW,
    )
    # Then no quote is available to the ranking.
    assert (result.status, result.quote_no, result.reasons) == ("needs_review", None, ["unverified_quote"])
