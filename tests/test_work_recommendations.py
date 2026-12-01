"""Evidence boundaries and durable decisions for day-to-day recommendation cards."""

from collections.abc import Iterator
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import advice_cards, advice_signals, ai_feed, capabilities
from p2p.ai_steps.adapters import BadRequest
from p2p.formulas import ai_insights, material, payment
from p2p.formulas.calendar import IST
from p2p.platform import routing, tenants

D = Decimal
DAY = date(2026, 12, 1)
NOW = datetime(2026, 12, 1, 9, tzinfo=IST)


def test_a_same_item_duplicate_is_in_the_window_through_day_fourteen() -> None:
    assert ai_insights.within_days(DAY, DAY + timedelta(days=14), ai_insights.DUPLICATE_DAYS)
    assert not ai_insights.within_days(DAY, DAY + timedelta(days=15), ai_insights.DUPLICATE_DAYS)


def test_a_cheaper_price_must_be_strictly_lower_and_nonzero() -> None:
    assert ai_insights.price_premium(D("100.01"), D("100")) == D("0.01")
    assert ai_insights.price_premium(D("100"), D("100")) is None
    assert ai_insights.price_premium(D("100"), D(0)) is None


def test_request_budget_advice_checks_the_unrounded_after_request_percentage() -> None:
    assert ai_insights.budget_exceeded(D("90.001"), D(90))
    assert not ai_insights.budget_exceeded(D("90.00"), D(90))
    assert not ai_insights.budget_exceeded(None, D(90))


def test_supplier_delivery_advice_uses_only_the_last_ten_dated_deliveries() -> None:
    on_time = (DAY, DAY)
    late = (DAY, DAY - timedelta(days=1))
    assert ai_insights.delivery_history([late, *([on_time] * 9), late]) == (1, 10)
    assert ai_insights.delivery_history([on_time, late]) == (1, 2)
    assert ai_insights.delivery_history([]) == (0, 0)


def test_supplier_documents_expiring_at_the_horizon_count() -> None:
    days = ai_insights.DOCUMENT_NOTICE_DAYS
    assert ai_insights.within_days(DAY, DAY + timedelta(days=days), days)
    assert not ai_insights.within_days(DAY, DAY + timedelta(days=days + 1), days)


def test_quote_premium_compares_the_net_unit_price_to_the_prior_price() -> None:
    from p2p.formulas.orders import net_unit_price

    assert ai_insights.price_premium(net_unit_price(D(140), D(20)), D(100)) == D(12)
    assert ai_insights.price_premium(net_unit_price(D(125), D(20)), D(100)) is None


def test_market_premium_is_relative_to_the_verified_benchmark() -> None:
    assert ai_insights.price_premium(D("125"), D("100")) == D(25)
    assert ai_insights.price_premium(D("125"), None) is None


def test_stock_runout_is_strictly_before_the_next_delivery() -> None:
    delivery = DAY + timedelta(days=3)
    assert ai_insights.stock_runs_out(D("2.999"), D(90), 90, DAY, delivery)
    assert not ai_insights.stock_runs_out(D(3), D(90), 90, DAY, delivery)
    assert not ai_insights.stock_runs_out(D(0), D(90), 90, DAY, DAY)
    assert not ai_insights.stock_runs_out(D(0), D(0), 90, DAY, delivery)


def test_the_payment_discount_stays_available_through_the_last_day() -> None:
    assert payment.early_discount(D(1000), D(2), 3, DAY, DAY + timedelta(days=3)) == D("20.00")
    assert payment.early_discount(D(1000), D(2), 3, DAY, DAY + timedelta(days=4)) == D(0)


def test_msme_notice_includes_the_third_day_and_excludes_an_overdue_invoice() -> None:
    notice = ai_insights.MSME_NOTICE_DAYS
    assert ai_insights.within_days(DAY, DAY + timedelta(days=3), notice)
    assert ai_insights.within_days(DAY, DAY, notice)
    assert not ai_insights.within_days(DAY, DAY + timedelta(days=4), notice)
    assert not ai_insights.within_days(DAY, DAY - timedelta(days=1), notice)


def test_a_production_shortage_counts_late_supply_as_missing_on_the_need_by_day() -> None:
    cover = material.cover(D(10), D(1), D(2), D(3), D(1))
    assert cover.short + cover.at_risk == D(4)
    covered = material.cover(D(10), D(1), D(2), D(7), D(0))
    assert covered.short + covered.at_risk == D(0)


