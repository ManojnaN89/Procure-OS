"""Email in and out, linked to the work it is about.

Outgoing mail carries a plus-address in Reply-To, such as rfq+RFQ-0045@our-domain, so the supplier's reply comes back
tagged with the RFQ. Incoming mail is linked by that tag, or by In-Reply-To / References pointing at a message we
sent. A linked message that matches a case adds a case event.
"""

import email
import json
import re
from datetime import UTC, datetime, timedelta
from email.utils import getaddresses, parseaddr
from hashlib import sha256
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from p2p.config import get_settings
from p2p.formulas import sender_auth
from p2p.formulas.calendar import business_today
from p2p.platform import audit, cases, crypto, email_layout, events, files, mail, outbox, tenants, users, worker
from p2p.platform.control_models import AppUser, Tenant
from p2p.platform.mailbox import ImapMailbox, IncomingMail, Mailbox, MailpitMailbox
from p2p.platform.sod import Actor

TAG = re.compile(r"^(?:RFQ|PO|INV|REQ|PR|GRN|PYR)-[\w-]+$", re.IGNORECASE)
TYPES = {"RFQ": "rfq", "PO": "po", "INV": "invoice", "REQ": "request", "GRN": "grn"}
MAILER = Actor("service", "mailbox")
_QUEUED = "linked_mail_queued"  # Message-IDs queued in a session and not yet tried


def plus_address(kind: str, ref: str, *, tenant: str | None = None) -> str:
    """The address replies should go to: rfq+RFQ-0045@domain."""
    scope = f"+{sha256(tenant.encode()).hexdigest()[:16]}" if tenant else ""
    return f"{kind.lower()}+{ref}{scope}@{get_settings().mail_domain}"


def parse_plus_tag(address: str) -> str | None:
    local = address.split("@", 1)[0]
    _, _, rest = local.partition("+")
    tag = rest.split("+", 1)[0]
    return tag if TAG.fullmatch(tag) else None


def approval_link(db: Session, address: str, tenant: str) -> tuple[str, str, str] | None:
    """A reply to an approval email by its plus address (approval+po.PO-1.1.1.2+<company>@domain): linked type
    'approval' and the step, as the approval email we sent named it. Only this company's address of a mail we sent
    counts, so a reply never reaches another company, and a mail server that lowercases the address changes nothing."""
    addr = parseaddr(address)[1].strip().lower()
    local = addr.split("@", 1)[0]
    kind, _, rest = local.partition("+")
    ref = rest.split("+", 1)[0]
    if kind != "approval" or not ref or addr != plus_address("approval", ref, tenant=tenant).lower():
        return None
    named = db.execute(
        text(
            "select linked_id from email_message where direction = 'out' and linked_type = 'approval' "
            "and lower(reply_to) = :a order by id limit 1"
        ),
        {"a": addr},
    ).scalar()
    return ("approval", str(named), str(named)) if named else None


def _link_from_tag(tag: str | None) -> tuple[str | None, str | None]:
    if not tag:
        return None, None
    prefix = tag.split("-", 1)[0].upper()
    if prefix == "PR":
        return ("request" if re.fullmatch(r"PR-[\w]+-\d{4}-\d+", tag, re.I) else "payment_run"), tag
    if prefix == "PYR":
        return "payment_run", tag
    return TYPES[prefix], tag


def send_linked_email(
    db: Session,
    to: str,
    subject: str,
    body: str,
    *,
    linked_type: str,
    linked_ref: str,
    case_id: int | None = None,
    supplier_code: str | None = None,
    attachments: list[tuple[str, str, bytes]] | None = None,
    document_ids: list[int] | None = None,
    button_label: str = "Open",
    company: str = "",
    send_with_session: bool = True,
    secret: str = "",
    record: str | None = None,
) -> str:
    """Queue an email whose replies will be linked back to the RFQ, PO or invoice. Does not commit: the caller commits it
    together with its own change, then calls `send_queued` (or `commit_and_send`) to send it at once; the `email` job
    retries it if the mail server is down (platform/outbox.py). A rollback drops it. Returns the Message-ID.
    A signed link goes in `secret` (sent after `body`) and the stored copy says `record` instead, as `outbox.queue_email`."""
    message_id = outbox.queue_email(
        db,
        to=to,
        subject=subject,
        body=body,
        secret=secret,
        record=record,
        html=email_layout.text_email(subject, body + secret, company=company, button_label=button_label),
        linked_type=linked_type,
        linked_ref=linked_ref,
        case_id=case_id,
        supplier_code=supplier_code,
        attachments=attachments,
        reply_to=plus_address(linked_type, linked_ref, tenant=outbox.tenant_of(db)),
        document_ids=document_ids,
    )
    if send_with_session:
        db.info.setdefault(_QUEUED, []).append(message_id)
    return message_id


