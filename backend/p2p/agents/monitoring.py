"""The monitoring capability's rules (task 11.3): the plain things that are stuck and must reach a person.

Four items, found by rule and never by a model: a stock check nobody confirmed, a check the store confirmed lower than
the books (a discrepancy nobody counted), a draft request nobody submitted, and a background job that failed. Nothing is
written here: each item is a row of the exceptions screen by the same shape every other stuck item has, so the hourly
case sweep (`platform/exception_cases.py`) gives it one case, an owner, a deadline counted in working days on the
business calendar and the one manager escalation path â€” the same path an approval or a demand change takes, never a
second one. The item goes away when the cause does and the sweep then completes the case by itself.

The failed job is already a case (`task` kind `job_failed`, opened by the worker's last attempt,
`platform/exception_cases.py::open_job_failure`, shown by `exceptions._job_failed`); monitoring reuses it and does not
raise a second one. No agent per item: this is the monitoring capability's whole rule set, one module.

The `monitoring` capability's switch (`agents/capabilities.py`) governs its model work, of which there is none yet; its
rows are plain data like the alerts, so a company can use them with the capability off.
"""

import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents.ai_insights import WorkerContext
from p2p.formulas.calendar import IST, BusinessCalendar, business_today
from p2p.formulas.kpis import working_days_between
from p2p.formulas.money import format_inr
from p2p.formulas.words import count
from p2p.platform import reference, settings
from p2p.platform.routing import TenantContext

log = logging.getLogger(__name__)
KINDS = ("draft_request", "stock_check_unconfirmed", "stock_discrepancy")
UNCONFIRMED_DAYS = "1"  # a check nobody answered within a working day
DRAFT_DAYS = "2"  # a draft nobody submitted within two working days


@dataclass(frozen=True)
class Item:
    """One stuck thing, in the shape the exceptions screen shows: who acts, what they do, and since when."""

    kind: str
    ref: str
    reason: str
    owner: str
    next_step: str
    since: date
    link: str
    act: str | None = None
    people: frozenset[str] = frozenset()
    not_by: frozenset[str] = frozenset()
    see: tuple[str, ...] = field(default_factory=tuple)


def _waited(since: date, today: date, calendar: BusinessCalendar) -> int:
    return working_days_between(since, today, calendar)


def _unconfirmed_checks(
    db: Session, today: date, calendar: BusinessCalendar, *, wait: int | None = None
) -> Iterator[Item]:
    """A check the store was asked to answer and has not: the stock stays unreserved and nothing is bought."""
    days = wait if wait is not None else settings.number(db, "stock_check_due_days", UNCONFIRMED_DAYS)
    for r in db.execute(
        text(
            "select c.no, c.mr_no, c.as_of, m.location_code, m.order_no, m.source_kind, "
            "(select count(*) from stock_check_line l where l.check_id = c.id and l.uncovered > 0) as short "
            "from stock_check c join material_request m on m.no = c.mr_no where c.status = 'proposed' order by c.no"
        )
    ).mappings():
        if _waited(r["as_of"], today, calendar) < days:
            continue
        yield Item(
            "stock_check_unconfirmed", str(r["no"]),
            f"Stock check {r['no']} for {r['order_no'] or r['mr_no']} at {r['location_code']} has waited "
            f"{count(_waited(r['as_of'], today, calendar), 'working day')} for the store: "
            f"{count(int(r['short']), 'line')} would be short",
            "Store", "Confirm the check, or correct what the shelf really holds and confirm it",
            r["as_of"], f"#/store-check/{r['no']}", act="material.manage",
            see=("material.manage", "stock.view"), people=frozenset(),
        )  # fmt: skip


