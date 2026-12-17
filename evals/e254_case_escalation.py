"""E254: one escalation path, counted in working days, for the monitoring items — and the case closes by itself.

Independence: the working days are counted here from the reference holiday files the platform loads (weekdays of the
company's week, minus the central holidays), and the manager a case moves to comes from the masters
(`user.manager_code`). The eval checks that nothing happens before the deadline, that the deadline moves the case to that
manager, and that confirming the check ends the case by itself.
"""

from datetime import date, datetime, time, timedelta
from typing import Any

import flow_mrp
import flow_plan
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E254"
TITLE = "The monitoring case escalates once, to the manager, in working days, and resolves itself when the cause goes"
REQUIREMENT = (
    "Escalation: a monitoring case's deadline is case_due_days working days on the company calendar; before it nothing "
    "happens, at it the case moves to the assignee's manager, and once the cause goes the sweep completes the case"
)
PREFIX = "e254"
OPENED = datetime(
    2026, 12, 1, 10, 0
)  # Tuesday, inside working hours; the case opens here


def run(ctx: Any) -> Outcome:
    out = Outcome(True)
    company = flow_plan.make(PREFIX)
    try:
        _run(out, company)
    finally:
        flow_plan.unpin()
        company.close()
    return out


def _holidays() -> set[date]:
    """The central closed holidays the platform loads, read from the reference file."""
    import csv

    from p2p.config import REPO_ROOT

    folder = REPO_ROOT / "data" / "reference"
    out: set[date] = set()
    for name in (
        "holidays_central_2024_2025.csv",
        "holidays_2026_central_gazetted.csv",
    ):
        with (folder / name).open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                if (row.get("type") or "closed") == "closed":
                    out.add(date.fromisoformat(row["date"]))
    return out


def _working(start: date, holidays: set[date]) -> bool:
    return start.weekday() < 5 and start not in holidays


def _business_hours_later(start: datetime, hours: int, holidays: set[date]) -> datetime:
    """The same point `hours` working hours on, over a Monday-to-Friday week (9:00 to 18:00), skipping the holidays."""
    remaining, t = hours * 3600, start
    while remaining > 0:
        if not _working(t.date(), holidays):
            t = datetime.combine(t.date() + timedelta(days=1), time(9, 0))
            continue
        day_end = datetime.combine(t.date(), time(18, 0))
        if t >= day_end:
            t = datetime.combine(t.date() + timedelta(days=1), time(9, 0))
            continue
        t = max(t, datetime.combine(t.date(), time(9, 0)))
        available = (day_end - t).total_seconds()
        take = min(remaining, available)
        t += timedelta(seconds=take)
        remaining -= take
    return t


def _run(out: Outcome, company: Any) -> None:
    from p2p.formulas.calendar import IST
    from p2p.platform import exception_cases, notifications, tasks, worker

    db = company.db
    check = flow_mrp.proposed_check(company)
    flow_plan.pin(OPENED.date())
    now = OPENED.replace(tzinfo=IST)
    exception_cases.sweep(db, company.slug, now)
    key = f"stock_check_unconfirmed:{check['no']}"
    case = db.execute(
        text(
            "select id, assignee, due_at, escalation_chain from task where case_key = :k"
        ),
        {"k": key},
    ).one()
    flow_plan.check(
        out, case is not None, f"the unconfirmed check {check['no']} has no case"
    )

    days = lib.D(
        db.execute(
            text("select value from app_setting where key = 'case_due_days'")
        ).scalar()
        or "2"
    )
    holiday = _holidays()
    want = _business_hours_later(OPENED, int(days * 9), holiday).replace(tzinfo=IST)
    flow_plan.check(
        out,
        case[2].astimezone(IST) == want,
        f"the case is due {case[2].astimezone(IST):%d %b %H:%M}, {int(days)} working days from 1 Dec 10:00 is {want:%d %b %H:%M}",
    )

    tasks._escalate(
        worker.JobContext(
            id=-1,
            tenant=company.slug,
            payload={"task_id": int(case[0])},
            now=want - timedelta(minutes=1),
        )
    )
    db.expire_all()
    still = db.execute(
        text("select assignee, escalation_level from task where id = :i"),
        {"i": int(case[0])},
    ).one()
    flow_plan.check(
        out,
        int(still[0]) == int(case[1]) and still[1] == 0,
        "the case moved before its deadline",
    )

    person = db.execute(
        text("select code from org_user where lower(email) = lower(:e) and active"),
        {"e": notifications.email_of(int(case[1])) or ""},
    ).scalar()
    manager = flow_plan.manager_of(str(person)) if person else None
    tasks._escalate(
        worker.JobContext(
            id=-1, tenant=company.slug, payload={"task_id": int(case[0])}, now=want
        )
    )
    db.expire_all()
    moved = db.execute(
        text("select assignee, escalation_level, due_at from task where id = :i"),
        {"i": int(case[0])},
    ).one()
    flow_plan.check(
        out,
        int(moved[0]) != int(case[1]) and moved[1] == 1,
        "the case did not escalate at its deadline",
    )
    if manager:
        expected = company.uid(company.email(manager))
        flow_plan.check(
            out,
            int(moved[0]) == expected,
            f"the case moved to {moved[0]}, the manager {manager} is {expected}",
        )
    flow_plan.check(out, moved[2] > want, "the escalated case kept the old deadline")

    flow_plan.confirm_all(
        company
    )  # the store answers what waits; a superseded check is replaced and answered
    done = exception_cases.sweep(db, company.slug, want + timedelta(hours=1))
    row = db.execute(
        text("select status, resolution from task where id = :i"), {"i": int(case[0])}
    ).one()
    flow_plan.check(
        out,
        row[0] == "done" and row[1] == "resolved",
        f"the case is {row[0]}/{row[1]}, not resolved",
    )
    flow_plan.check(
        out,
        done["resolved"] >= 1,
        "the sweep resolved nothing after the check was confirmed",
    )

    out.metrics = {
        "case due": f"{want:%Y-%m-%d %H:%M}",
        "working days": f"{int(days)} x 9 hours",
        "manager": manager or "none",
        "cases resolved": done["resolved"],
    }
