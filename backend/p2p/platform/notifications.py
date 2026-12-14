"""Notifications: an in-app row for the bell and list, and an email through the outbox (sent by the job worker)."""

from datetime import datetime

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_now
from p2p.platform import audit, email_layout, emails, outbox, permissions, public_url, routing, tenants, users, worker
from p2p.platform.control_models import AppUser
from p2p.platform.sod import Actor, user


def login_of(db: Session, tenant: str, org_code: str | None) -> int | None:
    """The working login of a person in the organisation, found by the email on their record (None when either the
    person or the login is inactive)."""
    if not org_code:
        return None
    email = db.execute(text("select email from org_user where code = :c and active"), {"c": org_code}).scalar()
    return users.user_id_by_email(tenant, str(email), active_only=True) if email else None


MANAGER_PERMISSION = "team.reassign"  # what makes someone the purchase manager when no one has the title


def purchase_manager_chain(db: Session, tenant: str, *, never: int | None = None) -> list[int]:
    """Who a stuck purchase task escalates to: the first active person titled Purchase Manager who has a login, else the
    logins whose role may move purchase work between buyers (the Manager role, as the company configures it). Never
    `never` (the task's own owner). Empty when nobody qualifies."""
    for (code,) in db.execute(
        text("select code from org_user where active and lower(designation) = 'purchase manager' order by code")
    ).all():
        uid = login_of(db, tenant, str(code))
        if uid is not None and uid != never:
            return [uid]
    return [uid for uid in sorted(permissions.holders(db, MANAGER_PERMISSION) - {never}) if users.is_active(uid)]


def email_of(user_id: int) -> str | None:
    engine = tenants.control_engine()
    with Session(engine) as s:
        return s.scalar(select(AppUser.email).where(AppUser.id == user_id))


SUBJECT_MAX = 60


