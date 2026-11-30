"""Versioned delivery policy and the supplier follow-up entry point."""

from collections.abc import Mapping
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import audit, outbox, tasks
from p2p.platform.sod import Actor

TIMERS = (
    "supplier_ack_due_days",
    "supplier_chase_days",
    "supplier_chase_max",
    "delivery_reminder_before_days",
    "delivery_overdue_after_days",
    "delivery_overdue_every_days",
    "delivery_overdue_max",
)


class PolicyConflict(Exception):
    pass


def policy_in_force(db: Session, on: date) -> dict[str, Any]:
    return dict(
        db.execute(
            text(
                "select * from autopilot_delivery_policy_version where effective_from <= :on "
                "order by effective_from desc, revision desc limit 1"
            ),
            {"on": on},
        )
        .mappings()
        .one()
    )


def publish(
    db: Session, values: Mapping[str, int], *, expected_revision: int, on: date, actor: Actor, reason: str
) -> dict[str, Any]:
    db.execute(text("select pg_advisory_xact_lock(hashtext('autopilot_delivery_policy_version'))"))
    previous = policy_in_force(db, on)
    if previous["revision"] != expected_revision:
        raise PolicyConflict("The delivery policy has changed. Reload it and try again.")
    timers = {key: values.get(key, previous[key]) for key in TIMERS}
    if not reason.strip() or any(
        type(timers[key]) is not int
        or timers[key] < (1 if key in {"supplier_chase_days", "delivery_overdue_every_days"} else 0)
        for key in TIMERS
    ):
        raise ValueError("Enter a reason, positive intervals, and nonnegative maxima.")
    fields = ", ".join(TIMERS)
    parameters = ", ".join(f":{key}" for key in TIMERS)
    saved = dict(
        db.execute(
            text(
                f"insert into autopilot_delivery_policy_version (revision, effective_from, actor, reason, {fields}) "  # noqa: S608
                f"select coalesce(max(revision), 0) + 1, :on, :actor, :reason, {parameters} "
                "from autopilot_delivery_policy_version returning *"
            ),
            {"on": on, "actor": actor.identity, "reason": reason, **timers},
        )
        .mappings()
        .one()
    )
    db.execute(
        text(
            "insert into org_setting (key, value) values (:key, :value) "
            "on conflict (key) do update set value = excluded.value"
        ),
        [{"key": key, "value": str(value)} for key, value in timers.items()],
    )
    audit.record(
        db, actor, "autopilot.delivery_policy", "company", "delivery", before=previous, after=saved, reason=reason
    )
    return saved


def managed(db: Session, on: date) -> bool:
    """An explicit policy takes ownership of automation, including when that policy turns it off."""
    from p2p.agents import autopilot_policy

    policy = autopilot_policy.policy_in_force(db, on)
    return policy.enabled or policy.created_by != "service:migration"


def gate(
    db: Session,
    tenant: str,
    action: str,
    po: dict[str, Any],
    *,
    now: datetime,
    attempt_key: str,
    facts: dict[str, Any],
    case_key: str | None = None,
    obligation: str | None = None,
) -> Mapping[str, Any]:
    from p2p.agents import autopilot

    po_no = str(po["no"])
    decision = autopilot.may_do(
        db,
        tenant,
        action,
        case_key or po_no,
        subject=_subject(po, obligation),
        facts={"current": True, **facts},
        now=now,
        attempt_key=attempt_key,
    )
    return decision if isinstance(decision, Mapping) else vars(decision)


def _subject(po: dict[str, Any], obligation: str | None) -> dict[str, Any]:
    return {
        "type": "po_delivery_group" if obligation else "po",
        "ref": obligation or po["no"],
        "version": int(po["version"]),
        "location": po["ship_to_location"],
    }


def queue_mail(
    db: Session,
    tenant: str,
    po: dict[str, Any],
    decision: Mapping[str, Any],
    message_id: str,
    *,
    now: datetime,
    obligation: str | None = None,
) -> None:
    """Associate the outbox intent with the live gate so the Autopilot handover can hold it."""
    from p2p.agents import autopilot

    record_phase = getattr(autopilot, "record_phase", None)
    if record_phase is not None and decision.get("log_id") is not None:
        record_phase(
            db,
            tenant,
            SimpleNamespace(**decision),
            subject=_subject(po, obligation),
            phase="queued",
            now=now,
            message_ids=(message_id,),
        )


def cancel_ack_mail(db: Session, po_no: str, version: int) -> None:
    ids = (
        db.execute(
            text("""
        select message_id from supplier_chase where po_no = :po and po_version = :v and kind = 'ack'
          and message_id is not null
    """),
            {"po": po_no, "v": version},
        )
        .scalars()
        .all()
    )
    for message_id in ids:
        outbox.cancel(db, message_id, "The supplier acknowledged the order.")


def close_superseded_tasks(db: Session) -> None:
    affected = db.execute(
        text("""
        select distinct p.no, p.version from po p join task t on t.payload->>'po_no' = p.no
        where t.kind in ('late_delivery', 'po_ack_overdue') and t.status in ('open', 'overdue')
          and (t.payload->>'version')::int < p.version
    """)
    ).all()
    for po_no, version in affected:
        close_delivery_tasks(db, po_no, version)


def close_delivery_tasks(db: Session, po_no: str, version: int) -> None:
    mails = (
        db.execute(
            text("""
        select message_id from supplier_chase where po_no = :po and po_version < :v and message_id is not null
        union
        select message_id from delivery_reminder where po_no = :po and po_version < :v and message_id is not null
    """),
            {"po": po_no, "v": version},
        )
        .scalars()
        .all()
    )
    for message_id in mails:
        outbox.cancel(db, message_id, f"Order revised to version {version}.")
    ids = (
        db.execute(
            text("""
        select id from task where kind in ('late_delivery', 'po_ack_overdue') and status in ('open', 'overdue')
          and payload->>'po_no' = :po and (payload->>'version')::int < :version
    """),
            {"po": po_no, "version": version},
        )
        .scalars()
        .all()
    )
    if ids:
        with Session(db.connection(), join_transaction_mode="create_savepoint") as task_db:
            for task in ids:
                tasks.cancel_task(task_db, int(task), reason=f"Order revised to version {version}")


def run_followup(db: Session, tenant: str, *, as_of: date, now: datetime) -> dict[str, Any]:
    from p2p.agents import supplier_comms
    from p2p.orders import delivery_reminders

    ack = supplier_comms.chase_run(db, tenant, as_of=as_of, now=now)
    delivery = delivery_reminders.run(db, tenant, as_of=as_of, now=now)
    return {
        "reminders": [*ack.emailed, *delivery.sent],
        "stops": [*[(po, "no_confirmation") for po in ack.overdue], *ack.tasks, *delivery.stops],
    }


def publish_legacy(db: Session, values: Mapping[str, int], *, on: date, actor: Actor, reason: str) -> dict[str, Any]:
    current = policy_in_force(db, on)
    return publish(db, values, expected_revision=current["revision"], on=on, actor=actor, reason=reason)
