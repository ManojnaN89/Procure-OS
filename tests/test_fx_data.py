"""Date and count agreements the review found: one working week for boards and record pages, audit rows that can carry a
replayed day's time, and the stuck-cases line for a single case."""

import uuid
from datetime import date, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST, pin_today
from p2p.platform import audit, reference, routing, tenants
from p2p.platform.boards import manager
from p2p.platform.sod import Actor

SATURDAY = date(2026, 12, 5)


def _tenant() -> str:
    slug = "t" + uuid.uuid4().hex[:8]
    tenants.create_tenant(slug, load_reference=False)
    return slug


def test_given_a_plant_that_works_saturdays_when_a_board_counts_days_then_it_counts_the_plants_week(
    control_db: str,
) -> None:
    slug = _tenant()
    with Session(routing.engine_for(slug)) as db:
        assert not reference.company_calendar(db).is_working_day(SATURDAY)  # no place on record: the default week
        db.execute(
            text(
                "insert into location (code, name, type, state_code, is_stock_location, working_days) "
                "values ('PLT-A', 'Plant A', 'plant', '27', true, 'Mon-Sat')"
            )
        )
        db.commit()

        assert reference.company_calendar(db).is_working_day(SATURDAY)
        assert reference.company_calendar(db).is_working_day(SATURDAY) == reference.calendar_for_location(
            db, "PLT-A"
        ).is_working_day(SATURDAY)  # the board and the record page of the same plant count the same days


def test_given_a_replayed_day_when_an_audit_row_is_written_then_it_carries_that_time_until_the_clock_is_removed(
    control_db: str,
) -> None:
    slug = _tenant()
    earlier = datetime(2026, 11, 25, 15, 0, tzinfo=IST)
    with Session(routing.engine_for(slug)) as db:
        audit.set_clock(lambda: earlier)
        try:
            pin_today(earlier.date())
            audit.record(db, Actor("user", "1"), "po.send", "po", "PO-1")
            pin_today(None)  # a clock left set without a pinned demo day must not backdate a live company's rows
            audit.record(db, Actor("user", "1"), "po.approve", "po", "PO-1")
        finally:
            audit.set_clock(None)
            pin_today(None)
        audit.record(db, Actor("user", "1"), "po.acknowledge", "po", "PO-1")
        db.commit()
        replayed, unpinned, live = (
            r[0] for r in db.execute(text("select at from audit_event where entity = 'po' order by id")).all()
        )

    assert replayed == earlier
    assert abs(unpinned - datetime.now(IST)) < timedelta(minutes=5)
    assert abs(live - datetime.now(IST)) < timedelta(minutes=5)


def test_given_one_stuck_case_when_the_figure_is_drawn_then_it_names_the_stage_without_saying_most() -> None:
    rows = [
        {"label": "Delivery", "values": {"fresh": 0, "waiting": 0, "stuck": 1}},
        {"label": "Approval", "values": {"fresh": 2, "waiting": 1, "stuck": 0}},
    ]
    assert manager.stuck_figure(rows)["sub"] == "at delivery"

    rows[1]["values"]["stuck"] = 1
    rows[0]["values"]["stuck"] = 3
    assert manager.stuck_figure(rows)["sub"] == "most at delivery"