def send_queued(db: Session) -> list[str]:
    """After the caller's commit: send at once the linked mail this session queued (a mail rolled back is not found)."""
    ids: list[str] = db.info.pop(_QUEUED, [])
    if ids:
        outbox.send_now(outbox.tenant_of(db), ids, engine=db.get_bind().engine)
    return ids


def commit_and_send(db: Session) -> list[str]:
    """Commit the caller's work with the mail it queued, then send that mail."""
    db.commit()
    return send_queued(db)


def seal_body(body: str, html: str | None) -> str:
    return crypto.encrypt(json.dumps({"body": body, "html": html}))


def _recipients(
    db: Session, tenant: str, address: str, user_id: int | None, supplier_code: str | None, is_code: bool
) -> list[dict[str, Any]]:
    login = None
    if supplier_code is None and (not is_code or user_id is not None):
        login = users.user_id_by_email(tenant, address)
    if login is not None and (user_id is None or user_id == login):
        return [{"address": address, "user_id": login, "supplier": None, "contact": None}]
    if user_id is not None:
        return []
    contacts = db.execute(
        text(
            "select id, supplier_code from supplier_contact where lower(trim(email)) = :address "
            "and (cast(:supplier as text) is null or supplier_code = :supplier)"
        ),
        {"address": address, "supplier": supplier_code},
    ).all()
    # With no supplier specified, an address shared across suppliers doesn't establish which one the mail is for.
    if len({contact.supplier_code for contact in contacts}) > 1:
        return []
    return [
        {"address": address, "user_id": None, "supplier": contact.supplier_code, "contact": contact.id}
        for contact in contacts
    ]


def keep_copy(
    db: Session,
    email_id: int,
    tenant: str,
    to: str,
    sealed: str,
    *,
    user_id: int | None = None,
    supplier_code: str | None = None,
    is_code: bool = False,
) -> None:
    """Keep the encrypted mail and snapshot who it was addressed to, in the audited send/queue transaction."""
    db.execute(
        text("update email_message set inbox_body = :body, inbox_is_code = :code where id = :id"),
        {"body": sealed, "code": is_code, "id": email_id},
    )
    addresses = sorted({address.strip().lower() for _, address in getaddresses([to]) if "@" in address})
    recipients = [
        {"id": email_id, **recipient}
        for address in addresses
        for recipient in _recipients(db, tenant, address, user_id, supplier_code, is_code)
    ]
    if recipients:
        db.execute(
            text(
                "insert into email_inbox_recipient (email_id, address, user_id, supplier_code, contact_id) "
                "values (:id, :address, :user_id, :supplier, :contact)"
            ),
            recipients,
        )


def send_immediately(
    db: Session,
    to: str,
    subject: str,
    body: str,
    *,
    now: datetime,
    message_id: str | None = None,
    html: str | None = None,
    linked_type: str | None = None,
    linked_ref: str | None = None,
    user_id: int | None = None,
    supplier_code: str | None = None,
    is_code: bool = False,
) -> None:
    """Send mail needed immediately, with its copy in the caller's transaction. The caller commits on success."""
    message_id = message_id or mail.new_message_id()
    sender = mail.sender_address()
    html = html or email_layout.text_email(subject, body)
    email_id = db.execute(
        text(
            "insert into email_message (message_id, direction, from_addr, to_addr, subject, linked_type, linked_id, "
            "status, queued_at, sent_at, attempts) values (:m, 'out', :f, :t, :s, :kind, :ref, 'sent', :at, :at, 1) "
            "on conflict (message_id) do nothing returning id"
        ),
        {"m": message_id, "f": sender, "t": to, "s": subject, "kind": linked_type, "ref": linked_ref, "at": now},
    ).scalar_one_or_none()
    if email_id is None:
        return
    keep_copy(
        db, email_id, outbox.tenant_of(db), to, seal_body(body, html),
        user_id=user_id, supplier_code=supplier_code, is_code=is_code,
    )  # fmt: skip
    audit.record(db, audit.SYSTEM, "email.send", "email", message_id, after={"to": to, "subject": subject})
    mail.send_email(to, subject, body, sender=sender, message_id=message_id, html=html)


def sender_check(db: Session, incoming: IncomingMail) -> dict[str, Any]:
    """Our own mail server's sender authentication of the mail (formulas/sender_auth.py), read once at intake."""
    trusted = db.execute(text("select value from org_setting where key = 'mail_authserv_id'")).scalar()
    try:
        headers = [str(h) for h in email.message_from_bytes(incoming.raw).get_all("Authentication-Results") or []]
    except Exception:  # noqa: BLE001 - a raw copy that cannot be read has no trusted result
        headers = []
    return sender_auth.read(headers, str(trusted or ""), incoming.from_addr)


