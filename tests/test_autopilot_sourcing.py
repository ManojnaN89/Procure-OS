"""Autopilot RFQ deadlines, ingress and automatic award decisions."""

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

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


def _line(allocation: dict | None, recommended: str | None = None) -> SimpleNamespace:
    offers = [
        SimpleNamespace(supplier_code=code, supplier_name=code, net_price=Decimal(price))
        for code, price in (("S1", "100"), ("S2", "120"))
    ]
    return SimpleNamespace(
        rfq_line_no=1, offers=offers, supplier_allocation=allocation, split_saves=False, capped=False,
        recommended=recommended, qty=Decimal(10),
    )  # fmt: skip


def _shares(status: str = "ready") -> dict:
    return {
        "status": status,
        "parts": [{"supplier_code": "S1", "qty": Decimal(6)}, {"supplier_code": "S2", "qty": Decimal(4)}],
    }


def test_given_a_share_rule_line_when_a_part_is_above_the_walk_away_then_the_autopilot_picks_nothing():
    # Given a line on a supplier share rule whose second supplier quotes 120, above a walk-away of 110
    line = _line(_shares())
    # When the Autopilot reads the recommendation
    # Then every part is held back for a buyer; with the walk-away at 120 (a price at it is inside) both are taken
    assert buying._recommended(line, {1: Decimal(110)}) == []  # noqa: SLF001
    assert buying._recommended(line, {1: Decimal(120)}) == [("S1", Decimal(6)), ("S2", Decimal(4))]  # noqa: SLF001
    assert buying._recommended(line, {}) == [("S1", Decimal(6)), ("S2", Decimal(4))]  # noqa: SLF001
    assert buying._recommended(line) == [("S1", Decimal(6)), ("S2", Decimal(4))]  # noqa: SLF001
    assert buying._recommended(_line(_shares("stop")), {}) == []  # noqa: SLF001


def test_given_a_recommended_supplier_above_the_walk_away_then_the_autopilot_picks_nothing():
    line = _line(None, "S2")
    assert buying._recommended(line, {1: Decimal(110)}) == []  # noqa: SLF001
    assert buying._recommended(line, {1: Decimal(120)}) == [("S2", Decimal(10))]  # noqa: SLF001
