"""Confirming a service from an email: a signed link that works once (signed with the shared `platform/signing.py`).

At the end of a period the person who asked for a service gets one email listing each service still to confirm, each with
a link to a page that shows the line and asks how much was done. The link names one person and one order line, expires,
and remembers how many confirmations the line had when it was sent: once a confirmation is made (from this link, another
one, or the app) the link stops working. Opening it changes nothing; the confirmation is a separate button, with the same
checks as the app, and needs a one-time code emailed to the person the link names (as approval links, D-07), so a
forwarded email cannot confirm. The service entry says it came by an emailed link.
"""

import time
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from html import escape
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.email_links import EXPIRES_DAYS, LinkError
from p2p.formulas.money import format_inr, format_qty
from p2p.formulas.words import count
from p2p.platform import audit, email_layout, notifications, otp, outbox, public_url
from p2p.platform.signing import SignatureError, Signer
from p2p.receiving import services

PURPOSE = "service-link"
VIA = "emailed link"
SIGNER = Signer(PURPOSE)
CODES = otp.OneTimeCodes("service")


@dataclass(frozen=True)
class ServiceLink:
    tenant: str
    po_no: str
    line_no: int
    user_id: int
    seen: int  # confirmations on the line when the link was made
    expires: int

    @property
    def ref(self) -> str:
        return f"{self.po_no}:{self.line_no}:{self.seen}"


def _count(db: Session, po_no: str, line_no: int) -> int:
    return int(
        db.execute(
            text("select count(*) from service_entry where po_no = :p and po_line_no = :l"), {"p": po_no, "l": line_no}
        ).scalar_one()
    )


def make(tenant: str, po_no: str, line_no: int, user_id: int, seen: int, *, now: float | None = None) -> str:
    expires = int((time.time() if now is None else now) + EXPIRES_DAYS * 86400)
    try:
        return SIGNER.sign([tenant, po_no, line_no, user_id, seen, expires])
    except SignatureError as exc:
        raise LinkError(str(exc)) from None


def read(token: str, *, now: float | None = None) -> ServiceLink:
    try:
        fields = SIGNER.read(token)
    except SignatureError as exc:
        raise LinkError(str(exc)) from None
    try:
        tenant, po_no, line_no, user_id, seen, expires = fields
        link = ServiceLink(str(tenant), str(po_no), int(line_no), int(user_id), int(seen), int(expires))
    except (TypeError, ValueError):
        raise LinkError("this link is not valid") from None
    if (time.time() if now is None else now) > link.expires:
        raise LinkError("this link has expired: confirm the service in the app")
    return link


def url(tenant: str, po_no: str, line_no: int, user_id: int, seen: int) -> str:
    return f"{public_url.base()}/confirm-service/{make(tenant, po_no, line_no, user_id, seen)}"


def summary(db: Session, link: ServiceLink) -> dict[str, Any]:
    """The line as the page shows it, if the link still works. Changes nothing."""
    if _count(db, link.po_no, link.line_no) != link.seen:
        raise LinkError("this link has been used: the service was confirmed after it was sent (see the app)")
    from p2p.approvals.workflow import org_code_of  # noqa: PLC0415 - approvals pulls in the request workflow

    me = org_code_of(db, link.user_id)
    for line in services.open_lines(db, for_person=me) if me else []:
        if line["po_no"] == link.po_no and line["line_no"] == link.line_no:
            return line
    raise LinkError("this service is no longer waiting for your confirmation")


def send_code(db: Session, link: ServiceLink) -> str:
    """Email the person the link names a one-time code for this line. Returns the address it went to."""
    summary(db, link)
    try:
        return CODES.issue(db, link.ref, link.user_id, subject=f"Your code to confirm a service on {link.po_no}")
    except otp.CodeError as exc:
        raise LinkError(str(exc)) from None


