"""Scenario tests for supplier answers, dispatch, and working-day reminders."""

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from confirmation_support import send_p
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import shop  # noqa: F401 - fixture
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.agents import autopilot, supplier_comms
from p2p.formulas import deliveries, supplier_changes
from p2p.formulas.calendar import IST, BusinessCalendar
from p2p.orders import confirmation, dispatch_notes

D = Decimal


@pytest.mark.parametrize(
    ("limit", "move", "fits"),
    [(3, 3, True), (3, 4, False), (1, 1, True), (1, 2, False)],
)
def test_a_working_day_commitment_at_the_configured_boundary(limit: int, move: int, fits: bool) -> None:
    # Given the order is due Monday and the company has its own date tolerance.
    ordered = date(2026, 11, 16)
    requested = date(2026, 11, 16 + move)
    # When the supplier offers another working day.
    problem = deliveries.check_promised(
        1, ordered, requested, limit, date(2026, 11, 13), BusinessCalendar.of([]), "Store"
    )
    # Then the tolerance includes the boundary.
    assert (problem is None) is fits


@pytest.mark.parametrize(
    ("days", "status"), [(4, "accepted"), (5, "to_buyer")], ids=["3-working-days", "4-working-days"]
)
def test_a_supplier_delivery_slip_moves_to_the_buyer_after_three_working_days(
    shop: Session, outbox: Outbox, days: int, status: str,
) -> None:  # fmt: skip
    # Given a sent order now due on Friday and Autopilot enabled.
    po_no, _, _ = send_p(shop, outbox)
    original = date(2026, 12, 4)
    shop.execute(text("update po_line set promised_date = :due where line_no = 1"), {"due": original})
    shop.execute(text("update autopilot_policy_version set enabled = true"))
    shop.commit()
    target = original + timedelta(days=days)

    # The plant works Saturday. Tuesday and Wednesday are three and four working days from Friday.
    result = confirmation.supplier_answer(
        shop, shop.info["slug"], po_no, 1,
        principal={"supplier_code": "S1", "channel": "replay", "auth_ref": "verified-fixture"},
        source="replay", source_ref=f"date-plus-{days}",
        answer={"kind": "accept", "promised_dates": [{"line_no": 1, "date": target.isoformat()}]},
        now=datetime(2026, 11, 23, 10, tzinfo=IST),
    )  # fmt: skip

    # Then the third working day updates the order and the fourth goes to the buyer.
    assert result["status"] == status
    assert result["version"] == (2 if status == "accepted" else 1)
    assert (result["task_id"] is not None) == (status == "to_buyer")
    if status == "accepted":
        assert shop.execute(text("select promised_date from po_line where line_no = 1")).scalar_one() == target


@pytest.mark.parametrize(("qty", "fits"), [("95.000", True), ("105.000", True), ("94.999", False)])
def test_a_quantity_commitment_includes_both_tolerance_boundaries(qty: str, fits: bool) -> None:
    # Given an order of 100 and a 5% tolerance.
    # When the supplier commits to a quantity.
    verdict = supplier_changes.judge_quantity(D("100.000"), D(qty), D("5.00"))
    # Then the endpoints qualify, down to the unit's precision.
    assert verdict.ok is fits


@pytest.mark.parametrize(("price", "fits"), [("102.0000", True), ("102.0100", False)])
def test_the_buyer_price_band_uses_the_first_approved_price(price: str, fits: bool) -> None:
    # Given a first approved unit price of 100 and a 2% tolerance.
    # When the supplier offers a new unit price.
    verdict = supplier_changes.judge_price(D("100.0000"), D(price), D("2.00"))
    # Then the first approved value is the comparison base.
    assert verdict.ok is fits


