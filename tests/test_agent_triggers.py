"""WP11: the planning triggers and the monitoring items, and the one case/escalation path they reach people through.

The triggers only tell a person (a task) and never create demand, reserve stock or change a price or a quantity; the
monitoring items are rows of the exceptions screen that the hourly case sweep turns into one case each. The figures a
signal carries are the engine's, checked against the dataset's own truth, and the explanation is the planning
capability's existing grounded note, never a second one.
"""

from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from stock_check_support import confirm_all
from stock_scenarios_support import Run, drop, scenarios

from p2p.agents import autonomy, capabilities, monitoring, planning, triggers
from p2p.formulas.calendar import IST, business_today, pin_today
from p2p.platform import (
    events,
    exception_cases,
    exceptions,
    permissions,
    reference,
    tasks,
    tenants,
    worker,
)
from p2p.platform.sod import user
from p2p.receiving.stock import post_count
from p2p.requests import stock_check


@pytest.fixture
def world(control_db: str) -> Iterator[Any]:
    made: list[Run] = []

    def build(scenario: str, name: str = "apex", upto: str | None = None) -> Run:
        sc = next(s for s in scenarios(name) if s["name"] == scenario)
        r = Run(name)
        made.append(r)
        for st in sc["steps"]:
            r.step(st)
            if upto and st["label"] == upto:
                break
        r.s.rollback()
        return r

    yield build
    for r in made:
        drop(r)


def _pin(day: str) -> None:
    pin_today(date.fromisoformat(day))


def _signals(r: Run) -> list[dict[str, Any]]:
    r.s.rollback()
    return [
        dict(x)
        for x in r.s.execute(
            text("select id, case_key, title, assignee, status, due_at, payload from task where kind = :k order by id"),
            {"k": triggers.KIND},
        ).mappings()
    ]


def _counts(r: Run) -> dict[str, Any]:
    """What a signal may never do: ask for something, order it, or set stock aside."""
    r.s.rollback()
    tables = {
        t: r.s.execute(text(f"select count(*) from {t}")).scalar_one()
        for t in ("request", "request_line", "po", "po_line", "demand_change_case")
    }
    reserved = r.s.execute(text("select coalesce(sum(reserved_qty), 0) from material_request_line")).scalar()
    return {**tables, "reserved": str(reserved)}


def _jobs(r: Run, kind: str) -> int:
    with tenants.control_engine().connect() as c:
        return int(
            c.execute(
                text("select count(*) from job where tenant_slug = :t and kind = :k"),
                {"t": r.slug, "k": kind},
            ).scalar_one()
        )


def _route_signals(r: Run) -> None:
    """What the worker does with each recorded signal: run its route job."""
    r.s.rollback()
    ids = [
        int(x)
        for x in r.s.execute(
            text("select id from event where type = :t order by id"),
            {"t": triggers.SIGNAL_EVENT},
        ).scalars()
    ]
    for event_id in ids:
        events._route_job(
            worker.JobContext(
                id=-1,
                tenant=r.slug,
                payload={"event_id": event_id},
                now=datetime.now(UTC),
            )
        )


# ---- the four planning triggers ------------------------------------------------------------------------------------


def _task(r: Run, key: str) -> dict[str, Any]:
    return next(t for t in _signals(r) if t["case_key"] == key)


def test_a_late_order_feeding_the_plan_is_raised_once_for_the_planner(
    world: Any,
) -> None:
    r = world("T4-overdue", upto="after_ack")
    _pin("2026-12-04")
    before = _counts(r)

    counts = triggers.sweep(r.s, r.slug)

    got = _signals(r)
    keys = [t["case_key"] for t in got]
    assert "po_late:PRO-CKN-2627-00001" in keys and counts["opened"] == len(keys)
    assert {k.split(":")[0] for k in keys} <= set(triggers.KINDS)  # nothing else is raised as a signal
    task = _task(r, "po_late:PRO-CKN-2627-00001")
    assert "PO-CKN-2627-" in task["title"] and "3 Dec 2026" in task["title"] and "PRO-CKN-2627-00001" in task["title"]
    assert permissions.can_anywhere(r.s, int(task["assignee"]), "mrp.run")  # the planner is told
    assert task["status"] == "open" and task["due_at"].astimezone(IST).date() > business_today()
    assert task["payload"]["signal"] == "po_late" and task["payload"]["link"] == "#/plan-tracker"
    assert _counts(r) == before  # nothing was asked for, ordered or set aside

    again = triggers.sweep(r.s, r.slug)  # the same day: the same signals, no further task
    assert again["opened"] == 0 and len(_signals(r)) == len(keys)