def _thread(db: Session, incoming: IncomingMail) -> tuple[str | None, str | None, str | None] | None:
    refs = list(dict.fromkeys(incoming.thread_ids()))
    if not refs:
        return None
    row = db.execute(
        text(
            "select linked_type, linked_id, plus_tag from email_message "
            "where direction = 'out' and message_id = any(:r) order by array_position(:r, message_id) limit 1"
        ),
        {"r": refs},
    ).first()
    return (row[0], row[1], row[2]) if row else None


def ingest(
    db: Session,
    tenant: str,
    incoming: IncomingMail,
    *,
    link: tuple[str | None, str | None, str | None] | None = None,
) -> int | None:
    """Store one incoming message, its attachments and the raw copy; link it. Returns None if already stored."""
    if db.execute(text("select 1 from email_message where message_id = :m"), {"m": incoming.message_id}).first():
        return None
    if link is None:
        approval = next((a for a in (approval_link(db, t, tenant) for t in incoming.to_addrs) if a), None)
        tag = next((t for t in map(parse_plus_tag, incoming.to_addrs) if t), None)
        link = approval or ((*_link_from_tag(tag), tag) if tag else _thread(db, incoming))
    linked_type, linked_id, tag = link or (None, None, None)
    case_id = None
    if linked_id:
        case_id = db.execute(text("select id from purchase_case where ref = :r"), {"r": linked_id}).scalar()
    raw_doc = files.save_file(
        db,
        tenant,
        incoming.raw,
        filename="message.eml",
        content_type="message/rfc822",
        doc_type="email_raw",
        uploaded_by=None,
        linked_type="email",
        linked_id=incoming.message_id,
    )
    attachment_ids = [
        files.save_file(
            db,
            tenant,
            data,
            filename=name,
            content_type=ctype,
            doc_type="email_attachment",
            uploaded_by=None,
            linked_type="email",
            linked_id=incoming.message_id,
        ).id
        for name, ctype, data in incoming.attachments
    ]
    auth = sender_check(db, incoming)
    email_id = int(
        db.execute(
            text(
                "insert into email_message (message_id, in_reply_to, direction, from_addr, to_addr, subject, body_text, sent_at, "
                "plus_tag, linked_type, linked_id, case_id, raw_document_id, attachment_ids, received_on, auth) values (:m, :r, 'in', "
                ":f, :t, :s, :b, :n, :tag, :lt, :li, :c, :rd, cast(:a as jsonb), :on, cast(:auth as jsonb)) returning id"
            ),
            {
                "m": incoming.message_id,
                "r": incoming.in_reply_to,
                "f": incoming.from_addr,
                "t": ", ".join(incoming.to_addrs),
                "s": incoming.subject,
                "b": incoming.body[:100_000],
                "n": incoming.sent_at,
                "tag": tag,
                "lt": linked_type,
                "li": linked_id,
                "c": case_id,
                "rd": raw_doc.id,
                "a": json.dumps(attachment_ids),
                "on": business_today(),  # the day we stored it: a quote's receipt date, never the sender's Date header
                "auth": json.dumps(auth),
            },
        ).scalar_one()
    )
    audit.record(
        db,
        MAILER,
        "email.receive",
        "email",
        incoming.message_id,
        after={
            "from": incoming.from_addr,
            "subject": incoming.subject,
            "linked": linked_id,
            "attachments": len(attachment_ids),
            "auth_verdict": auth["verdict"],
        },
    )
    if case_id:
        cases.log_event(
            db,
            int(case_id),
            "email_received",
            MAILER,
            {"email_id": email_id, "from": incoming.from_addr, "subject": incoming.subject},
        )
    events.emit(
        db, "email.received", incoming.message_id, source="mailbox", payload={"email_id": email_id, "linked_type": linked_type, "to": incoming.to_addrs},
        occurred_at=incoming.sent_at, inline=True,
    )  # fmt: skip
    db.commit()
    return email_id


