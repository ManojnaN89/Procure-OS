"""The emailed link a new supplier fills its registration form on (supplier onboarding, owner 12 Dec).

A link names one invitation. It is signed (platform/signing.py, its own key), expires after 14 days and works once: the
first form that is accepted marks it used. "Ask for more" issues a fresh link and the older ones stop working. Opening
the page changes nothing. The token carries the company; no link can read or write another supplier's data.
"""

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import audit, email_layout, outbox, public_url
from p2p.platform.signing import SignatureError, Signer
from p2p.platform.sod import Actor

EXPIRES = timedelta(days=14)
SIGNER = Signer("supplier-registration")


class LinkError(Exception):
    """The link cannot be used: altered, expired, replaced by a newer one."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


class UsedLink(LinkError):
    """The form was already sent on this link: the page shows that it was received."""

    def __init__(self, reference: str | None) -> None:
        super().__init__("this link has already been used: it works once")
        self.reference = reference


@dataclass(frozen=True)
class Link:
    tenant: str
    id: int
    invitation_id: int
    expires: int
    token: str = field(default="", repr=False, compare=False)


def url(token: str) -> str:
    return f"{public_url.base()}/supplier-registration/{token}"


def issue(db: Session, tenant: str, invitation_id: int, kind: str, sent_to: str, *, now: datetime | None = None) -> str:
    """A new link for the invitation; the older unused ones stop working. The caller commits."""
    now = now or datetime.now(UTC)
    expires = now + EXPIRES
    db.execute(
        text(
            "update supplier_registration_link set superseded_at = :n "
            "where invitation_id = :i and used_at is null and superseded_at is null"
        ),
        {"n": now, "i": invitation_id},
    )
    link_id = int(
        db.execute(
            text(
                "insert into supplier_registration_link (invitation_id, kind, sent_to, issued_at, expires_at) "
                "values (:i, :k, :t, :n, :e) returning id"
            ),
            {"i": invitation_id, "k": kind, "t": sent_to, "n": now, "e": expires},
        ).scalar_one()
    )
    return SIGNER.sign([tenant, link_id, invitation_id, int(expires.timestamp())])


def read(token: str, *, now: float | None = None) -> Link:
    """The link a token stands for. Raises LinkError for anything altered, malformed or expired."""
    try:
        tenant, link_id, invitation_id, expires = SIGNER.read(token)
        link = Link(str(tenant), int(link_id), int(invitation_id), int(expires), token)
    except (SignatureError, ValueError, TypeError):
        raise LinkError("this link is not valid", 400) from None
    if (time.time() if now is None else now) > link.expires:
        raise LinkError("this link has expired: please ask the buyer who invited you for a new one")
    return link


def check(db: Session, link: Link, *, lock: bool = False) -> dict[str, Any]:
    """The link's invitation and company, if the link may still be used. Raises UsedLink once the form was sent."""
    row = (
        db.execute(
            text(
                "select l.id, l.used_at, l.superseded_at, l.sent_to, l.kind, l.issued_at, l.expires_at, i.id as invitation_id, "
                "i.name, i.email, i.category_code, i.invited_by, i.invited_at, i.status, i.supplier_code, "
                "i.more_message, (select coalesce(short_name, legal_name) from company limit 1) as company "
                "from supplier_registration_link l join supplier_invitation i on i.id = l.invitation_id where l.id = :l"
                + (" for update of l" if lock else "")
            ),
            {"l": link.id},
        )
        .mappings()
        .first()
    )
    if row is None or row["invitation_id"] != link.invitation_id:
        raise LinkError("this link is not valid", 400)
    if row["used_at"] is not None:
        raise UsedLink(row["supplier_code"])
    if row["superseded_at"] is not None:
        raise LinkError("a newer link was sent to you: please use the latest email")
    if row["status"] not in ("invited", "more_requested"):
        raise LinkError("this invitation is closed")
    return dict(row)


def mark_used(db: Session, link: Link, actor: Actor, supplier_code: str) -> None:
    db.execute(text("update supplier_registration_link set used_at = now() where id = :l"), {"l": link.id})
    audit.record(
        db, actor, "supplier_registration.link_used", "supplier_invitation", link.invitation_id,
        after={"link": link.id, "supplier": supplier_code},
    )  # fmt: skip


def send(db: Session, tenant: str, invitation: dict[str, Any], token: str, *, more: str = "") -> str:
    """Queue the email with the link. Does not commit; returns the Message-ID."""
    company = db.execute(text("select coalesce(short_name, legal_name) from company limit 1")).scalar() or "We"
    address = str(invitation["email"])
    link = url(token)
    if more:
        subject = f"More details needed for your registration with {company}"
        head = f"Dear {invitation['name']},\n\nThank you for registering. {company} needs a little more:\n\n{more}\n\n"
        tail = "Open your registration here:\n\n"
    else:
        subject = f"Register as a supplier of {company}"
        head = f"Dear {invitation['name']},\n\n{company} invites you to register as a supplier.\n\n"
        tail = "Please fill in your company, address, bank and document details here:\n\n"
    end = f"\n\nThe link works once and expires on {datetime.now(UTC) + EXPIRES:%d %b %Y}."
    return outbox.queue_email(
        db, to=address, subject=subject, body=head + tail, secret=link + end,
        record=head + tail + "(the link in the email)" + end,
        html=email_layout.text_email(subject, head + tail + link + end, button_label="Open the form"),
        linked_type="supplier_invitation", linked_ref=str(invitation["id"]),
    )  # fmt: skip