def test_the_delivery_handoff_slot_follows_the_last_reminder() -> None:
    # Given delivery due Tuesday on a Monday-Friday calendar.
    calendar = BusinessCalendar.of([])
    due = date(2026, 11, 17)
    # When the first delivery reminder is a working day after due, then every three days.
    slots = [deliveries.overdue_reminder_on(due, n, 1, 3, calendar) for n in (1, 2, 3, 4)]
    # Then the fourth slot is the buyer's handoff after three supplier reminders.
    assert slots == [date(2026, 11, 18), date(2026, 11, 23), date(2026, 11, 26), date(2026, 12, 1)]


def test_an_authenticated_supplier_retry_returns_the_recorded_answer(shop: Session, outbox: Outbox) -> None:
    # Given a sent order and the supplier identity authenticated by the caller.
    po_no, _, _ = send_p(shop, outbox)
    principal = {"supplier_code": "S1", "channel": "replay", "auth_ref": "verified-fixture"}
    now = datetime(2026, 11, 23, 10, tzinfo=IST)
    # When the right supplier answers twice with the same source reference.
    args = {
        "principal": principal,
        "source": "replay",
        "source_ref": "answer-1",
        "answer": {"kind": "accept"},
        "now": now,
    }
    first = confirmation.supplier_answer(shop, shop.info["slug"], po_no, 1, **args)
    replay = confirmation.supplier_answer(shop, shop.info["slug"], po_no, 1, **args)
    # Then one acknowledgement was recorded, and another supplier cannot replay it.
    assert first == replay and first["acknowledged_version"] == 1
    assert shop.execute(text("select count(*) from autopilot_supplier_answer")).scalar_one() == 1
    with pytest.raises(confirmation.ConfirmationError) as refused:
        confirmation.supplier_answer(
            shop,
            shop.info["slug"],
            po_no,
            1,
            **{**args, "principal": {**principal, "supplier_code": "S2"}},
        )
    assert refused.value.status == 404


@pytest.mark.parametrize(
    ("due_days", "cadence", "maximum", "days"),
    [
        (2, 3, 3, [date(2026, 11, 19), date(2026, 11, 24), date(2026, 11, 27), date(2026, 12, 2)]),
        (1, 1, 1, [date(2026, 11, 18), date(2026, 11, 19)]),
        (1, 1, 0, [date(2026, 11, 18)]),
    ],
)
def test_versioned_chasing_hands_off_once_after_the_configured_reminders(
    shop: Session,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,
    due_days: int,
    cadence: int,
    maximum: int,
    days: list[date],
) -> None:
    # Given a sent order and an enabled Step 4 gate on Monday-Friday.
    from p2p.orders import autopilot_followup
    from p2p.platform import audit

    sent = date(2026, 11, 16)
    po_no, _, _ = send_p(shop, outbox, on=sent)
    shop.execute(text("update location set working_days = 'Mon-Fri' where code = 'WH-BLR'"))
    shop.execute(text("delete from ref_holiday where holiday_date = date '2026-11-24'"))
    autopilot_followup.publish(
        shop,
        {"supplier_ack_due_days": due_days, "supplier_chase_days": cadence, "supplier_chase_max": maximum},
        expected_revision=1,
        on=sent,
        actor=audit.SYSTEM,
        reason="Synthetic delivery policy",
    )
    shop.commit()
    monkeypatch.setattr(autopilot, "may_do", lambda *args, **kwargs: {"allowed": True})
    # When the worker revisits each eligible slot twice, including the handoff.
    for day in days:
        for _ in range(2):
            supplier_comms.chase_run(
                shop, shop.info["slug"], as_of=day, now=datetime.combine(day, datetime.min.time(), IST)
            )
    # Then it recorded the configured number of reminders and one buyer task.
    assert shop.execute(
        text("select ordinal from supplier_chase where po_no = :p order by ordinal"), {"p": po_no}
    ).scalars().all() == list(range(1, maximum + 1))
    assert shop.execute(text("select count(*) from task where kind = 'po_ack_overdue'")).scalar_one() == 1


