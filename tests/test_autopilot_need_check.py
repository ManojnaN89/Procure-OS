"""Boundary cases for the Autopilot demand check."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_autopilot_0269 import _to
from test_duplicates import _make, _po
from test_sourcing import PASSWORD, _headers, db  # noqa: F401 - fixture

from p2p.agents import autopilot
from p2p.ai_steps import need_check_note
from p2p.ai_steps.gateway import Gateway
from p2p.formulas import need_check as rules
from p2p.main import app
from p2p.platform import audit, tenants, users
from p2p.requests import demand_list, need_check, supply_dates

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


@pytest.mark.parametrize("kind", ["erp_pr", "manual"])
def test_a_requisition_repeating_a_line_already_on_order_is_a_duplicate(
    db: Session, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    # Given an approved request whose line is already on order, needed on 28 November, and one needed on 20 December
    now = datetime(2026, 11, 6, 5, tzinfo=UTC)
    _make(db, "ORDERED", days_ago=3, need="2026-11-28")
    _make(db, "FAR", days_ago=3, need="2026-12-20")
    db.execute(text("update request_line set status = 'ordered' where request_no in ('ORDERED', 'FAR')"))
    for po, request, need in (("PO-ORD", "ORDERED", "2026-11-28"), ("PO-FAR", "FAR", "2026-12-20")):
        db.execute(
            text("insert into po (no, supplier_code, ship_to_location, status) values (:n, 'S1', 'WH-BLR', 'sent')"),
            {"n": po},
        )
        db.execute(
            text(
                "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, qty, uom, base_qty, "
                "unit_price, gst_rate, taxable, need_by, source, status) values "
                "(:n, 1, :r, 1, 'A', 10, 'NOS', 10, 10, 18, 100, :need, 'award', 'open')"
            ),
            {"n": po, "r": request, "need": need},
        )
    db.commit()
    monkeypatch.setattr(autopilot, "policy_in_force", lambda *_: SimpleNamespace(revision=1, duplicate_window_days=14))
    tenant = tenants.slug_of(str(db.get_bind().engine.url.database))
    assert tenant

    def checked(ref: str, need_by: date) -> dict:
        demand_id = demand_list.record(
            db, audit.SYSTEM, kind=kind, system="synthetic", ref=ref, line="1", item="A", uom="NOS", qty=D(10),
            need_by=need_by, location="WH-BLR",
        )  # fmt: skip
        return need_check.evaluate(db, tenant, [demand_id], now=now).lines[demand_id]

    # When the same item is asked for again, needed on 29 November
    repeat = checked("AGAIN", date(2026, 11, 29))

    # Then it is flagged as a duplicate of the request already on order, and not of the one needed much later
    assert [r["request_no"] for r in repeat["figures"]["duplicates"]] == ["ORDERED"]
    assert "duplicate" in repeat["flags"]
    # And a need date more than the window away from both finds nothing
    assert checked("LATER", date(2027, 2, 1))["figures"]["duplicates"] == []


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


def test_need_check_uses_the_migrated_receiving_buffer_and_follows_settings_changes(db: Session) -> None:
    slug = db.info["slug"]
    now = datetime(2026, 11, 6, 5, tzinfo=UTC)
    _to(slug, "0280")
    db.execute(
        text("""
        insert into need_check_policy_version
            (revision, effective_from, usage_lookback_days, unusual_qty_multiplier, unusual_price_pct,
             combine_window_days, receiving_buffer_days, actor, reason, created_at)
        select 2, date '2026-11-05', usage_lookback_days, unusual_qty_multiplier, unusual_price_pct,
               combine_window_days, 1, 'user:7', 'Allow inspection', now()
        from need_check_policy_version where revision = 1
        """)
    )
    db.commit()

    assert tenants.migrate_tenant(slug).ok

    _po(db, "P-COVER", "acknowledged", "10", "0")
    db.execute(text("update po_line set need_by = :day where po_no = 'P-COVER'"), {"day": now.date()})
    demand_id = demand_list.record(
        db, audit.SYSTEM, kind="manual", system="platform", ref="ONE", line="1", item="A", uom="NOS",
        qty=D(10), need_by=now.date(), location="WH-BLR",
    )  # fmt: skip
    db.commit()
    first = need_check.evaluate(db, slug, [demand_id], now=now)
    assert first.policy_revision == 2 and supply_dates.buffer_days(db) == 1
    assert first.lines[demand_id]["figures"]["receiving_buffer_days"] == 1
    assert "already_ordered" not in first.lines[demand_id]["flags"]
    assert "receiving_buffer_days" not in need_check.policy_in_force(db, now.date())
    admin = users.create_user(slug, f"admin{db.info['sfx']}@x.example", PASSWORD, "An Admin", "Admin")
    with TestClient(app) as client:
        headers = _headers(slug, admin, "Admin")
        changed = client.put(
            "/api/setup/policies/receiving_buffer_days",
            json={"value": "0", "reason": "No inspection delay"},
            headers=headers,
        )
        assert changed.status_code == 200, changed.text
        policy = client.get("/api/setup/need-check", headers=headers).json()
        assert policy["receiving_buffer_days"] == 0
        separate = client.put(
            "/api/setup/need-check",
            json={**policy, "expected_revision": 2, "effective_from": str(now.date()), "receiving_buffer_days": 1},
            headers=headers,
        )
        assert separate.status_code == 422 and "under Policies" in separate.json()["detail"]

    updated = need_check.evaluate(db, slug, [demand_id], now=now)
    assert updated.policy_revision == 2 and supply_dates.buffer_days(db) == 0
    assert updated.lines[demand_id]["figures"]["receiving_buffer_days"] == 0
    assert "already_ordered" in updated.lines[demand_id]["flags"]