def test_the_plan_signal_is_a_case_the_planner_can_see_and_escalates_in_working_days(
    world: Any,
) -> None:
    r = world("T4-overdue", upto="after_ack")
    _pin("2026-12-04")
    triggers.sweep(r.s, r.slug)
    task = _task(r, "po_late:PRO-CKN-2627-00001")

    exception_cases.sweep(r.s, r.slug, datetime.now(UTC))

    case = r.s.execute(
        text("select step, case_key, escalation_chain, due_at from task where id = :i"),
        {"i": task["id"]},
    ).one()
    assert case[0].startswith("Planner: ") and case[1] == "po_late:PRO-CKN-2627-00001"
    assert int(case[2][0]) != int(task["assignee"])  # the planner's manager is the next in the chain
    rows = exceptions.for_user(r.s, int(task["assignee"]), business_today(), reference.calendar_for(r.s))
    row = next(x for x in rows if x["task_id"] == task["id"])
    assert (
        row["kind"] == "po_late"
        and row["task_id"] == task["id"]
        and row["case"]["task_id"] == task["id"]
        and row["next_step"]
    )
    # a person who is not the planner (the buyer) does not act on it; Operations is the planner in Apex
    assert all(x["kind"] != "po_late" or not x["mine"] for x in exceptions.for_user(
        r.s, r.uid("U03"), business_today(), reference.calendar_for(r.s)))  # fmt: skip


def test_the_signal_closes_by_itself_when_the_goods_come(world: Any) -> None:
    r = world("T4-overdue", upto="after_ack")
    _pin("2026-12-04")
    triggers.sweep(r.s, r.slug)
    assert _task(r, "po_late:PRO-CKN-2627-00001")["status"] == "open"

    # the company's Autopilot also restocked the cartons for this production order, and that line is late by 8 Dec
    # too: the signal is the order's, so it stays until every late line has come
    r.step(
        {
            "do": "receive",
            "who": "U02",
            "on": "2026-12-08",
            "args": {"item_code": "RM-01", "qty": "50"},
        }
    )
    still = triggers.sweep(r.s, r.slug)
    assert still["closed"] == 0 and _task(r, "po_late:PRO-CKN-2627-00001")["status"] == "open"

    r.step(
        {
            "do": "receive",
            "who": "U02",
            "on": "2026-12-08",
            "args": {"item_code": "PK-01", "qty": "30"},
        }
    )
    counts = triggers.sweep(r.s, r.slug)

    assert counts["closed"] >= 1
    assert _task(r, "po_late:PRO-CKN-2627-00001")["status"] == "done"


def test_a_person_who_finished_a_signal_that_still_lasts_is_not_told_again(
    world: Any,
) -> None:
    r = world("T4-overdue", upto="after_ack")
    _pin("2026-12-04")
    triggers.sweep(r.s, r.slug)
    task = _task(r, "po_late:PRO-CKN-2627-00001")
    tasks.complete_task(
        r.s,
        int(task["id"]),
        r.uid("U11"),
        now=datetime.combine(business_today(), time(12), tzinfo=IST),
    )

    again = triggers.sweep(r.s, r.slug)

    assert (
        again["opened"] == 0 and _task(r, "po_late:PRO-CKN-2627-00001")["status"] == "done"
    )  # dealt with, not re-raised


def test_a_plan_change_is_told_to_the_planner_once_per_import(world: Any) -> None:
    r = world("A0")
    _pin("2026-11-23")
    import_id = int(r.s.execute(text("select min(id) from demand_import")).scalar_one())
    mr_no = r.mr_of("PRO-CKN-2627-00001")
    r.s.execute(
        text(
            "insert into demand_change (import_id, kind, doc_no, line_key, mr_no, what, before, after, applied_at) "
            "values (:i, 'production_orders', 'PRO-CKN-2627-00001', 'RM-01', :m, array['earlier'], "
            '\'{"need_by": "2026-11-28"}\'::jsonb, \'{"need_by": "2026-11-25"}\'::jsonb, :at)'
        ),
        {"i": import_id, "m": mr_no, "at": datetime(2026, 11, 23, 12, tzinfo=IST)},
    )
    r.s.commit()

    triggers.sweep(r.s, r.slug)

    task = _task(r, f"plan_changed:import-{import_id}")
    assert "earlier" in task["title"] and "PRO-CKN-2627-00001" in task["title"]
    assert task["payload"]["mr_no"] == mr_no and task["payload"]["link"] == "#/demand"
    assert permissions.can_anywhere(r.s, int(task["assignee"]), "mrp.run")
    assert triggers.sweep(r.s, r.slug)["opened"] == 0  # the same import is not news twice


