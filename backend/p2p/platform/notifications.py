"""Notifications: an in-app row for the bell and list, and an email through the outbox (sent by the job worker)."""

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from p2p.platform import email_layout, emails, outbox, public_url, routing, tenants, users, worker
from p2p.platform.control_models import AppUser


def login_of(db: Session, tenant: str, org_code: str | None) -> int | None:
    """The login of a person in the organisation, found by the email on their record."""
    if not org_code:
        return None
    email = db.execute(text("select email from org_user where code = :c and active"), {"c": org_code}).scalar()
    return users.user_id_by_email(tenant, str(email)) if email else None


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
                "insert into notification (user_id, kind, title, body, link) values (:u, :k, :t, :b, :l) returning id"
            ),
            {"u": user_id, "k": kind, "t": title, "b": body, "l": link},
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


def mark_read(db: Session, user_id: int, notification_id: int) -> None:
    db.execute(
        text("update notification set read_at = now() where id = :i and user_id = :u and read_at is null"),
        {"i": notification_id, "u": user_id},
    )
    db.commit()


@worker.register("send_email")
def _send_email_job(ctx: worker.JobContext) -> None:
    """Jobs queued before the outbox (11a.1) carried the whole mail; kept for one release to drain them (OP-5)."""
    with Session(routing.engine_for(ctx.tenant)) as db:
        emails.send_immediately(
            db, ctx.payload["to"], ctx.payload["subject"], ctx.payload["body"],
            html=ctx.payload.get("html"), now=ctx.now, message_id=f"<legacy-email-{ctx.id}@procureos.example>",
        )  # fmt: skip
        db.commit()
