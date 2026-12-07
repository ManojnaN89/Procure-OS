"""Chasing an approval that waits: one reminder, then escalation, both counted in working days on the business calendar.

When a step opens, a reminder is queued for `approval_reminder_days` working days later (default 1) and the step's task is
due `approval_escalation_days` working days later (default 2). The reminder goes once (approval_step.reminded_at), is
recorded in the audit log, and is skipped when the step was decided meanwhile. At the due time the task moves on
(platform/tasks.py) to the approver's own manager, else to the next approver in the chain, never to the person who asked;
that person may then decide the step too (workflow.on_escalated). Purchase order approval steps are chased the same
way (orders/workflow.py).
"""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import rules
from p2p.formulas.calendar import BusinessCalendar
from p2p.formulas.words import count
from p2p.platform import audit, notifications, reference, routing, settings, worker
from p2p.platform.sod import Actor

REMINDER = Actor("service", "approval-reminder")
STEPS = {"request": ("approval_step", "request_no"), "po": ("po_approval_step", "po_no")}  # the steps of each document


def reminder_days(db: Session) -> Decimal:
    return settings.number(db, "approval_reminder_days", "1")


def escalation_days(db: Session) -> Decimal:
    return settings.number(db, "approval_escalation_days", "2")


def calendar(db: Session) -> BusinessCalendar:
    return reference.calendar_for(db)


def escalation_target(
    db: Session,
    tenant: str,
    no: str,
    round_no: int,
    step: int,
    who: str,
    *,
    document: str = "request",
    never: frozenset[str] = frozenset(),
) -> int | None:
    """The login an approval moves to when it waits too long: the decider's own manager (their nearest active one, even
    when the decider has left), else the next approver in the chain; never the requester (for an order, `never`: the
    people who made it) and never the decider themselves. None when there is nobody (the task then goes overdue)."""
    table, key = STEPS[document]
    manager, following = db.execute(
        text(
            "select (select manager_code from org_user where code = :who), "  # noqa: S608 - a fixed table name
            f"(select approver from {table} where {key} = :n and round = :r and step = :s + 1)"
        ),
        {"n": no, "r": round_no, "s": step, "who": who},
    ).one()
    if document == "request":
        never = never | {str(db.execute(text("select requester from request where no = :n"), {"n": no}).scalar())}
    for person in (rules.active_or_manager(db, manager), following):
        if person and person not in never and person != who:
            login = notifications.login_of(db, tenant, str(person))
            if login is not None:
                return login
    return None


def queue_reminder(
    db: Session, tenant: str, no: str, round_no: int, step: int, opened_at: datetime, *, document: str = "request"
) -> None:
    due = calendar(db).working_days_later(opened_at, reminder_days(db))
    key = "request_no" if document == "request" else "po_no"
    worker.enqueue(tenant, "approval_remind", {key: no, "round": round_no, "step": step}, run_at=due)


def _waiting_step(db: Session, document: str, no: str, round_no: int, step: int) -> dict[str, Any] | None:
    """The step, locked, if it still waits for its decider in the document's current round and was not reminded."""
    if document == "request":
        sql = (
            "select s.id, s.opened_at, s.reminded_at is not null as reminded, s.approver, s.delegate from approval_step s "
            "join request r on r.no = s.request_no where s.request_no = :n and s.round = :r and s.step = :s "
            "and s.status = 'pending' and r.status = 'submitted' and r.approval_round = :r for update of s"
        )
    else:  # an order's step opens with its task, and its one reminder is the audit row
        sql = (
            "select s.id, t.created_at as opened_at, exists (select 1 from audit_event a where a.action = 'po.remind' "
            "and a.entity_id = :n and a.after->>'round' = cast(:r as text) and a.after->>'step' = cast(:s as text)) "
            "as reminded, s.approver, s.delegate from po_approval_step s join po p on p.no = s.po_no "
            "left join task t on t.id = s.task_id where s.po_no = :n and s.round = :r and s.step = :s "
            "and s.status = 'pending' and p.status = 'submitted' and p.approval_round = :r for update of s"
        )
    row = db.execute(text(sql), {"n": no, "r": round_no, "s": step}).mappings().first()
    return None if row is None or row["reminded"] or row["opened_at"] is None else dict(row)


@worker.register("approval_remind")
def _remind(ctx: worker.JobContext) -> None:
    """Runs at the reminder time. Safe to run twice: it reminds once, only while the step still waits."""
    from p2p.approvals import approval_email  # noqa: PLC0415 - the email module reads the workflow

    document = "request" if "request_no" in ctx.payload else "po"
    no = str(ctx.payload["request_no" if document == "request" else "po_no"])
    round_no, step = int(ctx.payload["round"]), int(ctx.payload["step"])
    with Session(routing.engine_for(ctx.tenant)) as db:
        row = _waiting_step(db, document, no, round_no, step)
        if row is None:
            db.rollback()
            return
        days = reminder_days(db)
        due = calendar(db).working_days_later(row["opened_at"], days)
        if ctx.now < due:  # queued early (the step reopened): try again at the right time
            db.rollback()
            worker.enqueue(ctx.tenant, "approval_remind", ctx.payload, run_at=due)
            return
        who = str(row["delegate"] or row["approver"])
        login = notifications.login_of(db, ctx.tenant, who)
        if document == "request":
            db.execute(text("update approval_step set reminded_at = :t where id = :i"), {"t": ctx.now, "i": row["id"]})
        audit.record(
            db, REMINDER, f"{document}.remind", document, no,
            after={"approver": who, "step": step, "round": round_no, "automatic": True, "told": login is not None},
            reason=f"no decision after {count(int(days), 'working day')}",
        )  # fmt: skip
        db.commit()
        if login is None:
            return
        noun, link = (
            ("request", f"#/requisitions/{no}")
            if document == "request"
            else ("purchase order", f"#/purchase-orders/{no}")
        )
        notifications.notify(
            db, ctx.tenant, login, "approval", f"Reminder: {noun} {no} is waiting for you", link=link, email=False
        )
        send = approval_email.send if document == "request" else approval_email.send_po
        send(db, ctx.tenant, no, round_no, step, login, "reminder")