def short_subject(title: str, limit: int = SUBJECT_MAX) -> str:
    """A mail subject that fits a phone's list: the title as it is, or cut at a word with an ellipsis."""
    one = " ".join(title.split())
    if len(one) <= limit:
        return one
    cut = one[: limit - 1]
    return (cut.rsplit(" ", 1)[0] if " " in cut[limit // 2 :] else cut).rstrip(" ,.:;-") + "…"


def company_name(db: Session) -> str:
    """The company's short name, for the first line of a mail."""
    name = db.execute(text("select coalesce(short_name, legal_name) from company limit 1")).scalar()
    return str(name or "")


def _joined(body: str, extra: str) -> str:
    """The notification text with the mail-only part after it, a space or a new paragraph between."""
    if not extra or not body or body[-1].isspace() or extra[0].isspace():
        return body + extra
    return f"{body}\n\n{extra}"


def notify(
    db: Session,
    tenant: str,
    user_id: int,
    kind: str,
    title: str,
    body: str = "",
    *,
    link: str | None = None,
    task_id: int | None = None,
    email: bool = True,
    email_extra: str = "",
    commit: bool = True,
) -> int:
    """Add a notification for a user, and its email in the same transaction (platform/outbox.py): the worker sends it,
    so a mail outage never blocks the caller, and a rollback leaves neither. `email_extra` is kept in the encrypted
    mail body. The caller can keep it in its own transaction."""
    nid = int(
        db.execute(
            text(
                "insert into notification (user_id, kind, title, body, link, related_type, related_id) "
                "values (:u, :k, :t, :b, :l, :rt, :ri) returning id"
            ),
            {
                "u": user_id,
                "k": kind,
                "t": title,
                "b": body,
                "l": link,
                "rt": "task" if task_id is not None else None,
                "ri": str(task_id) if task_id is not None else None,
            },
        ).scalar_one()
    )
    if email and (address := email_of(user_id)):
        subject = short_subject(title)
        more = body.strip()
        # the text part keeps the whole title when the subject was cut; the page has it as its heading
        text_body = (more if subject == title else f"{title}\n\n{more}").strip() or title
        secret = _joined(text_body, email_extra)[len(text_body) :]
        page_text = _joined(more, email_extra).strip()
        if link:  # a way into the app: the one button of the mail
            secret += f"\n\n{public_url.url(link)}"
            page_text = f"{page_text}\n\n{public_url.url(link)}".strip()
        outbox.queue_email(
            db,
            to=address,
            subject=subject,
            body=text_body,
            secret=secret,
            user_id=user_id,
            linked_type="notification",
            linked_ref=str(nid),
            html=email_layout.text_email(
                title,
                page_text,
                footer="Sent by ProcureOS.",
                company=company_name(db),
                button_label="Open in ProcureOS",
            ),
        )
    if commit:
        db.commit()
    return nid


def unread(db: Session, user_id: int) -> list[tuple[int, str, str]]:
    rows = db.execute(
        text("select id, kind, title from notification where user_id = :u and read_at is null order by id desc"),
        {"u": user_id},
    )
    return [(int(r[0]), str(r[1]), str(r[2])) for r in rows]


def mark_read(db: Session, user_id: int, notification_id: int) -> bool:
    """Mark a notice in the person's inbox (theirs or the whole company's) read; again changes nothing. False when the
    person has no such notice."""
    found = db.execute(
        text(
            "update notification set read_at = coalesce(read_at, now()) "
            "where id = :i and (user_id = :u or user_id is null) returning id"
        ),
        {"i": notification_id, "u": user_id},
    ).first()
    db.commit()
    return found is not None


def dismiss(db: Session, user_id: int, notification_id: int) -> bool:
    """Dismiss a notice visible in the recipient's inbox. Repeating it is harmless."""
    row = db.execute(
        text("select resolved from notification where id = :id and (user_id = :u or user_id is null) for update"),
        {"id": notification_id, "u": user_id},
    ).first()
    if row and not row.resolved:
        _resolve(db, notification_id, user(user_id), "Dismissed from the inbox.", business_now())
    db.commit()
    return row is not None


def _resolve(db: Session, notification_id: int, actor: Actor, reason: str, now: datetime) -> None:
    changed = db.execute(
        text(
            "update notification set resolved = true, resolved_at = :now where id = :id and not resolved returning id"
        ),
        {"id": notification_id, "now": now},
    ).first()
    if changed:
        audit.record(db, actor, "notification.resolve", "notification", notification_id, reason=reason)


def resolve_task_notices(db: Session, task_id: int, actor: Actor, reason: str, now: datetime) -> None:
    ids = (
        db.execute(
            text("select id from notification where related_type = 'task' and related_id = :id and not resolved"),
            {"id": str(task_id)},
        )
        .scalars()
        .all()
    )
    for notification_id in ids:
        _resolve(db, int(notification_id), actor, reason, now)


def resolve_legacy_stops(db: Session, now: datetime) -> None:
    """Retire old track notices when the stop that produced them has been closed."""
    ids = (
        db.execute(
            text("""
            select n.id from notification n
            join lateral (
                select a.task_id from autopilot_log a
                where a.decision = 'stop' and a.task_id is not null
                  and a.subject_type in ('request', 'rfq', 'po')
                  and n.link = '#/track/' || a.subject_ref and a.occurred_at <= n.created_at
                order by a.id desc limit 1
            ) stop on true
            join task t on t.id = stop.task_id and t.status in ('done', 'cancelled')
            where n.kind = 'autopilot_stop' and n.related_type is null and not n.resolved
            union
            select n.id from notification n
            join lateral (
                select count(*) as lines, bool_and(d.status not in ('held', 'pending')) as cleared
                from autopilot_demand_link l join autopilot_demand_line d on d.id = l.demand_id
                where l.document_type = 'material_request' and l.role = 'origin'
                    and n.link = '#/track/' || l.document_ref
            ) demand on demand.lines > 0 and demand.cleared
            where n.kind = 'autopilot_stop' and n.related_type is null and not n.resolved
        """),
        )
        .scalars()
        .all()
    )
    for notification_id in ids:
        _resolve(db, int(notification_id), audit.SYSTEM, "The work Autopilot stopped on has moved on.", now)


@worker.register("send_email")
def _send_email_job(ctx: worker.JobContext) -> None:
    """Jobs queued before the outbox (11a.1) carried the whole mail; kept for one release to drain them (OP-5)."""
    with Session(routing.engine_for(ctx.tenant)) as db:
        emails.send_immediately(
            db, ctx.payload["to"], ctx.payload["subject"], ctx.payload["body"],
            html=ctx.payload.get("html"), now=ctx.now, message_id=f"<legacy-email-{ctx.id}@procureos.example>",
        )  # fmt: skip
        db.commit()