def test_an_authenticated_dispatch_retry_keeps_the_balance_and_notifies_once(shop: Session, outbox: Outbox) -> None:
    # Given a sent order of 100 on line 1.
    po_no, _, _ = send_p(shop, outbox)
    # When the supplier records 60 shipped and repeats the same request.
    args = {
        "principal": {"supplier_code": "S1", "channel": "replay", "auth_ref": "verified-fixture"},
        "source": "replay",
        "source_ref": "shipment-1",
        "shipped_on": date(2026, 11, 23),
        "expected_on": None,
        "quantities": {1: "60.0000"},
    }
    first = dispatch_notes.record_dispatch(shop, shop.info["slug"], po_no, 1, **args)
    second = dispatch_notes.record_dispatch(shop, shop.info["slug"], po_no, 1, **args)
    # Then the same note is returned, with 40 still shippable.
    assert first == second
    assert D(first["still_to_ship"][1]) == D("40")
    assert shop.execute(text("select count(*) from dispatch_note")).scalar_one() == 1
    assert (
        shop.execute(
            text("select received_qty from po_line where po_no = :p and line_no = 1"), {"p": po_no}
        ).scalar_one()
        == 0
    )


def test_a_partial_delivery_keeps_the_same_chase_sequence_and_pending_units_are_excluded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a delivery due Tuesday and the first overdue reminder sent Wednesday.
    from p2p.orders import autopilot_followup, delivery_reminders
    from p2p.platform import reference

    due = date(2026, 11, 17)
    first = datetime(2026, 11, 18, 9, tzinfo=IST)
    line = {
        "po_no": "PO-1",
        "version": 1,
        "ship_to_location": "Store",
        "promised_date": due,
        "need_by": due,
        "remaining": D("10"),
        "pending_inspection": D("0"),
        "received_qty": D("0"),
        "covered": D("0"),
    }
    monkeypatch.setattr(delivery_reminders, "open_lines", lambda db: [line])
    monkeypatch.setattr(delivery_reminders, "_sent", lambda *args: ([first], False))
    monkeypatch.setattr(reference, "calendar_for_location", lambda *args: BusinessCalendar.of([]))
    monkeypatch.setattr(
        autopilot_followup,
        "policy_in_force",
        lambda *args: {
            "delivery_reminder_before_days": 2,
            "delivery_overdue_after_days": 1,
            "delivery_overdue_every_days": 3,
            "delivery_overdue_max": 3,
        },
    )
    # When six are accepted and four arrive for inspection before the second slot.
    line.update(received_qty=D("6"), remaining=D("4"), pending_inspection=D("4"))
    with Session() as db:
        assert delivery_reminders.due_reminders(db, date(2026, 11, 23)) == []
        # Then the rejected balance keeps ordinal 2 once the inspection no longer covers it.
        line.update(pending_inspection=D("0"))
        assert [row[:4] for row in delivery_reminders.due_reminders(db, date(2026, 11, 23))] == [
            ("PO-1", due, "overdue", 2),
        ]


def test_due_today_limits_store_rows_to_the_receiving_location(shop: Session, outbox: Outbox) -> None:
    # Given a line due at WH-BLR and a Store login scoped to another location.
    from p2p.platform import autopilot_receipt_api, routing

    po_no, _, _ = send_p(shop, outbox)
    uid = 801
    shop.execute(text("insert into role_permission (role, action) values ('Receipt fixture', 'grn.create')"))
    shop.execute(
        text("insert into user_role (user_id, role, scope_location) values (:u, 'Receipt fixture', 'OTHER')"),
        {"u": uid},
    )
    ctx = routing.TenantContext(shop.info["slug"], uid, "Receipt fixture")
    day = date(2026, 12, 7)

    # When the Store opens the due list, then the line is visible only with scope at its receiving location.
    assert autopilot_receipt_api.due_today(shop, ctx, day)["lines"] == []
    shop.execute(text("update user_role set scope_location = 'WH-BLR' where user_id = :u"), {"u": uid})
    rows = autopilot_receipt_api.due_today(shop, ctx, day)["lines"]
    assert {row["po_no"] for row in rows} == {po_no}
    assert [D(row["remaining"]) for row in rows] == [D("100"), D("200")]