def test_an_item_at_its_level_is_told_to_the_buyer_and_nothing_is_raised(
    world: Any,
) -> None:
    r = world("D1-restock", upto="after_planning")  # RM-01 planned min/max, nothing requested yet
    r.s.execute(text("update location set name = 'Plant, Chakan (Pune)' where code = 'PLT-CKN'"))
    r.s.commit()
    before = _counts(r)

    counts = triggers.sweep(r.s, r.slug)

    task = next(t for t in _signals(r) if t["case_key"] == "below_level:RM-01@PLT-CKN")
    assert counts["opened"] >= 1
    assert permissions.can_anywhere(r.s, int(task["assignee"]), "replenishment.run")
    assert "RM-01" in task["title"] or "Motor" in task["title"]
    assert task["payload"]["qty"] and task["payload"]["next_step"]
    case = next(
        row
        for row in exceptions.for_user(r.s, int(task["assignee"]), business_today(), reference.calendar_for(r.s))
        if row["ref"] == "RM-01@PLT-CKN"
    )
    item = r.s.execute(text("select name from item where code = 'RM-01'")).scalar_one()
    assert (case["title"], case["reason"]) == (f"{item} at Chakan plant", task["payload"]["reason"])
    assert _counts(r) == before  # the trigger never raises the restock request itself


def test_the_need_date_of_the_plan_is_at_risk_after_the_day_with_the_engine_figures(
    world: Any,
) -> None:
    r = world("T4-overdue", upto="after_ack")
    _pin("2026-12-07")  # 3 Dec promised, 5 Dec latest arrival, nothing arrived

    triggers.sweep(r.s, r.slug)

    task = next(t for t in _signals(r) if t["case_key"] == "need_at_risk:PRO-CKN-2627-00001")
    line = task["payload"]["lines"][0]
    assert (line["item_code"], line["at_risk"], line["latest_arrival"]) == (
        "RM-01",
        "50",
        "2026-12-05",
    )
    assert task["payload"]["mr_no"] and "5 Dec 2026" in task["title"]
    assert next(
        t for t in _signals(r) if t["case_key"] == "po_late:PRO-CKN-2627-00001"
    )  # the late order is its own signal


def test_no_explanation_is_asked_for_when_the_planning_capability_is_off(
    world: Any,
) -> None:
    r = world("T4-overdue", upto="after_ack")
    _pin("2026-12-07")
    triggers.sweep(r.s, r.slug)
    _route_signals(r)  # planning.explain is off: the facts, and no model call
    assert _jobs(r, planning.JOB) == 0
    assert r.s.execute(text("select count(*) from planning_note")).scalar_one() == 0


def test_the_signal_asks_for_the_planning_capabilitys_own_grounded_explanation(
    world: Any,
) -> None:
    r = world("T4-overdue", upto="after_ack")
    _pin("2026-12-07")
    autonomy.configure(r.s, user(r.uid("U06")), planning.DECISION, level="auto")

    triggers.sweep(r.s, r.slug)
    _route_signals(r)

    assert _jobs(r, planning.JOB) == 1  # the one explanation job the capability already knows how to run
    r.s.expire_all()
    assert r.s.execute(text("select count(*) from workflow where capability = 'planning'")).scalar_one() == 1


def test_the_trigger_switch_the_kill_switch_and_the_capability_switch_each_stop_the_signals(
    world: Any,
) -> None:
    r = world("T4-overdue", upto="after_ack")
    _pin("2026-12-04")
    admin = user(r.uid("U06"))

    autonomy.configure(r.s, admin, triggers.DECISION, level="off")
    assert triggers.sweep(r.s, r.slug)["opened"] == 0 and _signals(r) == []

    autonomy.configure(r.s, admin, triggers.DECISION, level="auto")
    autonomy.set_kill_switch(r.s, admin, True, "incident")
    counts = triggers.sweep(r.s, r.slug)
    assert counts["opened"] == 0 and counts["stopped"] == len(triggers.signals(r.s))
    assert _signals(r) == []

    autonomy.set_kill_switch(r.s, admin, False, "resolved")
    capabilities.switch_off(r.s, r.slug, admin, "planning", "off for the test")
    assert triggers.sweep(r.s, r.slug)["opened"] == 0 and _signals(r) == []


# ---- the monitoring items -------------------------------------------------------------------------------------------