def test_forecast_must_be_strictly_above_a_real_plan() -> None:
    assert ai_insights.forecast_above_plan(D("10.0001"), D(10))
    assert not ai_insights.forecast_above_plan(D(10), D(10))
    assert not ai_insights.forecast_above_plan(None, D(10))


def test_duplicate_invoice_advice_keeps_the_other_invoice_number_and_total(monkeypatch: pytest.MonkeyPatch) -> None:
    record = {
        "no": "PI-TEST-2",
        "status": "blocked",
        "payment_block": "duplicate",
        "in_run": None,
        "booked_at": None,
        "suspect_of": "PI-TEST-1",
        "duplicate_of": None,
        "total": D("85.01"),
        "discount_pct": None,
    }
    monkeypatch.setattr(advice_signals.permissions, "can_any", lambda *args, **kwargs: True)
    monkeypatch.setattr(advice_signals.reconciliation, "msme_due", lambda *args: [])
    monkeypatch.setattr(advice_signals, "_invoice_scope", lambda *args: True)
    monkeypatch.setattr(advice_signals, "rows", lambda *args, **kwargs: [record])
    db = SimpleNamespace()
    ctx = routing.TenantContext("synthetic", 77, "AP")
    cards = list(advice_signals.invoices(db, ctx, None, DAY))
    assert len(cards) == 1 and cards[0].rule == "duplicate_invoice"
    assert [fact["value"] for fact in cards[0].facts] == ["PI-TEST-1", "₹85.01"]
    record["suspect_of"] = None
    assert list(advice_signals.invoices(db, ctx, None, DAY)) == []


@pytest.fixture
def db(control_db: str) -> Iterator[tuple[Session, str]]:
    slug = "advice" + uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        with Session(routing.engine_for(slug)) as connection:
            yield connection, slug
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def _signal(amount: int) -> advice_signals.Signal:
    return advice_signals.signal(
        "material_shortage",
        "material_request",
        "MR-TEST",
        "1",
        "Material shortage",
        f"The order is short by {amount} washers.",
        ("Shortage", amount),
        ("Item", "Washer"),
    )


