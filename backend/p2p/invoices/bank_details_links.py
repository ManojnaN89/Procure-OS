"""Ask a supplier for new bank details after the bank returned a payment (owner, 11 Dec).

Finance asks from the invoice whose last payment the bank returned. The supplier's accounts contact gets a signed link
(platform/signing.py, its own key, 14 days, the company in the token) that works once. The page sends a one-time code
only to the address the link went to, so a forwarded link submits nothing (D53). What the supplier enters, with the
proof, is the same submission as the portal's: a pending bank change that holds the supplier's payments until Finance
has made the call-back check and verified or rejected it (`runs._bank_ok`). Opening the page changes nothing.
"""

import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.invoices import settlement
from p2p.invoices.service import InvoiceError
from p2p.platform import audit, email_layout, emails, otp, outbox, public_url
from p2p.platform.signing import SignatureError, Signer
from p2p.platform.sod import Actor, user
from p2p.suppliers import portal_details

EXPIRES = timedelta(days=14)
SIGNER = Signer("bank-details-link")
CODES = otp.OneTimeCodes("bank_details")


class LinkError(Exception):
    """The link cannot be used: altered, expired or used."""


@dataclass(frozen=True)
class Link:
    tenant: str
    id: int
    invoice_no: str
    supplier: str
    expires: int


def returned_payment(db: Session, invoice_no: str) -> dict[str, Any]:
    """The invoice's last payment, which must be one the bank returned (and not paid again since)."""
    inv = (
        db.execute(
            text("select no, supplier_code, supplier_invoice_no, type from invoice where no = :n"), {"n": invoice_no}
        )
        .mappings()
        .first()
    )
    if inv is None or inv["type"] != "invoice":
        raise InvoiceError(f"invoice {invoice_no} does not exist")
    pay = (
        db.execute(
            text(
                "select p.no, p.status, p.amount, p.fail_reason from payment_allocation a join payment p on p.no = a.payment_no "
                "where a.invoice_no = :n and p.status <> 'cancelled' order by p.created_at desc, p.no desc limit 1"
            ),
            {"n": invoice_no},
        )
        .mappings()
        .first()
    )
    if pay is None or pay["status"] != "failed":
        raise InvoiceError(f"the last payment of {invoice_no} was not returned by the bank")
    return {**dict(inv), "payment_no": pay["no"], "amount": pay["amount"], "reason": pay["fail_reason"]}


def ask(db: Session, invoice_no: str, user_id: int, *, now: datetime | None = None) -> dict[str, Any]:
    """Email the supplier a link to give new bank details. Commits and sends; returns the address and the expiry."""
    found = returned_payment(db, invoice_no)
    contact = settlement._advice_contact(db, str(found["supplier_code"]))  # noqa: SLF001 - one rule for who hears about payments
    if contact is None:
        raise InvoiceError(f"supplier {found['supplier_code']} has no email address on file")
    address, name = contact
    tenant = outbox.tenant_of(db)
    now = now or datetime.now(UTC)
    expires = now + EXPIRES
    link_id = int(
        db.execute(
            text(
                "insert into bank_details_link (invoice_no, payment_no, supplier_code, sent_to, asked_by, issued_at, "
                "expires_at) values (:i, :p, :s, :t, :u, :n, :e) returning id"
            ),
            {"i": invoice_no, "p": found["payment_no"], "s": found["supplier_code"], "t": address,
             "u": str(user_id), "n": now, "e": expires},
        ).scalar_one()
    )  # fmt: skip
    token = SIGNER.sign([tenant, link_id, invoice_no, str(found["supplier_code"]), int(expires.timestamp())])
    url = f"{public_url.base()}/bank-details/{token}"
    company = db.execute(text("select coalesce(short_name, legal_name) from company limit 1")).scalar() or "We"
    head = (
        f"Dear {name or 'Sir or Madam'},\n\n{company}'s payment {found['payment_no']} for your invoice "
        f"{found['supplier_invoice_no']} was returned by the bank"
        + (f": {found['reason']}" if found["reason"] else "")
        + ".\n\nPlease give us your new bank account here, with a cancelled cheque or your bank's letter:\n\n"
    )
    end = (
        f"\n\nThe link works once and expires on {expires:%d %b %Y}. Before we pay, we call you on the number we "
        "hold to confirm the new account."
    )
    subject = f"New bank details for invoice {found['supplier_invoice_no']}"
    message_id = outbox.queue_email(
        db, to=address, subject=subject, body=head, secret=url + end, record=head + "(the link in the email)" + end,
        html=email_layout.text_email(subject, head + url + end, button_label="Give new bank details"),
        linked_type="invoice", linked_ref=invoice_no, supplier_code=str(found["supplier_code"]),
        reply_to=emails.plus_address("invoice", invoice_no, tenant=tenant),
    )  # fmt: skip
    audit.record(
        db, user(user_id), "invoice.ask_bank_details", "invoice", invoice_no,
        after={"link": link_id, "payment": found["payment_no"], "to": address, "expires": expires.isoformat()},
    )  # fmt: skip
    db.commit()
    outbox.send_now(tenant, [message_id], engine=db.get_bind().engine)
    return {"sent_to": address, "link_expires": expires.isoformat()}


