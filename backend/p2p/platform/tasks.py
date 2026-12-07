"""Human tasks with an SLA and an escalation chain.

A task has an assignee, a due time counted on the business calendar (FR41), and a chain of people to escalate to.
When the due time passes and the task is still open, a worker job moves it to the next person, resets the clock and
tells both people. When the chain is used up the task is marked overdue and the last person is told.
"""

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import BusinessCalendar, business_now, sla_due
from p2p.platform import audit, cases, notifications, reference, routing, worker
from p2p.platform.sod import Actor


def _calendar(db: Session) -> BusinessCalendar:
    return reference.calendar_for(db)


def create_task(
    db: Session,
    tenant: str,
    *,
    kind: str,
    title: str,
    assignee: int,
    sla_hours: Decimal | int | str,
    escalation_chain: list[int] | None = None,
    case_id: int | None = None,
    payload: dict[str, Any] | None = None,
    actor: Actor = audit.SYSTEM,
    now: datetime | None = None,
    email_note: str = "",
    email: bool = True,
    calendar: BusinessCalendar | None = None,
    case_key: str | None = None,
    step: str | None = None,
    notification_title: str | None = None,
) -> int:
    """Open a task; its due time is counted on `calendar` (a place's own working days), else the default calendar.

    `case_key` makes it the one open case of a stuck item (block 11): a second open task for the key is refused by the
    unique index and the existing one is returned.
    """
    now = now or datetime.now(UTC)
    due = sla_due(now, sla_hours, calendar or _calendar(db))
    created = db.execute(
        text(
            "insert into task (case_id, kind, title, assignee, sla_hours, due_at, escalation_chain, payload, "
            "created_at, case_key, step) values (:c, :k, :t, :a, :h, :d, cast(:ch as jsonb), cast(:p as jsonb), :n, "
            ":ck, :st) on conflict (case_key) where case_key is not null and status in ('open', 'overdue') "
            "do nothing returning id"
        ),  # created_at is the moment the due time is counted from, not the transaction's start
        {
            "n": now,
            "c": case_id,
            "k": kind,
            "t": title,
            "a": assignee,
            "h": Decimal(str(sla_hours)),
            "d": due,
            "ch": json.dumps(escalation_chain or []),
            "p": json.dumps(payload, default=str) if payload else None,
            "ck": case_key,
            "st": step,
        },
    ).scalar()
    if created is None:
        found = db.execute(
            text("select id from task where case_key = :k and status in ('open', 'overdue')"), {"k": case_key}
        ).scalar()
        if found is None:
            raise ValueError(f"the task for case {case_key} could not be opened")
        created = found
    task_id = int(created)
    existing = db.execute(
        text("select 1 from audit_event where action = 'task.create' and entity = 'task' and entity_id = :i"),
        {"i": str(task_id)},
    ).first()
    if existing:  # the case was already open: nothing new was written
        return task_id
    audit.record(db, actor, "task.create", "task", task_id, after={"assignee": assignee, "due_at": due, "kind": kind})
    if case_id:
        cases.log_event(db, case_id, "task_created", actor, {"task_id": task_id, "assignee": assignee})
    db.commit()
    notifications.notify(
        db,
        tenant,
        assignee,
        "task",
        notification_title or f"New task: {title}",
        f"Due {due:%d %b %Y %H:%M}.",
        task_id=task_id,
        email_extra=email_note,
        email=email,
    )
    worker.enqueue(tenant, "task_escalate", {"task_id": task_id}, run_at=due)
    return task_id


def close(
    db: Session, kind: str, subject: dict[str, Any], actor: Actor, reason: str, *, now: datetime | None = None
) -> int:
    """Close all open tasks owned by this subject in the caller's transaction."""
    ids = (
        db.execute(
            text(
                "select id from task where kind = :kind and payload @> cast(:subject as jsonb) "
                "and status in ('open', 'overdue') order by id for update"
            ),
            {"kind": kind, "subject": json.dumps(subject)},
        )
        .scalars()
        .all()
    )
    return sum(complete_task(db, int(i), None, actor=actor, reason=reason, now=now, commit=False) for i in ids)