def confirm(
    db: Session, link: ServiceLink, basis: str, value: Decimal, remarks: str | None, code: str | None, *, as_of: date
) -> str:
    """Confirm for the person the link names, with their one-time code and every check the app makes (the code is used
    up only when the confirmation goes through). Returns the service entry number."""
    summary(db, link)
    if not (code or "").strip():
        raise LinkError("this needs a one-time code: ask for one (a code works once)")
    try:
        CODES.verify(db, link.ref, link.user_id, code)
        done = services.confirm(
            db,
            services.Confirmation(link.po_no, link.line_no, basis, value, remarks=remarks),
            link.user_id,
            as_of=as_of,
            via=VIA,
        )
    except (services.ServiceEntryError, otp.CodeError) as exc:
        db.rollback()
        raise LinkError(str(exc)) from None
    return done.no


def compose(
    tenant: str,
    lines: list[dict[str, Any]],
    user_id: int,
    counts: dict[tuple[str, int], int],
    company: str = "",
) -> tuple[str, str]:
    """The email: each service still to confirm, with its link. A plain template; no model writes any of it."""
    text_parts = [
        "Please confirm the services below were done (fully or in part). Each link works once and asks for a one-time "
        "code sent to you.",
        "",
    ]
    blocks = ""
    for line in lines:
        what = f"{line['description']} from {line['supplier']} on {line['po_no']}"
        done = f"{format_qty(line['received_qty'])} of {format_qty(line['qty'])} {line['uom'] or ''} confirmed so far".strip()
        try:
            href = url(tenant, line["po_no"], line["line_no"], user_id, counts[(line["po_no"], line["line_no"])])
        except LinkError:  # no signing secret: confirm in the app
            href = ""
        text_parts += [f"- {what} ({format_inr(line['amount'])}): {done}", f"  {href or 'Confirm it in the app.'}"]
        action = email_layout.button(href, "Confirm this service") if href else "<p>Confirm it in the app.</p>"
        blocks += (
            f"<p style='margin:0 0 4px'><b>{escape(line['description'])}</b><br>from {escape(line['supplier'])} on order "
            f"{escape(line['po_no'])}, {escape(format_inr(line['amount']))}<br>{escape(done)}</p>"
            f"<p style='margin:0 0 20px'>{action}</p>"
        )
    text_parts += ["", f"The links expire in {EXPIRES_DAYS} days. Opening a link confirms nothing."]
    html = email_layout.wrap(
        f"Please confirm {count(len(lines), 'service')}",
        f"<p style='margin:0 0 16px'>{escape(text_parts[0])}</p>{blocks}",
        company=company,
        footer=text_parts[-1],
    )
    return "\n".join(text_parts), html


def ask_requesters(db: Session, tenant: str, *, dry_run: bool = False) -> list[tuple[str, int]]:
    """Email each person who asked for a service still waiting for confirmation (one email each, at the end of a period).
    Returns (person, number of lines) for each person told (or who would be, on a dry run)."""
    by_person: dict[str, list[dict[str, Any]]] = {}
    for line in services.open_lines(db):
        who = line["requester"] or line["on_behalf_of"]
        if who:
            by_person.setdefault(str(who), []).append(line)
    told: list[tuple[str, int]] = []
    for code, lines in sorted(by_person.items()):
        uid = notifications.login_of(db, tenant, code)
        address = notifications.email_of(uid) if uid is not None else None
        if uid is None or not address:
            continue
        told.append((code, len(lines)))
        if dry_run:
            continue
        counts = {(ln["po_no"], ln["line_no"]): _count(db, ln["po_no"], ln["line_no"]) for ln in lines}
        body, html = compose(tenant, lines, uid, counts, notifications.company_name(db))
        subject = f"Please confirm {count(len(lines), 'service')}"
        outbox.queue_email(
            db, to=address, subject=subject, body=body,
            record=f"{subject} (the links are only in the email).",
            html=html, user_id=uid, linked_type="service_confirmation", linked_ref=code,
        )  # fmt: skip
        audit.record(
            db, audit.SYSTEM, "service.confirm_email", "org_user", code,
            after={"to": address, "lines": [f"{ln['po_no']}/{ln['line_no']}" for ln in lines]},
        )  # fmt: skip
        db.commit()
    return told
