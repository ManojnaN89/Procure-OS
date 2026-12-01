"""Prepare a daily scoped digest and check access again before work is dispatched."""

from datetime import date, datetime, time
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import ai_feed, capabilities
from p2p.agents.ai_insights import Result, WorkerContext, record_trace, result
from p2p.formulas.calendar import IST
from p2p.platform import audit, control_tower, notifications, outbox, permissions, routing, worker
from p2p.platform.sod import Actor

JOB = "ai_digest_dispatch"
_SECTIONS = {
    "Requests": ("request.create", "request.approve"),
    "Buying": ("po.create", "po.approve"),
    "Stores": ("stock.view", "material.manage"),
    "Finance": ("invoice.view", "payment.propose", "payment.approve"),
    "Planning": ("mrp.run",),
}


def _sections(db: Session, uid: int) -> list[str]:
    return [title for title, actions in _SECTIONS.items() if permissions.can_any(db, uid, *actions)]


def _send_at(parameters: dict[str, Any]) -> time:
    try:
        parsed = time.fromisoformat(parameters["send_at"])
    except (KeyError, TypeError, ValueError):
        raise capabilities.AIError(422, "invalid_policy", "Set digest send_at to a company-local time") from None
    if parsed.tzinfo:
        raise capabilities.AIError(422, "invalid_policy", "Set digest send_at without a UTC offset")
    return parsed


def run(db: Session, ctx: WorkerContext, day: date, policy: dict[str, Any], *, now: datetime) -> Result:
    params = policy["parameters"]
    due = datetime.combine(day, _send_at(params), tzinfo=IST)
    output = []
    for uid in capabilities.active_people(ctx.slug):
        current = status(db, uid, day)
        if current["status"] != "none":
            action = "already_queued"
        elif now < due or not _sections(db, uid) or not notifications.email_of(uid):
            action = "skipped"
        else:
            key = f"{uid}:{day}"
            queued = db.execute(
                text("""
                insert into ai_digest_delivery (recipient, business_date, status, outbox_id, policy_revision)
                values (:u, :d, 'queued', :key, :r) on conflict (recipient, business_date) do nothing returning recipient
            """),
                {"u": uid, "d": day, "key": key, "r": policy["revision"]},
            ).scalar()
            action = "queued" if queued is not None else "already_queued"
            if queued is not None:
                audit.record(
                    db,
                    ctx.actor,
                    "ai.digest.queue",
                    "ai_digest_delivery",
                    key,
                    after={"recipient": uid, "business_date": day},
                    rule_version=str(policy["revision"]),
                )
                worker.enqueue(ctx.slug, JOB, {"recipient": uid, "business_date": day}, run_at=now, key=key)
        output.append(
            {
                "recipient_id": uid,
                "business_date": day.isoformat(),
                "status": action,
                "outbox_id": f"{uid}:{day}" if action in {"queued", "already_queued"} else None,
            }
        )
    trace_id = record_trace(db, "digest.daily", ctx.actor, policy, [], "ready", now)
    return result("digest.daily", day, policy, facts=[], items=output, status="ready", trace_id=trace_id)


def status(db: Session, recipient: int, business_date: date) -> dict[str, str]:
    found = db.execute(
        text("""
        select case when e.status = 'sent' then 'sent' when e.status in ('failed', 'cancelled') then 'failed'
                    else d.status end
        from ai_digest_delivery d left join email_message e on e.message_id = d.outbox_id
        where d.recipient = :u and d.business_date = :day
    """),
        {"u": recipient, "day": business_date},
    ).scalar()
    return {"business_date": business_date.isoformat(), "status": found or "none"}


@worker.register(JOB)
def dispatch(ctx: worker.JobContext) -> None:
    uid, day = int(ctx.payload["recipient"]), date.fromisoformat(ctx.payload["business_date"])
    with Session(routing.engine_for(ctx.tenant)) as db:
        capabilities.policy_lock(db, "digest.daily")
        row = db.execute(
            text("""
            select status, outbox_id, policy_revision from ai_digest_delivery
            where recipient = :u and business_date = :day for update
        """),
            {"u": uid, "day": day},
        ).first()
        if row is None:
            # The control job can be claimed before the tenant transaction commits.
            if ctx.created_at and ctx.now - ctx.created_at < outbox.GRACE:
                raise RuntimeError("The digest delivery is awaiting its tenant transaction")
            return
        if row.status != "queued" or row.outbox_id != f"{uid}:{day}":
            return
        policy = capabilities.policy_at(db, "digest.daily", ctx.now.astimezone(IST).date())
        sections = _sections(db, uid) if uid in capabilities.active_people(ctx.tenant) else []
        address = notifications.email_of(uid) if sections else None
        if not policy["enabled"] or not address:
            _failure(db, uid, day, "The digest is disabled or access changed")
        else:
            body = render_digest(db, uid, day, sections)
            message_id = outbox.queue_email(
                db,
                to=address,
                subject="Daily procurement digest",
                body=body,
                linked_type="ai_digest",
                linked_ref=f"{uid}:{day}",
                user_id=uid,
            )
            db.execute(
                text("""
                update ai_digest_delivery set outbox_id = :message where recipient = :u and business_date = :day
            """),
                {"message": message_id, "u": uid, "day": day},
            )
            audit.record(
                db,
                Actor("service", JOB),
                "ai.digest.dispatch",
                "ai_digest_delivery",
                f"{uid}:{day}",
                after={"outbox_id": message_id, "sections": sections},
                rule_version=str(row.policy_revision),
            )
        db.commit()


def _failure(db: Session, uid: int, day: date, reason: str) -> None:
    db.execute(
        text("""
        update ai_digest_delivery set status = 'failed' where recipient = :u and business_date = :day
    """),
        {"u": uid, "day": day},
    )
    audit.record(db, Actor("service", JOB), "ai.digest.cancel", "ai_digest_delivery", f"{uid}:{day}", reason=reason)


def cancel_queued(db: Session, reason: str) -> None:
    pending = db.execute(
        text("""
        select d.recipient, d.business_date, d.outbox_id from ai_digest_delivery d
        left join email_message e on e.message_id = d.outbox_id
        where d.status = 'queued' and (e.status is null or e.status = 'queued')
    """)
    ).all()
    for uid, day, key in pending:
        if key == f"{uid}:{day}" or outbox.cancel(db, key, reason):
            _failure(db, uid, day, reason)


_STAGE_SCOPE = {
    "Requests": (("request_approval", "request"),),
    "Buying": (("sourcing", "request"), ("award", "rfq"), ("po_approval", "po")),
    "Stores": (("awaiting_receipt", "po"),),
}


def render_digest(db: Session, uid: int, day: date, sections: list[str]) -> str:
    lines = [f"Procurement work for {day:%d %B %Y}"]
    for title in sections:
        lines.extend(("", title))
        for stage, subject_type in _STAGE_SCOPE.get(title, ()):
            visible = {
                item.id
                for item in control_tower.stage_items(db, stage)
                if ai_feed.can_read(db, uid, {"type": subject_type, "ref": item.id})
            }
            if visible:
                lines.append(f"{dict(control_tower.STAGES)[stage]}: {len(visible)}")
        if title in {"Finance", "Planning"}:
            lines.append("Review assignments in My work.")
    return "\n".join(lines)