# The job that reads each kind of incoming mail (by what it is linked to, or the mailbox it came to).
@events.route("email.received")
def _route_email(db: Session, tenant: str, ev: events.EventRow) -> None:
    """A stored mail goes to the one capability that reads it; a mail for nobody stays stored and nothing else."""
    email_id, linked_type, to_addrs = int(ev.payload["email_id"]), ev.payload.get("linked_type"), ev.payload["to"]
    if linked_type == "rfq":
        from p2p.sourcing import replies  # noqa: PLC0415

        kind = "read_counter_offer_reply" if replies.is_counter_offer_reply(db, email_id) else "read_supplier_reply"
    elif linked_type == "approval":
        kind = "approval_reply"  # an approver's answer to an approval email (approvals/email_reply.py)
    elif linked_type == "po":
        kind = "supplier_message"  # a supplier's mail about an order: the supplier communication agent reads it
    elif linked_type is None and _to_invoice_mailbox(db, to_addrs):
        kind = "read_invoice_email"  # a supplier's invoice: read into a draft
    elif linked_type is None and _to_request_mailbox(db, to_addrs):
        kind = "intake_email"  # a colleague's request: the intake agent drafts it
    else:
        return
    worker.enqueue(tenant, kind, {"email_id": email_id}, key=f"email:{email_id}")


def _to_invoice_mailbox(db: Session, to_addrs: list[str]) -> bool:
    from p2p.invoices import reading  # noqa: PLC0415 - reading imports this layer's neighbours

    return reading.is_invoice_mailbox(db, to_addrs)


def _to_request_mailbox(db: Session, to_addrs: list[str]) -> bool:
    box = db.execute(text("select value from org_setting where key = 'request_mailbox'")).scalar()
    if not box:
        return False
    return str(box).strip().lower() in {parseaddr(a)[1].strip().lower() for a in to_addrs}


def _mailpit_link(
    db: Session, tenant: str, incoming: IncomingMail, inboxes: set[str]
) -> tuple[str | None, str | None, str | None] | None:
    """Mailpit is shared. Ownership must come from a local thread or a tenant address."""
    if (thread := _thread(db, incoming)) is not None:
        return thread
    recipients = {parseaddr(a)[1].strip().lower() for a in incoming.to_addrs}
    for address in recipients:
        if (approval := approval_link(db, address, tenant)) is not None:
            return approval
        tag = parse_plus_tag(address)
        linked_type, _ = _link_from_tag(tag)
        if not tag or not linked_type or address != plus_address(linked_type, tag, tenant=tenant).lower():
            continue
        row = db.execute(
            text(
                "select linked_type, linked_id, plus_tag from email_message where direction = 'out' "
                "and lower(reply_to) = :address and status = 'sent' limit 1"
            ),
            {"address": address},
        ).first()
        if row:
            return row[0], row[1], row[2]
    return (None, None, None) if recipients & inboxes else None


def poll(db: Session, tenant: str, mailbox: Mailbox) -> int:
    """Store new mail for this company. An IMAP mailbox already has its own folder and login."""
    incoming = mailbox.fetch_new()
    if not isinstance(mailbox, MailpitMailbox):
        return sum(1 for message in incoming if ingest(db, tenant, message) is not None)
    inboxes = set(
        db.execute(
            text(
                "select lower(trim(value)) from org_setting where key in ('request_mailbox', 'invoice_receipt_mailbox') "
                "and value <> '' union select lower(trim(email)) from org_user where email is not null and active is not false"
            )
        ).scalars()
    )
    with Session(tenants.control_engine()) as control:
        inboxes.update(control.scalars(select(AppUser.email).join(Tenant).where(Tenant.slug == tenant, AppUser.active)))
    return sum(
        1
        for message in incoming
        if (link := _mailpit_link(db, tenant, message, inboxes)) is not None
        and ingest(db, tenant, message, link=link) is not None
    )


def configured_mailbox() -> Mailbox:
    s = get_settings()
    if s.imap_host:
        return ImapMailbox(s.imap_host, s.imap_user, s.imap_password, s.imap_folder)
    return MailpitMailbox(s.mailpit_url)


POLL_JOB = "mailbox_poll"
POLL_EVERY = 60  # seconds between two reads of the mailbox


def schedule_poll(tenant: str) -> int | None:
    """Start the mailbox reading of a company: the job renews itself, so one waiting job is all it ever needs (None
    when one is already waiting or running)."""
    return worker.enqueue_unique(tenant, POLL_JOB, {"every": POLL_EVERY}, datetime.now(UTC))


@worker.register(POLL_JOB)
def _poll_job(ctx: worker.JobContext) -> None:
    """Poll once, then schedule the next poll. A failure is retried by the worker without losing the schedule."""
    from p2p.platform import routing  # noqa: PLC0415

    try:
        with Session(routing.engine_for(ctx.tenant)) as db:
            poll(db, ctx.tenant, configured_mailbox())
    finally:
        every = int(ctx.payload.get("every", POLL_EVERY))
        worker.enqueue_unique(ctx.tenant, POLL_JOB, ctx.payload, ctx.now + timedelta(seconds=every), exclude_id=ctx.id)
