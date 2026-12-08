"""The email thread of a purchase order or a quotation request with its supplier, and a reply sent into it.

What we sent (the order, reminders, a buyer's own reply) and what the supplier wrote come from `email_message`, linked
to the document by the plus-address the mail carried (`platform/emails.py`). Only mail to or from the document's
supplier is shown: the store's and the requester's notices are linked to the same order and are not the supplier's
business. What the system understood of a supplier's mail is read from where it was read: `supplier_message` for an
order (`agents/supplier_comms.py`), `quote_draft` for a quotation request (`sourcing/replies.py`).

A reply goes out through `emails.send_linked_email`, so the supplier's answer comes back to the same plus-address and
threads into the same document. Signed links in a stored body are never shown: whoever could click one would act as
the supplier.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from email.utils import getaddresses, parseaddr
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.masters import suppliers as supplier_records
from p2p.platform import audit, emails
from p2p.platform.sod import Actor

AUTOMATED = "Automated action"
SECURE_LINK = "[secure link, not shown]"
_URL = re.compile(r"https?://[^\s<>\"']+")
_TOKEN_SEGMENT = re.compile(r"/[\w.~-]{24,}")


@dataclass(frozen=True)
class Doc:
    type: str  # the value of email_message.linked_type
    table: str
    permission: str  # who may read the thread and reply into it
    words: str  # the document in the subject: "Purchase order PO-1"


DOCS = {
    "po": Doc("po", "po", "po.send", "Purchase order"),
    "rfq": Doc("rfq", "rfq", "rfq.send", "Quotation request"),
}

# What a supplier's mail was taken to be, in the words of "Understood: ..." (the kinds `ai_steps/supplier_message.py` reads).
KIND_WORDS = {
    "ack": "order accepted",
    "date_change": "a new delivery date",
    "qty_change": "a new quantity",
    "price_change": "a new price",
    "reject": "a refusal",
    "question": "a question",
    "dispatch": "a dispatch note",
    "partial_dispatch": "a part dispatch",
    "delay": "a delay",
    "substitution": "a substitution",
    "extension_request": "a request for more time",
    "payment_followup": "a payment follow-up",
    "invoice_cover": "an invoice cover note",
    "bank_change": "a request to change bank details",
    "quote": "a quote",
    "decline_rfq": "a refusal to quote",
    "other": "something else",
}
DRAFT_WORDS = {
    "pending": "a quote, waiting for the buyer to check it",
    "needs_person": "could not be read reliably, a buyer checks it",
    "applied": "a quote, confirmed by the buyer",
    "dismissed": "not used as a quote, set aside by the buyer",
}


class MessageError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def doc_of(doc_type: str) -> Doc:
    doc = DOCS.get(doc_type)
    if doc is None:
        raise MessageError("Not found", 404)
    return doc


def hide_links(body: str) -> str:
    """The body with every signed link replaced: a link with a long token in its path acts for the supplier."""

    def mask(found: re.Match[str]) -> str:
        url = found.group(0).rstrip(".,)")
        tail = found.group(0)[len(url) :]
        return (SECURE_LINK if _TOKEN_SEGMENT.search(url.split("://", 1)[1].split("?")[0]) else url) + tail

    return _URL.sub(mask, body)


@dataclass
class Party:
    code: str
    name: str
    contact: str | None
    address: str | None  # where a reply goes
    addresses: set[str]  # every address the supplier writes from or is written to at


def _addresses(db: Session, code: str, *extra: str | None) -> set[str]:
    rows = db.execute(
        text("select lower(trim(email)) from supplier_contact where supplier_code = :c and email is not null"),
        {"c": code},
    )
    return {str(r[0]) for r in rows} | {e.strip().lower() for e in extra if e}


def parties(db: Session, doc: Doc, ref: str) -> list[Party]:
    """The suppliers a document is with: its supplier, or every supplier invited to the quotation request."""
    if doc.type == "po":
        rows = db.execute(
            text(
                "select p.supplier_code, coalesce(s.trade_name, s.legal_name, p.supplier_code), null "
                "from po p left join supplier s on s.code = p.supplier_code where p.no = :n"
            ),
            {"n": ref},
        ).all()
    else:
        rows = db.execute(
            text(
                "select rs.supplier_code, coalesce(s.trade_name, s.legal_name, rs.supplier_code), rs.email "
                "from rfq_supplier rs left join supplier s on s.code = rs.supplier_code "
                "where rs.rfq_no = :n and rs.invited_at is not null order by 2"
            ),
            {"n": ref},
        ).all()
    if not rows:
        raise MessageError("Not found", 404)
    out = []
    for code, name, invited_to in rows:
        contact = supplier_records.order_contact(db, str(code))
        address = str(invited_to) if invited_to else (contact[0] if contact else None)
        named = db.execute(
            text("select name from supplier_contact where supplier_code = :c and lower(email) = lower(:a) limit 1"),
            {"c": code, "a": address or ""},
        ).scalar()
        out.append(
            Party(str(code), str(name), str(named) if named else (contact[1] if contact else None), address,
                  _addresses(db, str(code), address))
        )  # fmt: skip
    return out


def _owner(party_list: list[Party], addresses: list[str], recorded: str | None) -> Party | None:
    for party in party_list:
        if recorded == party.code or any(a in party.addresses for a in addresses):
            return party
    return None


def people_names(db: Session) -> dict[str, str]:
    names = {str(c): n for c, n in db.execute(text("select code, name from org_user")) if n}
    names.update({str(i): n for i, n in db.execute(text("select user_id, display_name from user_profile")) if n})
    return names


def _sender_of_out(db: Session, mail: Any, names: dict[str, str]) -> tuple[str, bool]:
    """Who sent one of our mails: the person or the automation that did the business action, never the delivery attempt.
    A reply or a reminder has an audit row naming its Message-ID; the order itself has its `po.send` row for the version;
    a quotation request goes out under whoever confirmed it, unless Autopilot did."""
    row = db.execute(
        text(
            "select actor_type, actor_id from audit_event where entity_id = :ref and (after->>'message' = :m "
            "or (action = 'po.send' and :kind = 'po_dispatch' and after->>'version' = cast(:v as text))) "
            "order by id desc limit 1"
        ),
        {"m": mail["message_id"], "ref": mail["linked_id"], "kind": mail["job_kind"], "v": mail["po_version"]},
    ).first()
    if row is None and mail["linked_type"] == "rfq":
        invitation = db.execute(
            text(
                "select r.confirmed_by, r.confirmed_via from rfq r join rfq_supplier s on s.rfq_no = r.no "
                "where s.message_id = :m limit 1"
            ),
            {"m": mail["message_id"]},
        ).first()
        if invitation is not None and invitation[0] and invitation[1] != "autopilot":
            return names.get(str(invitation[0]), "A colleague"), False
    if row is not None and row[0] == "user":
        return names.get(str(row[1]).removeprefix("user:"), "A colleague"), False
    return AUTOMATED, True


def _attachments(db: Session, ids: list[Any]) -> list[dict[str, Any]]:
    if not ids:
        return []
    rows = db.execute(
        text("select id, filename from document where id = any(:ids) order by id"), {"ids": [int(i) for i in ids]}
    )
    return [{"name": str(name), "href": f"/api/files/{i}"} for i, name in rows]


def _understood(db: Session, doc: Doc, email_id: int) -> str | None:
    if doc.type == "po":
        row = db.execute(
            text("select kind, status, action from supplier_message where email_id = :e order by id desc limit 1"),
            {"e": email_id},
        ).first()
        if row is None:
            return None
        kind, _, action = row
        said = KIND_WORDS.get(str(kind), "could not be read") if kind else "could not be read"
        line = f"Understood: {said}"
        return f"{line} · {action}" if action else line
    row = db.execute(
        text("select intent, status from quote_draft where email_id = :e order by id desc limit 1"), {"e": email_id}
    ).first()
    if row is None:
        return None
    return "Understood: " + DRAFT_WORDS.get(str(row[1]), "a reply")


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def thread(db: Session, doc_type: str, ref: str) -> dict[str, Any]:
    """The suppliers of a document and the mail with each, oldest first. Raises 404 for a document that does not exist
    (in this company: the session is the company's own database)."""
    doc = doc_of(doc_type)
    party_list = parties(db, doc, ref)
    names = people_names(db)
    mails = db.execute(
        text(
            "select e.id, e.message_id, e.direction, e.from_addr, e.to_addr, e.subject, e.body_text, e.status, "
            "e.attachment_ids, e.job_kind, e.po_version, e.linked_type, e.linked_id, coalesce(e.sent_at, e.queued_at, e.created_at) as at, "
            "(select r.supplier_code from email_inbox_recipient r where r.email_id = e.id and r.supplier_code is not null "
            " limit 1) as recorded, "
            "(select d.supplier_code from quote_draft d where d.email_id = e.id and d.supplier_code is not null "
            " limit 1) as drafted, "
            "(select m.supplier_code from supplier_message m where m.email_id = e.id and m.supplier_code is not null "
            " limit 1) as read_for "
            "from email_message e where e.linked_type = :t and e.linked_id = :ref and e.direction in ('in', 'out') "
            "order by e.id"  # stored in the order it was sent or arrived
        ),
        {"t": doc.type, "ref": ref},
    ).mappings()
    by_party: dict[str, list[dict[str, Any]]] = {p.code: [] for p in party_list}
    for mail in mails:
        out = mail["direction"] == "out"
        addresses = [a.strip().lower() for _, a in getaddresses([mail["to_addr" if out else "from_addr"] or ""]) if a]
        party = _owner(party_list, addresses, mail["recorded"] if out else mail["drafted"] or mail["read_for"])
        if party is None:
            continue
        who, automated = _sender_of_out(db, mail, names) if out else (party.contact or party.name, False)
        by_party[party.code].append(
            {
                "id": mail["id"],
                "direction": "out" if out else "in",
                "at": _iso(mail["at"]),
                "sender": who,
                "automated": automated,
                "from": parseaddr(mail["from_addr"] or "")[1],
                "to": ", ".join(addresses),
                "subject": mail["subject"],
                "body": hide_links(mail["body_text"] or ""),
                "status": mail["status"] if out else None,
                "attachments": _attachments(db, list(mail["attachment_ids"] or [])),
                "understood": None if out else _understood(db, doc, int(mail["id"])),
            }
        )
    suppliers = []
    for party in party_list:
        sent = by_party[party.code]
        last_out = max((i for i, m in enumerate(sent) if m["direction"] == "out"), default=-1)
        waiting = [m for m in sent[last_out + 1 :] if m["direction"] == "in"]
        suppliers.append(
            {
                "code": party.code,
                "name": party.name,
                "contact": party.contact,
                "address": party.address,
                "count": len(sent),
                "unanswered": len(waiting),
                "last_at": sent[-1]["at"] if sent else None,
                "preview": " ".join(sent[-1]["body"].split())[:90] if sent else "",
                "messages": sent,
            }
        )
    return {"type": doc.type, "ref": ref, "suppliers": suppliers}


def send_reply(
    db: Session, actor: Actor, doc_type: str, ref: str, supplier_code: str | None, body: str
) -> dict[str, Any]:
    """Email a person's own words to the document's supplier, linked to the document, and write the audit row. The
    order's supplier is implied; a quotation request needs the supplier named. Commits and sends."""
    doc = doc_of(doc_type)
    party_list = parties(db, doc, ref)
    text_body = body.strip()
    if not text_body:
        raise MessageError("Write the message first.", 422)
    if len(text_body) > 5000:
        raise MessageError("The message is too long: keep it under 5,000 characters.", 422)
    if supplier_code is None and len(party_list) == 1:
        supplier_code = party_list[0].code
    party = next((p for p in party_list if p.code == supplier_code), None)
    if party is None:
        raise MessageError("Choose which supplier the message is for.", 422)
    if party.address is None:
        raise MessageError("This supplier has no contact email on file. Add one on the supplier page first.")
    known = thread(db, doc_type, ref)
    mine = next((s for s in known["suppliers"] if s["code"] == party.code), None)
    previous: list[dict[str, Any]] = mine["messages"] if mine else []
    subject = next((m["subject"] for m in reversed(previous) if m["subject"]), None)
    subject = (
        (subject if subject and subject.lower().startswith("re:") else f"Re: {subject}")
        if subject
        else (f"{doc.words} {ref}")
    )
    company = db.execute(text("select coalesce(short_name, legal_name) from company limit 1")).scalar() or ""
    message_id = emails.send_linked_email(
        db, party.address, subject, text_body, linked_type=doc.type, linked_ref=ref, supplier_code=party.code,
        company=str(company),
    )  # fmt: skip
    audit.record(
        db, actor, f"{doc.type}.message_sent", doc.type, ref,
        after={"to": party.address, "supplier": party.code, "message": message_id, "subject": subject},
    )  # fmt: skip
    emails.commit_and_send(db)
    return {"to": party.address, "supplier": party.code, "subject": subject, "message": message_id}