def test_a_draft_nobody_submitted_reaches_its_owner(world: Any) -> None:
    # the store check confirmed without the submit setting: its requests wait as drafts for the department head
    r = world("A0", upto="reset")
    confirm_all(r.s, user(r.uid("U02")), tenant=r.slug)
    draft, owner = r.s.execute(
        text(
            "select no, owner_code from request where status = 'draft' and owner_code is not null "
            "order by created_at desc, no limit 1"
        )
    ).one()

    # a draft's age counts from the day it was raised (the real day: the database stamps it); look a week later
    raised = r.s.execute(text("select created_at from request where no = :n"), {"n": draft}).scalar_one()
    _pin((raised.astimezone(IST).date() + timedelta(days=7)).isoformat())
    item = next(i for i in monitoring.items(r.s) if i.kind == "draft_request" and i.ref == draft)

    assert (item.act, item.people) == ("request.submit", frozenset({owner}))
    assert "submitted" in item.reason and "working day" in item.reason
    rows = exceptions.for_user(r.s, r.uid(owner), business_today(), reference.calendar_for(r.s))
    row = next(x for x in rows if x["kind"] == "draft_request" and x["ref"] == draft)
    assert row["mine"] and row["next_step"] and row["link"] == f"#/requisitions/{draft}"


def test_a_check_nobody_confirmed_reaches_the_store_and_its_case_escalates(
    world: Any,
) -> None:
    r = world("A0")
    stock_check.propose(r.s, user(r.uid("U02")), tenant=r.slug, trigger="manual")  # asked, not answered
    check = r.s.execute(
        text("select no from stock_check where status = 'proposed' order by id desc limit 1")
    ).scalar_one()

    _pin("2026-11-25")  # one working day later (24 Nov is a holiday)
    assert monitoring.items(r.s)[0].kind == "stock_check_unconfirmed"
    item = next(i for i in monitoring.items(r.s) if i.kind == "stock_check_unconfirmed" and i.ref == check)

    assert (item.ref, item.act) == (check, "material.manage")
    assert "Store" == item.owner and item.see == ("material.manage", "stock.view")
    exception_cases.sweep(r.s, r.slug, datetime.now(UTC))
    case = r.s.execute(
        text("select id, assignee, due_at from task where case_key = :k"),
        {"k": f"stock_check_unconfirmed:{check}"},
    ).one()
    assert permissions.can_anywhere(r.s, int(case[1]), "material.manage")
    due = case[2]
    tasks._escalate(worker.JobContext(id=-1, tenant=r.slug, payload={"task_id": int(case[0])}, now=due))
    r.s.expire_all()
    moved = r.s.execute(
        text("select assignee, escalation_level from task where id = :i"),
        {"i": int(case[0])},
    ).one()
    assert int(moved[0]) != int(case[1]) and moved[1] == 1  # the one escalation path, to the manager


def test_a_check_confirmed_lower_than_the_books_is_a_discrepancy_until_a_second_person_counts_it(
    world: Any,
) -> None:
    r = world("A0")
    stock_check.propose(r.s, user(r.uid("U02")), tenant=r.slug, trigger="manual")
    check_id, check = r.s.execute(
        text("select id, no from stock_check where status = 'proposed' order by id desc limit 1")
    ).one()
    line = next(
        ln
        for ln in r.s.execute(
            text(
                "select mr_line_id, item_code, location_code, usable from stock_check_line "
                "where check_id = :c order by need_by, id"
            ),
            {"c": int(check_id)},
        ).mappings()
        if ln["usable"] > 0
    )
    # a small difference is posted by the check itself; one above the automatic limit waits for a second person
    r.s.execute(
        text(
            "insert into org_setting (key, value) values ('count_auto_value', '1') on conflict (key) do update set value = excluded.value"
        )
    )
    r.s.commit()
    stock_check.correct(
        r.s,
        user(r.uid("U02")),
        int(check_id),
        int(line["mr_line_id"]),
        line["usable"] - 5,
        "two pallets short",
    )
    stock_check.confirm(r.s, user(r.uid("U02")), int(check_id), tenant=r.slug)

    item = next(i for i in monitoring.items(r.s) if i.kind == "stock_discrepancy")

    assert item.ref == check and "two pallets short" in item.reason and item.act == "stock.adjust"
    assert str(r.uid("U02")) in item.not_by  # who confirmed the lower figure cannot be the one who counts it
    post_count(
        r.s,
        r.uid("U01"),
        str(line["item_code"]),
        str(line["location_code"]),
        line["usable"] - 5,
        "counted",
    )
    assert not [i for i in monitoring.items(r.s) if i.kind == "stock_discrepancy"]  # counted: the row is gone