def _discrepancies(db: Session, today: date, calendar: BusinessCalendar) -> Iterator[Item]:
    """A check the store confirmed with a correction: the shelf held less than the books, and nobody has counted it.
    A stock count by a second person is the only thing that changes a balance (`receiving/stock.post_count`), so the row
    lasts only until a count of that item at that place is posted on or after the day the check was taken."""
    for r in db.execute(
        text(
            "select c.no, c.mr_no, m.location_code, c.as_of, c.confirmed_by, c.correction_reason, m.order_no, "
            "(select string_agg(distinct l.item_code, ', ' order by l.item_code) from stock_check_line l "
            " where l.check_id = c.id and l.counted_qty is not null) as items, "
            "(select string_agg(distinct l.counted_qty::text, ', ') from stock_check_line l "
            " where l.check_id = c.id and l.counted_qty is not null) as counted "
            "from stock_check c join material_request m on m.no = c.mr_no "
            "where c.status = 'corrected' order by c.no"
        )
    ).mappings():
        counted_since = db.execute(
            text(
                "select 1 from stock_movement mv where mv.type = 'adjust' and mv.ref_doc = 'stock count' "
                "and mv.location_code = :l and mv.item_code = any(string_to_array(:i, ', ')) and mv.date >= :d limit 1"
            ),
            {"l": r["location_code"], "i": r["items"], "d": r["as_of"]},
        ).first()
        if counted_since is not None:
            continue  # a person counted the shelf: the books are right again
        who = str(r["confirmed_by"] or "")
        not_by = frozenset({who.split(":")[1]}) if who.startswith("user:") else frozenset()
        yield Item(
            "stock_discrepancy", str(r["no"]),
            f"Stock check {r['no']} at {r['location_code']} found less than the books for {r['items']} "
            f"(counted {r['counted']}): {r['correction_reason'] or 'no reason given'}; nobody has counted it since",
            "Store (not who confirmed the check)", "Count the shelf and post the count, or send it to the store manager",
            r["as_of"], f"#/store-check/{r['no']}", act="stock.adjust",
            see=("stock.view", "stock.adjust", "material.manage"), not_by=not_by,
        )  # fmt: skip


def _drafts(db: Session, today: date, calendar: BusinessCalendar, *, wait: int | None = None) -> Iterator[Item]:
    """A draft request nobody submitted: a restock the platform raised for its owner, or a request a person started.
    The owner is the person the request names, so a platform draft reaches the person who answers for it."""
    days = wait if wait is not None else settings.number(db, "draft_age_days", DRAFT_DAYS)
    for r in db.execute(
        text(
            "select r.no, r.created_at, r.total_value, r.ship_to_location, r.source_ref, "
            "coalesce(r.owner_code, r.requester) as person, "
            "(select count(*) from request_line l where l.request_no = r.no and l.status <> 'cancelled') as lines "
            "from request r where r.status = 'draft' order by r.created_at, r.no"
        )
    ).mappings():
        since = r["created_at"].astimezone(IST).date()
        if _waited(since, today, calendar) < days:
            continue
        person = str(r["person"] or "")
        yield Item(
            "draft_request", str(r["no"]),
            f"Draft request {r['no']} ({count(int(r['lines']), 'line')}, value {format_inr(r['total_value'])}) "
            f"has waited {count(_waited(since, today, calendar), 'working day')} to be submitted",
            "Its owner", "Submit it for approval, change it, or cancel it",
            since, f"#/requisitions/{r['no']}", act="request.submit",
            see=("request.view", "request.create", "request.submit"),
            people=frozenset({person}) if person else frozenset(),
        )  # fmt: skip


DETECTORS = (_unconfirmed_checks, _discrepancies, _drafts)


def items(db: Session, today: date | None = None, calendar: BusinessCalendar | None = None) -> list[Item]:
    """Every monitoring item of the company today. Read only; one broken rule never hides the others."""
    today = today or business_today()
    calendar = calendar or reference.calendar_for(db)
    out: list[Item] = []
    for detect in DETECTORS:
        try:
            out.extend(detect(db, today, calendar))
        except Exception:  # noqa: BLE001 - the exceptions screen must not fail for one rule
            db.rollback()
            log.warning("monitoring rule %s failed", detect.__name__, exc_info=True)
    return out


def _monitor_cases(db: Session, day: date, calendar: BusinessCalendar, wait: int) -> list[Any]:
    from p2p.platform.exceptions import Stuck  # noqa: PLC0415

    items = [
        *_unconfirmed_checks(db, day, calendar, wait=wait),
        *_discrepancies(db, day, calendar),
        *_drafts(db, day, calendar, wait=wait),
    ]
    return [
        Stuck(
            kind=s.kind,
            ref=s.ref,
            link=s.link,
            reason=s.reason,
            owner=s.owner,
            next_step=s.next_step,
            since=s.since,
            act=s.act,
            people=s.people,
            see=s.see,
            not_by=s.not_by,
        )
        for s in items
        if day >= calendar.add_working_days(s.since, wait)
    ]