def test_dismissal_survives_refresh_and_reappears_only_with_different_facts(
    db: tuple[Session, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, slug = db
    ctx = routing.TenantContext(slug, 71, "Planner")
    other = routing.TenantContext(slug, 72, "Planner")
    amount = 2
    calls: list[int] = []

    def signals(*args: Any) -> Iterator[advice_signals.Signal]:
        yield _signal(amount)

    class Scripted:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def extract(self, *args: Any, **kwargs: Any) -> SimpleNamespace:
            calls.append(amount)
            words = advice_cards.Wording(id=0, text=f"The order needs {amount} more washers.", evidence_ids=["1", "2"])
            return SimpleNamespace(value=advice_cards.Wordings(cards=[words]))

    monkeypatch.setattr(advice_signals, "candidates", signals)
    monkeypatch.setattr(advice_cards, "Gateway", Scripted)
    [created] = advice_cards.refresh(session, ctx, NOW)
    assert created["advice"] == "The order needs 2 more washers."
    assert not ai_feed.page(session, other, case_key=None, capability=None, after_id=0, limit=10, now=NOW)["items"]
    with pytest.raises(capabilities.AIError) as denied:
        advice_cards.decide(session, other, created["id"], revision=1, action="dismiss", now=NOW)
    assert denied.value.status == 404
    decision = advice_cards.decide(session, ctx, created["id"], revision=1, action="dismiss", now=NOW)
    assert decision["status"] == "dismissed"
    assert advice_cards.refresh(session, ctx, NOW) == [] and calls == [2]
    amount = 3
    [new] = advice_cards.refresh(session, ctx, NOW)
    assert new["id"] != created["id"] and new["revision"] == 2
    assert (
        advice_cards.decide(session, ctx, new["id"], revision=2, action="accept", now=NOW)["href"]
        == "#/material-requests/MR-TEST"
    )
    amount = 2
    assert advice_cards.refresh(session, ctx, NOW) == []
    assert (
        session.execute(text("select count(*) from audit_event where action = 'recommendation.reject'")).scalar() == 1
    )


def test_unavailable_or_ungrounded_wording_leaves_the_computed_template(monkeypatch: pytest.MonkeyPatch) -> None:
    wrong = advice_cards.Wording(id=0, text="The order needs 22 more washers.", evidence_ids=["1", "2"])
    assert advice_cards.verified(wrong, _signal(2)) is None
    no_evidence = advice_cards.Wording(id=0, text="The order needs 2 more washers.", evidence_ids=["1"])
    assert advice_cards.verified(no_evidence, _signal(2)) is None

    class Unavailable:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def extract(self, *args: Any, **kwargs: Any) -> None:
            raise BadRequest("Models are unavailable.")

    class SessionForScript:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> None:
            return None

        def __exit__(self, *args: Any) -> None:
            pass

    monkeypatch.setattr(advice_cards, "Gateway", Unavailable)
    monkeypatch.setattr(advice_cards, "Session", SessionForScript)
    assert (
        advice_cards._wording(
            SimpleNamespace(connection=lambda: None),
            routing.TenantContext("synthetic", 71, "Planner"),
            [_signal(2)],
        )
        == {}
    )


def _catalogue(db: Session) -> None:
    db.execute(text("insert into location (code, name) values ('A', 'Apex'), ('B', 'Birch')"))
    db.execute(
        text(
            "insert into item (code, name, base_uom, active) values "
            "('W', 'Washer', 'each', true), ('N', 'Nut', 'each', true)"
        )
    )


def test_combine_requests_recommends_open_lines_only_for_the_same_item_unit_and_place(
    db: tuple[Session, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, slug = db
    _catalogue(session)
    for no, item, place, unit, status in (
        ("REQ-1", "W", "A", "each", "draft"),
        ("REQ-2", "W", "A", "each", "draft"),
        ("REQ-3", "W", "B", "each", "draft"),
        ("REQ-4", "N", "A", "each", "draft"),
        ("REQ-5", "W", "A", "each", "cancelled"),
        ("REQ-6", "W", "A", "box", "draft"),
    ):
        session.execute(
            text("""
            insert into request (no, type, priority, channel, ship_to_location, status, total_value, created_at)
            values (:no, 'goods', 'normal', 'form', :place, :status, 0, :at)
        """),
            {"no": no, "place": place, "status": status, "at": NOW},
        )
        session.execute(
            text("""
            insert into request_line (request_no, line_no, item_code, qty, uom, delivery_location, status)
            values (:no, 1, :item, 3, :unit, :place, 'open')
        """),
            {"no": no, "item": item, "unit": unit, "place": place},
        )
    monkeypatch.setattr(advice_signals.duplicates, "find_duplicates", lambda *args: [])
    monkeypatch.setattr(advice_signals.ai_feed, "can_read", lambda *args: True)
    session.execute(
        text("""
            insert into request_line (request_no, line_no, item_code, qty, uom, delivery_location, status)
            values ('REQ-1', 2, 'N', 120, 'each', 'A', 'open'),
                   ('REQ-2', 2, 'N', 120, 'each', 'A', 'open')
        """)
    )
    ctx = routing.TenantContext(slug, 77, "Requester")
    line = {
        "request_no": "REQ-1",
        "line_no": 1,
        "item_code": "W",
        "place": "A",
        "qty": D(5),
        "uom": "each",
        "est_price": None,
        "item_name": "Washer",
    }
    nut = {**line, "line_no": 2, "item_code": "N", "item_name": "Nut", "qty": D(120)}
    [offer] = list(advice_signals._related_requests(session, ctx, {"no": "REQ-1", "created_at": NOW}, [line, nut], DAY))
    assert offer.rule == "combine_request"
    assert [fact["value"] for fact in offer.facts[:2]] == ["REQ-1", "REQ-2"]
    assert [(fact["label"], fact["value"]) for fact in offer.facts[2:]] == [
        ("Washer", "3 each at A on REQ-1"),
        ("Nut", "120 each at A on REQ-1"),
        ("Washer", "3 each at A on REQ-2"),
        ("Nut", "120 each at A on REQ-2"),
    ]
    session.execute(text("update request set status = 'cancelled' where no = 'REQ-2'"))
    assert list(advice_signals._related_requests(session, ctx, {"no": "REQ-1", "created_at": NOW}, [line], DAY)) == []


def test_combine_request_card_appears_once_for_the_pair_and_stays_dismissed(
    db: tuple[Session, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given the same pair presented in both orders.
    session, slug = db
    ctx = routing.TenantContext(slug, 77, "Requester")
    a, b, c = "REQ-QA-1", "REQ-QA-2", "REQ-QA-3"
    pair = [
        advice_signals.signal(
            "combine_request",
            "request",
            no,
            other,
            "Combine open requests",
            f"Review {first} and {second} together.",
            ("First request", first, advice_signals.ref("request", first)),
            ("Second request", second, advice_signals.ref("request", second)),
        )
        for first, second in [(a, b), (a, c)]
        for no, other in [(first, second), (second, first)]
    ]
    monkeypatch.setattr(advice_signals, "candidates", lambda *args: iter(pair))
    monkeypatch.setattr(advice_cards, "_wording", lambda *args: {})

    # When the recommendations are read and one pair is dismissed.
    card, remaining = advice_cards.refresh(session, ctx, NOW)
    advice_cards.decide(session, ctx, card["id"], revision=card["revision"], action="dismiss", now=NOW)

    # Then reversing the order keeps only the other pair.
    pair.reverse()
    assert advice_cards.refresh(session, ctx, NOW) == [remaining]


def test_rfq_consolidation_starts_at_three_compatible_drafts_at_the_same_place(
    db: tuple[Session, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    session, slug = db
    _catalogue(session)
    session.execute(text("insert into user_role (user_id, role, scope_location) values (77, 'Buyer', 'A')"))
    ctx = routing.TenantContext(slug, 77, "Buyer")
    monkeypatch.setattr(advice_cards, "_wording", lambda *args: {})

    def add_lines(no: str, location: str, items: tuple[str, ...], day: date, *, start: int = 1) -> None:
        request_no = no.replace("RFQ-", "REQ-", 1)
        lines = [
            {"no": no, "request": request_no, "location": location, "line": line, "item": item, "day": day}
            for line, item in enumerate(items, start)
        ]
        session.execute(
            text("""
            insert into request_line (request_no, line_no, item_code, qty, uom, delivery_location, need_by, status)
            values (:request, :line, :item, 10, 'each', :location, :day, 'open')
        """),
            lines,
        )
        session.execute(
            text("""
            insert into rfq_line (rfq_no, line_no, request_no, request_line_no, item_code, qty, uom, need_by)
            values (:no, :line, :request, :line, :item, 10, 'each', :day)
        """),
            lines,
        )

    def add(no: str, location: str, items: tuple[str, ...], day: date, *, terms: str | None = None) -> None:
        request_no = no.replace("RFQ-", "REQ-", 1)
        session.execute(
            text("""
            insert into request (no, type, priority, channel, ship_to_location, status, total_value)
            values (:request, 'goods', 'normal', 'form', :location, 'approved', 0)
        """),
            {"request": request_no, "location": location},
        )
        session.execute(
            text("""
            insert into rfq (no, request_no, type, status, delivery_location, due_date, created_at, delivery_terms)
            values (:no, :request, 'commercial', 'draft', :location, :due, :at, :terms)
        """),
            {"no": no, "request": request_no, "location": location, "due": DAY + timedelta(days=2), "at": NOW, "terms": terms},
        )  # fmt: skip
        add_lines(no, location, items, day)

    add("RFQ-1", "A", ("W", "N"), DAY)
    add("RFQ-2", "A", ("W", "N"), DAY)
    add("RFQ-3", "B", ("W",), DAY)
    add("RFQ-4", "A", ("N",), DAY, terms="Collect from the supplier")
    assert not list(advice_signals.buyer_rfqs(session, ctx, None, DAY))
    add("RFQ-6", "A", ("W",), DAY + timedelta(days=1))
    [card] = list(advice_signals.buyer_rfqs(session, ctx, "RFQ-6", DAY))
    assert card.rule == "consolidate_rfqs" and card.facts[0]["value"] == 3
    assert card.facts[2]["value"] == DAY.isoformat()
    assert [fact["value"] for fact in card.facts[3:]] == ["RFQ-1", "RFQ-2", "RFQ-6"]

    # A separate compatible item across the same RFQs also gets a card.
    add_lines("RFQ-6", "A", ("N",), DAY, start=2)
    cards = advice_cards.refresh(session, ctx, NOW, kind="rfq", target="RFQ-6")
    assert len(cards) == 2
    by_item = {entry["facts"][1]["value"]: entry for entry in cards}
    assert set(by_item) == {"Washer", "Nut"}
    for entry in cards:
        assert [fact["value"] for fact in entry["facts"][3:]] == ["RFQ-1", "RFQ-2", "RFQ-6"]
    washer, nut = by_item["Washer"], by_item["Nut"]
    assert advice_cards.refresh(session, ctx, NOW, kind="rfq", target="RFQ-1") == cards
    advice_cards.decide(session, ctx, washer["id"], revision=washer["revision"], action="dismiss", now=NOW)
    assert advice_cards.refresh(session, ctx, NOW, kind="rfq", target="RFQ-1") == [nut]