def read(token: str, *, now: float | None = None) -> Link:
    """The link a token stands for. Raises LinkError for anything altered, malformed or expired."""
    try:
        tenant, link_id, invoice_no, supplier, expires = SIGNER.read(token)
    except SignatureError as exc:
        raise LinkError(str(exc)) from None
    except ValueError:
        raise LinkError("this link is not valid") from None
    if (time.time() if now is None else now) > int(expires):
        raise LinkError("this link has expired: please reply to the email instead")
    return Link(str(tenant), int(link_id), str(invoice_no), str(supplier), int(expires))


def check(db: Session, link: Link, *, lock: bool = False) -> dict[str, Any]:
    """The link's row and what the page shows, if the link may still be used."""
    sql = (
        "select l.invoice_no, l.payment_no, l.supplier_code, l.sent_to, l.used_at, i.supplier_invoice_no, "  # noqa: S608
        "coalesce(s.trade_name, s.legal_name) as supplier_name, "
        "(select coalesce(short_name, legal_name) from company limit 1) as company "
        "from bank_details_link l join invoice i on i.no = l.invoice_no join supplier s on s.code = l.supplier_code "
        "where l.id = :i" + (" for update of l" if lock else "")
    )
    row = db.execute(text(sql), {"i": link.id}).mappings().first()
    if row is None or (row["invoice_no"], row["supplier_code"]) != (link.invoice_no, link.supplier):
        raise LinkError("this link is not valid")
    if row["used_at"] is not None:
        raise LinkError("this link has already been used: it works once")
    return dict(row)


def send_code(db: Session, link: Link) -> str:
    """Email a one-time code to the address the link went to (never another). Returns that address."""
    row = check(db, link)
    db.rollback()
    return CODES.issue_to(
        db, str(link.id), str(row["sent_to"]), subject="Your code to give new bank details", supplier_code=link.supplier
    )


def submit(
    db: Session, link: Link, code: str | None, fields: dict[str, Any], proof: tuple[str, bytes]
) -> dict[str, Any]:
    """The supplier's new account, with the code and the proof: a pending bank change for Finance's call-back check.
    The link is used. Commits."""
    row = check(db, link, lock=True)
    CODES.verify_address(db, str(link.id), str(row["sent_to"]), code)
    row = check(db, link, lock=True)  # the code commits its own refusal; read the link again under the lock
    actor = Actor("service", f"bank-details-link:{link.id}")
    candidate = portal_details.submit_bank_from_link(db, link.tenant, link.supplier, actor, fields, proof)
    db.execute(
        text("update bank_details_link set used_at = now(), candidate_id = :c where id = :i"),
        {"c": candidate, "i": link.id},
    )
    audit.record(
        db, actor, "invoice.bank_details_received", "invoice", link.invoice_no,
        after={"link": link.id, "candidate": candidate, "by": row["sent_to"]},
    )  # fmt: skip
    db.commit()
    return {"candidate_id": candidate}