def complete_task(
    db: Session,
    task_id: int,
    user_id: int | None,
    *,
    now: datetime | None = None,
    commit: bool = True,
    reason: str | None = None,
    actor: Actor | None = None,
) -> bool:
    """Complete an open task once, recording why it ended when supplied."""
    now = now or business_now()
    who = actor or (Actor("user", str(user_id)) if user_id is not None else audit.SYSTEM)
    completed_by = int(who.id) if who.kind == "user" and str(who.id).isdigit() else user_id
    updated = db.execute(
        text(
            "update task set status = 'done', completed_at = :n, completed_by = :u "
            "where id = :i and status in ('open', 'overdue') returning id"
        ),
        {"n": now, "u": completed_by, "i": task_id},
    ).first()
    if updated:
        audit.record(db, who, "task.complete", "task", task_id, reason=reason)
        if reason:
            notifications.resolve_task_notices(db, task_id, who, reason, now)
    if commit:
        db.commit()
    return updated is not None


def cancel_task(db: Session, task_id: int, user_id: int | None = None, *, reason: str = "") -> None:
    """A task that is no longer needed (the request it was about was taken back or cancelled)."""
    updated = db.execute(
        text("update task set status = 'cancelled' where id = :i and status in ('open', 'overdue') returning id"),
        {"i": task_id},
    ).first()
    if updated:
        audit.record(
            db, Actor("user", str(user_id)) if user_id is not None else audit.SYSTEM, "task.cancel", "task", task_id,
            reason=reason or None,
        )  # fmt: skip
    db.commit()


@worker.register("task_escalate")
def _escalate(ctx: worker.JobContext) -> None:
    """Runs at the task's due time. Safe to run twice: it does nothing unless the task is open and really overdue."""
    task_id = int(ctx.payload["task_id"])
    with Session(routing.engine_for(ctx.tenant)) as db:
        row = db.execute(
            text(
                "select status, due_at, assignee, escalation_chain, escalation_level, sla_hours, title, case_id, kind, "
                "payload from task where id = :i for update"
            ),
            {"i": task_id},
        ).first()
        if row is None or row[0] != "open" or row[1] > ctx.now:
            db.rollback()
            return
        _status, _due, assignee, chain, level, sla_hours, title, case_id, kind, payload = row
        system = Actor("service", "escalation")
        if level >= len(chain):
            db.execute(text("update task set status = 'overdue' where id = :i"), {"i": task_id})
            audit.record(db, system, "task.overdue", "task", task_id, before={"assignee": assignee})
            db.commit()
            notifications.notify(
                db, ctx.tenant, assignee, "task_overdue", f"Overdue, no one left to escalate to: {title}"
            )
            return
        new_assignee = int(chain[level])
        place = (payload or {}).get("calendar_location")  # a task counted on a place's own working days stays on them
        due = sla_due(ctx.now, sla_hours, reference.calendar_for_location(db, place) if place else _calendar(db))
        db.execute(
            text("update task set assignee = :a, escalation_level = :l, due_at = :d where id = :i"),
            {"a": new_assignee, "l": level + 1, "d": due, "i": task_id},
        )
        audit.record(
            db,
            system,
            "task.escalate",
            "task",
            task_id,
            before={"assignee": assignee},
            after={"assignee": new_assignee, "due_at": due},
        )
        if case_id:
            cases.log_event(
                db, int(case_id), "task_escalated", system, {"task_id": task_id, "from": assignee, "to": new_assignee}
            )
        if kind == "approval":  # the person it moves to must be able to decide it too
            from p2p.approvals import workflow  # noqa: PLC0415 - the approvals use this module
            from p2p.orders import workflow as po_workflow  # noqa: PLC0415 - the orders use this module

            escalated = po_workflow.on_escalated if "po_no" in (payload or {}) else workflow.on_escalated
            escalated(db, ctx.tenant, task_id, new_assignee)
        db.commit()
        notifications.notify(
            db, ctx.tenant, new_assignee, "task_escalated", f"Escalated to you: {title}", f"Due {due:%d %b %Y %H:%M}.",
            email=kind != "approval",  # an approval sends its own email, with the request and the links
        )  # fmt: skip
        notifications.notify(
            db, ctx.tenant, int(assignee), "task_escalated", f"Task moved on to the next person: {title}"
        )
        worker.enqueue(ctx.tenant, "task_escalate", {"task_id": task_id}, run_at=due)
