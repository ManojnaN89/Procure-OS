"""Delivery state for an approved purchase order's dispatch email."""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents.autopilot_policy import business_date, policy_in_force
from p2p.masters import suppliers
from p2p.orders import versions
from p2p.platform import audit, notifications, tasks, users, worker
from p2p.platform.sod import Actor
from p2p.sourcing import documents

KIND = "po_dispatch"
BACKOFF = (timedelta(minutes=15), timedelta(hours=1), timedelta(hours=4))


def retry_at(now: datetime, attempt: int, *, uncertain: bool = False) -> datetime | None:
    return now + BACKOFF[attempt - 1] if not uncertain and 1 <= attempt <= len(BACKOFF) else None


def current_mail(db: Session, no: str, version: int) -> dict[str, Any] | None:
    row = (
        db.execute(
            text("""
            select message_id, to_addr, status, last_error, sealed is not null as retryable
            from email_message where linked_type = 'po' and linked_id = :no and po_version = :version
              and job_kind = :kind and status <> 'cancelled' order by id desc limit 1
        """),
            {"no": no, "version": version, "kind": KIND},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def prepare(db: Session, message_id: str, no: str, version: int, actor: Actor) -> None:
    db.execute(
        text("update email_message set job_kind = :kind where message_id = :m"),
        {"kind": KIND, "m": message_id},
    )
    audit.record(db, actor, "po.send_requested", "po", no, after={"version": version, "message_id": message_id})


def may_deliver(db: Session, row: Any, now: datetime) -> str | None:
    """Lock the PO and check the approval and recipient before every transmission."""
    po = db.execute(
        text("select version, status, hold_reason, supplier_code from po where no = :no for update"),
        {"no": row["linked_id"]},
    ).first()
    if po is None or po.version != row["po_version"] or po.status != "approved":
        return "This order version is no longer approved for sending."
    if po.hold_reason:
        return f"The order is on hold: {po.hold_reason}"
    if policy_in_force(db, business_date(now)).po_mode != "local":
        return "The purchase order stage is no longer handled here."
    active = db.execute(text("select status = 'active' from supplier where code = :code"), {"code": po.supplier_code})
    if not active.scalar():
        return "The supplier is no longer active."
    check = documents.check_supplier(db, po.supplier_code, business_date(now))
    if not check.ok:
        return "The supplier cannot be used: " + "; ".join(check.blocking)
    contact = suppliers.order_contact(db, po.supplier_code)
    if not contact or contact[0] != row["to_addr"]:
        return "The supplier's order email address changed. Send the order to the current address."
    return None


def schedule(tenant: str, message_id: str, attempt: int, when: datetime) -> None:
    worker.enqueue(tenant, "email", {"message_id": message_id}, when, key=f"{message_id}:po:{attempt}")


def failed(
    db: Session,
    tenant: str,
    row: Any,
    message_id: str,
    now: datetime,
    reason: str,
    actor: Actor,
    *,
    uncertain: bool = False,
) -> None:
    no, attempt = str(row["linked_id"]), int(row["attempts"]) + 1
    when = retry_at(now, attempt, uncertain=uncertain)
    db.execute(
        text("""
            update email_message set attempts = :attempt, last_error = :reason, po_retry_at = :at,
                status = :status, sealed = case when :uncertain then null else sealed end where id = :id
        """),
        {
            "attempt": attempt,
            "reason": reason,
            "at": when,
            "status": "queued" if when else "failed",
            "uncertain": uncertain,
            "id": row["id"],
        },
    )
    audit.record(
        db,
        actor,
        "po.send_attempt_failed",
        "po",
        no,
        reason=reason,
        after={"attempt": attempt, "message_id": message_id, "retry_at": when},
    )
    if when is not None:
        schedule(tenant, message_id, attempt, when)
        return
    buyer = db.execute(text("select buyer from po where no = :no"), {"no": no}).scalar()
    assignee = notifications.login_of(db, tenant, buyer) or users.first_with_role(db, "Buyer", "Admin")
    with Session(db.connection(), join_transaction_mode="create_savepoint") as writer:
        tasks.create_task(
            writer,
            tenant,
            kind="email_failed",
            title=f"{no} could not be sent: {reason}"[:200],
            assignee=assignee,
            sla_hours=8,
            now=now,
            email=False,
            case_key=f"po-dispatch:{message_id}",
            payload={"message_id": message_id, "linked_type": "po", "ref": no, "reason": reason, "po_dispatch": True},
        )


def mark_sent(db: Session, row: Any, message_id: str, now: datetime, actor: Actor, *, guarded: bool) -> None:
    from p2p.platform import task_lifecycle

    no, version, to = row["linked_id"], row["po_version"], row["to_addr"]
    if not guarded:
        db.execute(
            text("update po set status = 'sent', sent_at = :at, sent_to = :to where no = :no and version = :v"),
            {"no": no, "v": version, "at": now, "to": to},
        )
        versions.mark_sent(db, no, version, to)
        audit.record(
            db, actor, "po.send", "po", no,
            before={"status": "approved"}, after={"status": "sent", "to": to, "version": version},
        )  # fmt: skip
    audit.record(
        db,
        actor,
        "po.send_attempt_succeeded",
        "po",
        no,
        after={"attempt": row["attempts"] + 1, "message_id": message_id},
    )
    tasks.close(db, "email_failed", {"po_dispatch": True, "ref": no}, actor, "The purchase order was emailed.", now=now)
    task_lifecycle.reconcile(db, actor, subject_type="po", ref=no, now=now)
