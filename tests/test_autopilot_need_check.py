"""Boundary cases for the Autopilot demand check."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_duplicates import _make, _po
from test_sourcing import db  # noqa: F401 - fixture

from p2p.agents import autopilot
from p2p.ai_steps import need_check_note
from p2p.ai_steps.gateway import Gateway
from p2p.formulas import need_check as rules
from p2p.platform import audit, tenants
from p2p.requests import demand_list, need_check

D = Decimal


@pytest.mark.parametrize(
    ("days", "used", "multiplier", "qty", "flag"),
    [
        (90, "90", "2.00", "60.000", False),
        (90, "90", "2.00", "60.001", True),
        (60, "60", "1.50", "45.000", False),
        (60, "60", "1.50", "45.001", True),
    ],
)
def test_unusual_quantity_requires_strict_excess(
    days: int,
    used: str,
    multiplier: str,
    qty: str,
    flag: bool,
) -> None:
    # Given a tenant's lookback, net issues and multiplier
    # When the request is at or just above the monthly threshold
    assert rules.monthly_use(D(used), days) == D(30)
    # Then equality passes
    assert rules.unusual_quantity(D(qty), D(used), days, D(multiplier)) is flag


@pytest.mark.parametrize(
    ("price", "threshold", "flag"),
    [
        ("115.0000", "15", False),
        ("85.0000", "15", False),
        ("115.0100", "15", True),
        ("84.9900", "15", True),
        ("108.0000", "8", False),
        ("108.0100", "8", True),
    ],
)
def test_price_deviation_uses_absolute_percentage(price: str, threshold: str, flag: bool) -> None:
    # Given a last paid price of 100
    # When comparing quoted prices at and around the policy boundary
    # Then an equal deviation passes on either side
    assert rules.unusual_price(D(price), D("100.0000"), D(threshold)) is flag


@pytest.mark.parametrize(
    ("free", "orders", "requested", "flag"),
    [
        ("10", "0", "0", "stock_covers"),
        ("4", "6", "0", "already_ordered"),
        ("4", "0", "6", "already_ordered"),
        ("4", "5.999", "0", None),
    ],
)
def test_timely_coverage_distinguishes_stock_and_incoming(
    free: str, orders: str, requested: str, flag: str | None
) -> None:
    # Given ten needed and the available stock and timely outstanding supply
    # When the coverage check runs
    # Then stock coverage takes precedence and shortages remain uncovered
    assert rules.coverage_flag(D("10"), D(free), D(orders), D(requested)) == flag


@pytest.mark.parametrize(
    ("kind", "window", "expected"),
    [
        ("manual", 14, ["AT", "INNER"]),
        ("plain_words", 7, ["INNER"]),
        ("erp_pr", 14, ["AT", "INNER"]),
        ("erp_mrp", 14, []),
        ("joiner_plan", 14, []),
    ],
)
def test_duplicate_uses_creation_window_only_for_manual_and_erp_pr(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    window: int,
    expected: list[str],
) -> None:
    # Given open requests on days 7, 14 and 15, and a cancelled request on day 7
    now = datetime(2026, 11, 6, 5, tzinfo=UTC)
    for name, days in (("AT", 14), ("INNER", 7), ("OUTSIDE", 15), ("CANCELLED", 7)):
        _make(db, name, days_ago=days, status="cancelled" if name == "CANCELLED" else "approved")
    _make(db, "OWN", days_ago=0)
    monkeypatch.setattr(
        autopilot, "policy_in_force", lambda *_: SimpleNamespace(revision=1, duplicate_window_days=window)
    )
    demand_id = demand_list.record(
        db,
        audit.SYSTEM,
        kind=kind,
        system="synthetic",
        ref="ONE",
        line="1",
        item="A",
        uom="NOS",
        qty=D(10),
        need_by=now.date() + timedelta(days=20),
        location="WH-BLR",
    )
    demand_list.link(db, audit.SYSTEM, demand_id, "request", "OWN", "1", "origin", D(10))
    tenant = tenants.slug_of(str(db.get_bind().engine.url.database))
    assert tenant
    # When comparing this source with the company's other requests
    result = need_check.evaluate(db, tenant, [demand_id], now=now).lines[demand_id]
    # Then only in-window, open requests from other origins are returned
    assert [r["request_no"] for r in result["figures"]["duplicates"]] == expected
    assert ("duplicate" in result["flags"]) is bool(expected)
    assert db.execute(text("select count(*) from autopilot_demand_line")).scalar_one() == 1


@pytest.mark.parametrize("mode", ["verified", "changed", "timeout"])
def test_explanation_cannot_change_the_engine_flags_or_action(mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # Given a fixed set of checked flags, and a provider that can reorder them
    gateway = Gateway(adapters={})

    def output(*args: object, **kwargs: object) -> SimpleNamespace:
        if mode == "timeout":
            raise TimeoutError
        flags = ["duplicate", "unusual_price"] if mode == "verified" else ["duplicate"]
        return SimpleNamespace(
            value=need_check_note.Note(flags_in_order=flags, next_action="review", confidence="high")
        )

    monkeypatch.setattr(gateway, "extract", output)
    flags = ["unusual_price", "duplicate"]
    # When the model proposes an explanation
    result = need_check_note.explain(flags, {"unit_price": "115.01"}, gateway=gateway)
    # Then the action and the facts are preserved even on an invalid result or timeout
    assert result["next_action"] == "review"
    assert result["grounding"] == ("verified" if mode == "verified" else "template")
    assert need_check_note.template(["duplicate"]) in result["note"]
    assert need_check_note.template(["unusual_price"]) in result["note"]


@pytest.mark.parametrize(("order_date", "flag"), [(6, True), (7, False)])
def test_order_after_latest_acceptable_receipt_is_late(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    order_date: int,
    flag: bool,
) -> None:
    # Given four usable units and a partially received order with six open units
    now = datetime(2026, 11, 6, 5, tzinfo=UTC)
    _po(db, "P-COVER", "acknowledged", "10", "4")
    db.execute(
        text("update po_line set need_by = :day where po_no = 'P-COVER'"), {"day": now.date().replace(day=order_date)}
    )
    db.execute(
        text("""
        insert into stock_opening (item_code, location_code, as_of, qty)
        values ('A', 'WH-BLR', '2026-11-01', 4)
    """)
    )
    monkeypatch.setattr(autopilot, "policy_in_force", lambda *_: SimpleNamespace(revision=1, duplicate_window_days=14))
    demand_id = demand_list.record(
        db,
        audit.SYSTEM,
        kind="manual",
        system="platform",
        ref="ONE",
        line="1",
        item="A",
        uom="NOS",
        qty=D(10),
        need_by=now.date(),
        location="WH-BLR",
    )
    # When evaluating an order due on the deadline or one day after
    result = need_check.evaluate(db, db.info["slug"], [demand_id], now=now).lines[demand_id]
    # Then only supply due on the deadline can complete the cover
    assert result["figures"]["free_stock"] == D(4)
    assert result["figures"]["timely_po_qty"] == (D(6) if flag else D(0))
    assert ("already_ordered" in result["flags"]) is flag