def run_ai(db: Session, ctx: WorkerContext, day: date, policy: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    from p2p.agents import ai_insights, capabilities  # noqa: PLC0415
    from p2p.platform import audit, exception_cases, tasks, worker  # noqa: PLC0415
    from p2p.platform.rows import rows  # noqa: PLC0415

    params = policy["parameters"]
    wait = capabilities.int_param(params, "wait_days", minimum=0)
    delay = capabilities.int_param(params, "escalate_days")
    calendar = reference.calendar_for(db)
    output = []
    for row in _monitor_cases(db, day, calendar, wait):
        key = exception_cases._key(row)
        existing = rows(
            db,
            """
            select id, assignee, status, due_at, escalation_chain, escalation_level
            from task where case_key = :key order by id desc limit 1
        """,
            key=key,
        )
        if existing:
            task = existing[0]
            if (
                task["status"] == "open"
                and now >= task["due_at"]
                and task["escalation_level"] < len(task["escalation_chain"])
            ):
                tasks._escalate(worker.JobContext(0, ctx.slug, {"task_id": task["id"]}, now))
                current = rows(db, "select assignee, escalation_level from task where id = :i", i=task["id"])[0]
                escalated = current["escalation_level"] > task["escalation_level"]
                output.append(
                    {
                        "task_id": task["id"],
                        "action": "escalated" if escalated else "unchanged",
                        "owner_id": current["assignee"],
                    }
                )
            else:
                output.append({"task_id": task["id"], "action": "unchanged", "owner_id": task["assignee"]})
            continue
        owner, _ = exception_cases.assignee(db, ctx.slug, row)
        task_id = tasks.create_task(
            db,
            ctx.slug,
            kind="exception",
            title=row.reason[:200],
            assignee=owner,
            sla_hours=calendar.hours_per_day * Decimal(delay),
            escalation_chain=exception_cases._manager_chain(db, ctx.slug, owner),
            payload={"kind": row.kind, "ref": row.ref, "link": row.link, "reason": row.reason},
            actor=ctx.actor,
            now=now,
            email=False,
            calendar=calendar,
            case_key=key,
            step=row.owner,
        )
        audit.record(
            db,
            ctx.actor,
            "ai.monitor.route",
            "task",
            task_id,
            after={"case_key": key, "owner": owner},
            rule_version=str(policy["revision"]),
        )
        output.append({"task_id": task_id, "action": "routed", "owner_id": owner})
    trace_id = ai_insights.record_trace(db, "monitor.stuck", ctx.actor, policy, [], "ready", now)
    return ai_insights.result("monitor.stuck", day, policy, facts=[], items=output, status="ready", trace_id=trace_id)


def page_ai(db: Session, ctx: TenantContext, after_id: int, limit: int) -> dict[str, Any]:
    from p2p.agents import ai_feed  # noqa: PLC0415
    from p2p.platform.rows import rows  # noqa: PLC0415

    found = rows(
        db,
        """
        select id, case_key, assignee, due_at, payload, escalation_level,
               (select max(at) from audit_event where entity = 'task' and entity_id = t.id::text
                   and action = 'task.escalate') as escalated_at
        from task t where id > :after and case_key is not null
        and (assignee = :uid or escalation_chain @> cast(:chain as jsonb))
        and status in ('open', 'overdue') and payload->>'kind' = any(:kinds) order by id
    """,
        after=after_id,
        uid=ctx.user_id,
        chain=f"[{ctx.user_id}]",
        kinds=list(KINDS),
    )
    visible = []
    for task in found:
        payload = task["payload"]
        kind, ref = payload.get("kind"), payload.get("ref")
        if kind == "draft_request":
            subject = {"type": "request", "ref": ref}
        else:
            mr_no = db.execute(text("select mr_no from stock_check where no = :n"), {"n": ref}).scalar()
            if mr_no is None:
                continue
            subject = {"type": "material_request", "ref": mr_no}
        if ai_feed.can_read(db, ctx.user_id, subject):
            visible.append(task)
            if len(visible) > limit:
                break
    items = [
        {
            "id": r["id"],
            "task_id": r["id"],
            "case_key": r["case_key"],
            "owner_id": r["assignee"],
            "due_on": r["due_at"].astimezone(IST).date().isoformat(),
            "escalated_at": r["escalated_at"].isoformat() if r["escalated_at"] else None,
            "reason_code": (r["payload"] or {}).get("kind"),
        }
        for r in visible[:limit]
    ]
    return {"items": items, "next_after_id": items[-1]["id"] if len(visible) > limit else None}
