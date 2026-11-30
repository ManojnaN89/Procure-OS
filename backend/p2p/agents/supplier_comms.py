"""Read supplier mail, authenticate its sender and route trusted facts to the order services.

The reading step classifies and transcribes the message. The order services decide what its facts can change.
The acknowledgement job uses the receiving location's calendar. Delivery reminders own outstanding balances.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from email.utils import parseaddr
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.ai_steps import supplier_message as step
from p2p.ai_steps.runner import run_step
from p2p.formulas import deliveries, sender_auth
from p2p.formulas import supplier_changes as rules
from p2p.formulas.calendar import IST, business_today
from p2p.formulas.money import format_inr
from p2p.formulas.words import count
from p2p.masters import suppliers as supplier_records
from p2p.orders import autopilot_followup, confirmation, dispatch, dispatch_notes, supplier_links, versions
from p2p.platform import audit, emails, reference, routing, tasks, users, worker
from p2p.platform.sod import Actor

AGENT = Actor("agent", "supplier_comms")
DECISION_CHANGE = "supplier.change"
DECISION_REMIND = "supplier.remind"
JOB = "supplier_chase"
RUN_AT = time(9, 45)  # India time
ACTIVE = ("sent", "acknowledged", "part_received")
SENDER_TASK = "supplier_sender_check"
ACK_TASK = "supplier_ack_confirm"
OVERDUE_TASK = "po_ack_overdue"
OVERDUE_SLA_HOURS = 18  # two working days
# OP-4 (NEEDS OWNER; interim): what an emailed acknowledgement does, by the sender authentication of the mail. 'record':
# the agent records it when the gate allows; 'confirm': a buyer records it with one click; 'not_read': never read.
EMAIL_ACK = {sender_auth.PASS: "record", sender_auth.NONE: "confirm", sender_auth.FAIL: "not_read"}


def date_to_judge(order: dict[str, Any], reading: step.SupplierMessage) -> bool:
    """Whether a reply's delivery date goes through the date-change rules, whatever the model labelled it (rule 2: the
    model extracts, code decides): a date for the line it names (or the only line) that is not that line's due date, or
    a date for no line in particular later than a line's due date. A date on or before every due date is only noted."""
    when = reading.new_date
    if when is None:
        return False
    line = _line_for(order, reading.item)
    if line is not None:
        return when != _due(line)
    return any(due is not None and when > due for due in (_due(ln) for ln in _open_lines(order)))


@dataclass
class Handled:
    status: str  # applied, task, noted, ignored, needs_person, handled_elsewhere
    kind: str | None
    action: str
    task_id: int | None = None
    reply_draft: str | None = None
    notes: list[str] = field(default_factory=list)


# ---- settings and people ----------------------------------------------------------------------


def _task(
    db: Session, tenant: str, kind: str, title: str, roles: tuple[str, ...], sla: int, payload: dict[str, Any]
) -> int:
    return tasks.create_task(
        db,
        tenant,
        kind=kind,
        title=title[:200],
        assignee=users.first_with_role(db, *roles),
        sla_hours=sla,
        payload=payload,
        actor=AGENT,
    )


# ---- the order the email is about -------------------------------------------------------------


def _order(db: Session, po_no: str) -> dict[str, Any] | None:
    po = db.execute(text("select * from po where no = :n"), {"n": po_no}).mappings().first()
    if po is None:
        return None
    out = dict(po)
    out["lines"] = [
        dict(r)
        for r in db.execute(
            text("select * from po_line where po_no = :n and status <> 'cancelled' order by line_no"), {"n": po_no}
        ).mappings()
    ]
    return out


def _open_lines(order: dict[str, Any]) -> list[dict[str, Any]]:
    return [ln for ln in order["lines"] if ln["status"] in ("open", "part_received")]


def _due(line: dict[str, Any]) -> date | None:
    return deliveries.line_due(line["promised_date"], line["need_by"])[0]


def _norm(value: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", value.casefold()).split())


def _line_for(order: dict[str, Any], item: str | None) -> dict[str, Any] | None:
    """The order line a message is about: the only open line, or the one whose name or code the message mentions."""
    open_lines = [ln for ln in order["lines"] if ln["status"] in ("open", "part_received")]
    if len(open_lines) == 1:
        only: dict[str, Any] = open_lines[0]
        return only
    if item:
        wanted = _norm(item)
        for ln in open_lines:
            name, code = _norm(ln["description"] or ""), _norm(ln["item_code"] or "")
            if wanted and (wanted in name or name in wanted or (code and code == wanted)):
                found: dict[str, Any] = ln
                return found
    return None


def _supplier_of(db: Session, linked_type: str, ref: str, from_addr: str) -> tuple[str | None, str | None]:
    """The supplier the email is from (and its name): the From address must be a registered contact of the order's
    supplier, or of a supplier invited to the RFQ (D53; masters/suppliers.registered_sender). None for anyone else."""
    address = parseaddr(from_addr)[1].strip().lower()
    if not address:
        return None, None
    if linked_type == "po":
        codes = [str(c) for c in db.execute(text("select supplier_code from po where no = :r"), {"r": ref}).scalars()]
    else:
        codes = [
            str(c)
            for c in db.execute(text("select supplier_code from rfq_supplier where rfq_no = :r"), {"r": ref}).scalars()
        ]
    found = supplier_records.registered_sender(db, address, codes)
    if len(found) != 1:  # nobody, or an address registered for two suppliers: neither
        return None, None
    name = db.execute(
        text("select coalesce(trade_name, legal_name) from supplier where code = :c"), {"c": found[0][0]}
    ).scalar()
    return found[0][0], str(name or found[0][0])


def _contact(db: Session, supplier: str) -> tuple[str, str | None] | None:
    return supplier_records.order_contact(db, supplier)


def reply_version(db: Session, mail: Any, order: dict[str, Any]) -> int | None:
    """The version an emailed reply answers (OP-12): the one of our mail it threads to; with no thread, version 1 if the
    order never had another; else unknown (None)."""
    if mail.get("in_reply_to"):
        found = db.execute(
            text(
                "select po_version from email_message where direction = 'out' and message_id = :m "
                "and linked_id = :p and po_version is not null"
            ),
            {"m": mail["in_reply_to"], "p": order["no"]},
        ).scalar()
        if found is not None:
            return int(found)
    return 1 if int(order["version"]) == 1 else None


def _task_po(
    db: Session, tenant: str, kind: str, title: str, po: dict[str, Any], sla: int, payload: dict[str, Any]
) -> int:
    """A task about an order for its buyer (else the first buyer), with a link to the order."""
    from p2p.platform import notifications  # noqa: PLC0415 - logins live in the control database

    who = notifications.login_of(db, tenant, po.get("buyer")) if po.get("buyer") else None
    return tasks.create_task(
        db, tenant, kind=kind, title=title[:200], assignee=who or users.first_with_role(db, "Buyer"), sla_hours=sla,
        payload={"po_no": po["no"], "link": f"#/purchase-orders/{po['no']}", **payload}, actor=AGENT,
    )  # fmt: skip


# ---- the words of the replies -----------------------------------------------------------------


def _company(db: Session) -> str:
    return str(
        db.execute(text("select coalesce(short_name, legal_name) from company limit 1")).scalar() or "Our company"
    )


def _greeting(name: str | None) -> str:
    return f"Dear {name or 'Sir or Madam'},\n\n"


def _sign(db: Session) -> str:
    return f"\nRegards,\nProcurement, {_company(db)}\n"


def _draft_price(db: Session, po_no: str, contact: str | None, old: Decimal | None, new: Decimal | None) -> str:
    change = f" from {format_inr(old)} to {format_inr(new)}" if old is not None and new is not None else ""
    return (
        _greeting(contact)
        + f"We have received your request to change the price on purchase order {po_no}{change}. A change of price needs approval "
        + "here and cannot be accepted by email. We will come back to you after review; until then the order stands as placed.\n"
        + _sign(db)
    )


def _draft_substitution(db: Session, po_no: str, contact: str | None, item: str | None) -> str:
    what = f" of {item}" if item else ""
    return (
        _greeting(contact)
        + f"Thank you for offering an alternative{what} against purchase order {po_no}. A different make or item needs approval "
        + "from our side; please do not dispatch it until you hear from us.\n"
        + _sign(db)
    )


def _draft_reject(db: Session, po_no: str, contact: str | None) -> str:
    return (
        _greeting(contact)
        + f"We note that you are unable to accept purchase order {po_no}. Please confirm the reason in writing and whether any part "
        + "of the order can be supplied, so that we can decide how to proceed.\n"
        + _sign(db)
    )


# ---- the agent --------------------------------------------------------------------------------


def handle_email(db: Session, tenant: str, email_id: int, gateway: Any, *, as_of: date | None = None) -> Handled | None:
    """Read one email about an order or an RFQ and do what is small; hand over the rest. None if there is nothing to do."""
    as_of = as_of or business_today()
    mail = (
        db.execute(
            text(
                "select id, from_addr, subject, body_text, linked_type, linked_id, in_reply_to, auth from email_message "
                "where id = :i and direction = 'in'"
            ),
            {"i": email_id},
        )
        .mappings()
        .first()
    )
    if mail is None or mail["linked_type"] not in ("po", "rfq") or not mail["linked_id"]:
        return None
    if db.execute(text("select 1 from supplier_message where email_id = :i"), {"i": email_id}).first():
        return None  # already read
    linked_type, ref = str(mail["linked_type"]), str(mail["linked_id"])
    exists = db.execute(
        text("select 1 from po where no = :r" if linked_type == "po" else "select 1 from rfq where no = :r"), {"r": ref}
    ).first()
    if exists is None:
        return None
    supplier, supplier_name = _supplier_of(db, linked_type, ref, mail["from_addr"] or "")
    verdict = str((mail["auth"] or {}).get("verdict") or sender_auth.NONE)
    if supplier is None or (linked_type == "po" and EMAIL_ACK.get(verdict) == "not_read"):
        return _not_read(db, tenant, email_id, linked_type, ref, supplier, dict(mail), verdict)

    source = f"Subject: {mail['subject'] or ''}\n\n{mail['body_text'] or ''}"
    outcome = run_step(
        db,
        tenant,
        step.STEP,
        source,
        gateway=gateway,
        review_assignee=users.first_with_role(db, "Buyer"),
        entity=linked_type,
        entity_id=ref,
        inputs={
            "ref": f"{'order' if linked_type == 'po' else 'RFQ'} {ref}",
            "supplier": supplier_name,
            "today": as_of.isoformat(),
        },
    )
    model = f"{outcome.completion.provider}/{outcome.completion.model}" if outcome.completion else None
    if outcome.status != "ok" or not isinstance(outcome.value, step.SupplierMessage):
        _store(
            db,
            email_id,
            linked_type,
            ref,
            supplier,
            None,
            "needs_person",
            action="could not be read reliably: " + "; ".join(outcome.failures)[:300],
            task_id=outcome.task_id,
            model=model,
        )
        audit.record(
            db,
            AGENT,
            "supplier_message.unread",
            "email",
            email_id,
            after={"ref": ref},
            reason="; ".join(outcome.failures)[:300],
        )
        db.commit()
        return Handled(
            "needs_person", None, "the reading was not reliable; a person was asked to look at it", outcome.task_id
        )

    reading: step.SupplierMessage = outcome.value
    if linked_type == "po":
        handled = _on_order(db, tenant, ref, supplier, mail, reading, as_of)
    else:
        handled = _on_rfq(db, tenant, ref, supplier, mail, reading)
    if reading.has_embedded_instruction:
        handled.notes.append("the email contained instructions to the system, which were ignored")
        audit.record(
            db,
            AGENT,
            "supplier_message.instruction_ignored",
            "email",
            email_id,
            reason=f"email about {ref} carried instructions to a system",
        )
        _task(
            db,
            tenant,
            "supplier_email_review",
            f"{supplier_name}'s email about {ref} contained instructions to the system (ignored)",
            ("Buyer",),
            48,
            {"email_id": email_id, "ref": ref},
        )
    _store(
        db,
        email_id,
        linked_type,
        ref,
        supplier,
        reading.type,
        handled.status,
        reading=reading,
        action=handled.action,
        task_id=handled.task_id,
        reply_draft=handled.reply_draft,
        model=model,
    )
    audit.record(
        db, AGENT, "supplier_message.read", "email", email_id,
        after={"ref": ref, "supplier": supplier, "kind": reading.type, "status": handled.status, "action": handled.action},
        model=model, prompt_version=step.PROMPT_VERSION,
    )  # fmt: skip
    emails.commit_and_send(db)
    return handled


def _not_read(
    db: Session, tenant: str, email_id: int, linked_type: str, ref: str, supplier: str | None, mail: dict[str, Any],
    verdict: str,
) -> Handled:  # fmt: skip
    """An email from someone who is not a registered contact of the supplier, or whose sender authentication failed, is
    never shown to a model (D53); about an order, the buyer gets a task to sort it out."""
    address = parseaddr(mail["from_addr"] or "")[1].strip().lower() or str(mail["from_addr"])
    if supplier is None:
        what = "order" if linked_type == "po" else "RFQ"
        problem = (
            f"the sender {address} is not a registered contact of the supplier of {what} {ref}: the email was not read"
        )
    else:
        failed = (mail.get("auth") or {}).get("failed") or "fail"
        problem = f"sender authentication failed ({failed}) for {address}: the email was not read"
    _store(db, email_id, linked_type, ref, supplier, None, "ignored", action=problem)
    audit.record(db, AGENT, "supplier_message.ignored", "email", email_id, after={"verdict": verdict}, reason=problem)
    db.commit()
    if linked_type == "po":
        po = dict(db.execute(text("select * from po where no = :n"), {"n": ref}).mappings().one())
        _task_po(
            db, tenant, SENDER_TASK, f"{ref}: a supplier email was not read ({problem})", po, 24,
            {"email_id": email_id, "problem": problem,
             "next": "Ask the supplier to write from its registered address, or register the contact through supplier "
             "records; nothing is read again automatically"},
        )  # fmt: skip
    return Handled("ignored", None, problem)


def _store(
    db: Session, email_id: int, linked_type: str, ref: str, supplier: str | None, kind: str | None, status: str, *,
    reading: step.SupplierMessage | None = None, action: str | None = None, task_id: int | None = None,
    reply_draft: str | None = None, model: str | None = None,
) -> None:  # fmt: skip
    import json  # noqa: PLC0415

    db.execute(
        text(
            "insert into supplier_message (email_id, linked_type, linked_ref, supplier_code, kind, status, reading, action, task_id, "
            "reply_draft, confidence, model, prompt_version) values (:e, :lt, :r, :s, :k, :st, cast(:rd as jsonb), :a, :t, :d, :c, :m, :pv)"
        ),
        {
            "e": email_id, "lt": linked_type, "r": ref, "s": supplier, "k": kind, "st": status,
            "rd": json.dumps(reading.model_dump(mode="json")) if reading else None, "a": action, "t": task_id, "d": reply_draft,
            "c": reading.confidence if reading else None, "m": model, "pv": step.PROMPT_VERSION,
        },
    )  # fmt: skip


def _on_rfq(db: Session, tenant: str, rfq_no: str, supplier: str, mail: Any, reading: step.SupplierMessage) -> Handled:
    """Quotes, refusals and questions about an RFQ are handled where the quote is read. A request for more time and a
    request to change bank details are for a person."""
    if reading.type == "extension_request":
        task = _task(
            db, tenant, "supplier_extension", f"{supplier} asks for more time to quote on {rfq_no}", ("Buyer",), 24,
            {"rfq_no": rfq_no, "email_id": int(mail["id"]), "reason": reading.reason},
        )  # fmt: skip
        return Handled("task", reading.type, "a buyer decides whether to give more time", task)
    if reading.type == "bank_change":
        return _bank_change(db, tenant, rfq_no, supplier, mail)
    return Handled(
        "handled_elsewhere", reading.type, "quotes, refusals and questions on an RFQ are handled with the quote"
    )


def _bank_change(db: Session, tenant: str, ref: str, supplier: str, mail: Any) -> Handled:
    task = _task(
        db, tenant, "bank_change_verification",
        f"VERIFY BY PHONE: {supplier} asks to change its bank account ({ref}). Do NOT change anything from the email",
        ("Finance", "Approver", "Buyer"), 4, {"ref": ref, "email_id": int(mail["id"]), "risk": "fraud pattern"},
    )  # fmt: skip
    return Handled(
        "task",
        "bank_change",
        "a person verifies with the supplier on a number already on file; nothing is changed",
        task,
    )


_CONDITION = re.compile(
    r"\b(only if|only when|only after|provided that|provided you|subject to|on (?:the )?condition|unless|in advance|"
    r"advance payment|prepaid|prepayment|against payment|payment terms?|revised (?:price|rate)|price (?:increase|revision))\b",
    re.I,
)


def _on_order(
    db: Session, tenant: str, po_no: str, supplier: str, mail: Any, reading: step.SupplierMessage, as_of: date
) -> Handled:
    order = _order(db, po_no)
    assert order is not None
    contact = _contact(db, supplier)
    contact_name = contact[1] if contact else None
    kind = reading.type
    if kind == "bank_change":
        return _bank_change(db, tenant, po_no, supplier, mail)
    if kind in ("substitution", "question", "other"):
        return _for_a_person(db, tenant, order, contact_name, reading, mail)
    if kind in ("payment_followup", "invoice_cover"):
        what = "asks about payment" if kind == "payment_followup" else "sent an invoice by email"
        task = _task(
            db, tenant, "supplier_payment_query" if kind == "payment_followup" else "supplier_invoice_email",
            f"{supplier} {what} ({po_no}): {mail['subject'] or ''}"[:200], ("AP", "Finance"), 24,
            {"po_no": po_no, "email_id": int(mail["id"])},
        )  # fmt: skip
        return Handled("task", kind, "accounts deals with it", task)
    if order["status"] not in ACTIVE:
        task = _task(
            db, tenant, "supplier_change", f"{supplier} wrote about {po_no}, which is {order['status']}: {kind}", ("Buyer",), 24,
            {"po_no": po_no, "email_id": int(mail["id"])},
        )  # fmt: skip
        return Handled("task", kind, f"the order is {order['status']}, so nothing was changed", task)
    if kind in ("ack", "date_change", "delay", "partial_dispatch", "qty_change", "dispatch") and _CONDITION.search(
        f"{mail['subject'] or ''} {mail['body_text'] or ''}"
    ):
        # "Confirmed, but only if payment is made in advance" is not an acknowledgement: it changes the terms. Code decides this, not the model.
        task = _task(
            db, tenant, "supplier_change", f"{supplier} set a condition on {po_no}: {mail['subject'] or ''}"[:200], ("Buyer",), 24,
            {"po_no": po_no, "email_id": int(mail["id"]), "kind": kind},
        )  # fmt: skip
        return Handled(
            "task", kind, "the email sets a condition, so a buyer decides; nothing on the order was changed", task
        )
    if kind in ("ack", "date_change", "delay", "partial_dispatch", "qty_change", "price_change", "reject"):
        version = reply_version(db, mail, order)
        verdict = (mail["auth"] or {}).get("verdict")
        if version is not None and version < order["version"]:
            return _old_version(db, tenant, order, supplier, version)
        if version == order["version"] and verdict == sender_auth.PASS:
            handled = _record_mail_answer(db, tenant, order, supplier, mail, reading, as_of)
            if handled is not None:
                return handled
        if kind != "ack" or date_to_judge(order, reading):
            return _for_a_person(db, tenant, order, contact_name, reading, mail)
    if kind == "ack":
        return _ack(db, tenant, order, supplier, reading, mail, as_of)
    if kind == "dispatch" and (mail["auth"] or {}).get("verdict") == sender_auth.PASS:
        return _dispatched(db, tenant, order, supplier, reading, mail, as_of)
    if kind == "dispatch":
        return _for_a_person(db, tenant, order, contact_name, reading, mail)
    return Handled("noted", kind, "nothing to do")


def _record_mail_answer(
    db: Session,
    tenant: str,
    order: dict[str, Any],
    supplier: str,
    mail: Any,
    reading: step.SupplierMessage,
    as_of: date,
) -> Handled | None:
    kind = reading.type
    line = _line_for(order, reading.item)
    ref = str(mail["id"])
    answer: dict[str, Any] = {"kind": "accept" if kind == "ack" else "change", "changes": []}
    if kind == "reject":
        answer.update(kind="decline", reason=reading.reason or "The supplier declined by email.")
    elif kind in ("ack", "date_change", "delay", "partial_dispatch"):
        if line is None and (kind != "ack" or date_to_judge(order, reading)):
            return None
        if line is not None:
            day = rules.requested_date(_due(line), reading.new_date, reading.delay_days)
            if day is not None:
                answer["changes"] = [{"line_no": int(line["line_no"]), "kind": "date", "value": str(day)}]
        if kind != "ack" and not answer["changes"]:
            return None
    elif kind == "qty_change" and line is not None and reading.qty is not None:
        answer["changes"] = [{"line_no": int(line["line_no"]), "kind": "qty", "value": str(reading.qty)}]
    elif kind == "price_change" and line is not None and reading.new_price is not None:
        answer["changes"] = [{"line_no": int(line["line_no"]), "kind": "price", "value": str(reading.new_price)}]
    else:
        return None
    try:
        result = confirmation._supplier_answer(
            db,
            tenant,
            order["no"],
            int(order["version"]),
            principal={"supplier_code": supplier, "channel": "mail", "auth_ref": ref},
            source="mail",
            source_ref=ref,
            answer=answer,
            now=datetime.combine(as_of, datetime.now(IST).timetz()),
            detail=dispatch.AckDetail(
                email_id=int(ref), address=parseaddr(mail["from_addr"] or "")[1], sender_auth=dict(mail["auth"] or {})
            ),
        )
    except confirmation.ConfirmationError:
        db.rollback()
        return None
    status = "task" if result["status"] in ("declined", "to_buyer") else "applied"
    if kind == "partial_dispatch" and reading.qty is not None:
        _note_dispatch(db, tenant, order, reading, mail, as_of, whole=False)
    return Handled(status, kind, "Supplier answer recorded.", result["task_id"])


def _for_a_person(
    db: Session, tenant: str, order: dict[str, Any], contact: str | None, reading: step.SupplierMessage, mail: Any
) -> Handled:
    po_no = order["no"]
    line = _line_for(order, reading.item)
    draft: str | None = None
    detail = ""
    sla = 24
    if reading.type == "price_change":
        change = rules.price_change_pct(reading.old_price, reading.new_price)
        detail = f" by {change}%" if change is not None else ""
        draft = _draft_price(db, po_no, contact, reading.old_price, reading.new_price)
        title = f"price change asked on {po_no}{detail}"
    elif reading.type == "substitution":
        draft = _draft_substitution(db, po_no, contact, reading.item)
        title = f"supplier offers a substitute on {po_no}"
    elif reading.type == "reject":
        draft, sla = _draft_reject(db, po_no, contact), 4
        title = f"supplier cannot accept {po_no}"
    elif reading.type == "question":
        title = f"supplier question on {po_no}"
    else:
        title = f"supplier email on {po_no} needs a look"
    task = _task(
        db, tenant, "supplier_change" if reading.type != "question" else "supplier_question", f"{title}: {mail['subject'] or ''}"[:200],
        ("Buyer",), sla,
        {
            "po_no": po_no, "email_id": int(mail["id"]), "kind": reading.type, "reply_draft": draft, "reason": reading.reason,
            "old_price": reading.old_price, "new_price": reading.new_price, "line": line["line_no"] if line else None,
        },
    )  # fmt: skip
    if reading.type == "price_change" and line is not None and reading.new_price is not None:
        asked = [confirmation.Proposed("price", line["line_no"], str(reading.new_price))]
        _propose(db, tenant, order, asked, reading, mail, task)
    elif reading.type == "reject":
        _propose(db, tenant, order, [confirmation.Proposed("decline")], reading, mail, task)
    return Handled("task", reading.type, "a buyer decides; nothing on the order was changed", task, draft)


def _propose(
    db: Session, tenant: str, order: dict[str, Any], asked: list[confirmation.Proposed], reading: step.SupplierMessage,
    mail: Any, task: int,
) -> None:  # fmt: skip
    """What the email asks for also goes to the buyer as proposed changes, old value to new, on the buyer's task. The
    values are the ones the evidence check found in the email; the buyer decides."""
    if not asked:
        return
    try:
        confirmation.propose(
            db, tenant, order["no"], asked, source="email", reason=reading.reason, actor=AGENT, email_id=int(mail["id"]),
            task_id=task,
        )  # fmt: skip
    except confirmation.ConfirmationError:
        db.rollback()  # nothing to propose (the same value, or a line no longer open): the task alone stays


def _ack(
    db: Session,
    tenant: str,
    order: dict[str, Any],
    supplier: str,
    reading: step.SupplierMessage,
    mail: Any,
    as_of: date,
) -> Handled:
    """An acknowledgement by email: for the version the reply answers; recorded by the agent only from an authenticated
    registered sender with the gate's leave (EMAIL_ACK, OP-4), else a buyer records it with one click."""
    po_no = order["no"]
    if order["status"] != "sent":
        return Handled("noted", "ack", f"{po_no} is already {order['status']}")
    answers, now = reply_version(db, mail, order), int(order["version"])
    if answers is not None and answers < now:
        return _old_version(db, tenant, order, supplier, answers)
    address = parseaddr(mail["from_addr"] or "")[1].strip().lower()
    verdict = str((mail["auth"] or {}).get("verdict") or sender_auth.NONE)
    dates: dict[int, date | None] | None = None  # each line on its own date: a date that differs went to _dated_ack
    why: str | None = None
    if answers is None:
        why = f"the email does not say which version it answers (the order is version {now})"
    elif why is None and EMAIL_ACK.get(verdict) != "record":
        why = "the sender was not authenticated by our mail server"
    else:
        why = "the authenticated answer needs review"
    shown = answers or now
    task = _task_po(
        db, tenant, ACK_TASK,
        f"Record {_supplier_name(db, supplier)}'s acknowledgement of {po_no} version {shown} (email from {address})",
        order, 24,
        {"version": answers, "email_id": int(mail["id"]), "from": address, "verdict": verdict, "why": why,
         "lines": {str(k): v for k, v in (dates or {}).items()},
         "next": "Read the email and record the acknowledgement of that version with one click, or ask the supplier to "
         "accept from the link"},
    )  # fmt: skip
    return Handled("task", "ack", f"not recorded: {why}; a buyer records it", task)


def _old_version(db: Session, tenant: str, order: dict[str, Any], supplier: str, answers: int) -> Handled:
    """A reply to an older version records nothing: the supplier is sent the current version's document."""
    po_no, now = order["no"], int(order["version"])
    sent = db.execute(
        text("select sent_at from po_version where po_no = :p and version = :v"), {"p": po_no, "v": now}
    ).scalar()
    when = f", sent on {sent.astimezone(IST):%d %b %Y}" if sent else ""
    body = (
        _greeting(_contact_name(db, supplier))
        + f"Order {po_no} has been revised (version {now}{when}). Please accept that version from the link in our email.\n"
        + _sign(db)
    )
    stored = versions.issue_document(db, tenant, po_no) if sent else None
    _send(db, supplier, po_no, f"Purchase order {po_no} (version {now})", body,
          document_ids=[stored.document_id] if stored else None, po_version=now)  # fmt: skip
    return Handled("noted", "ack", f"answers version {answers}; the order is now version {now}")


def _supplier_name(db: Session, code: str) -> str:
    name = db.execute(
        text("select coalesce(trade_name, legal_name) from supplier where code = :c"), {"c": code}
    ).scalar()
    return str(name or code)


def _contact_name(db: Session, supplier: str) -> str | None:
    contact = _contact(db, supplier)
    return contact[1] if contact else None


def _note_dispatch(
    db: Session,
    tenant: str,
    order: dict[str, Any],
    reading: step.SupplierMessage,
    mail: Any,
    as_of: date,
    *,
    whole: bool,
) -> tuple[bool, str]:
    """Store what the email says was shipped as a dispatch note. With `whole` and no quantity written, the email says the
    order went out: everything still to ship. Returns whether it was stored, and what happened in words."""
    po_no = order["no"]
    line = _line_for(order, reading.item)
    if reading.qty is not None:
        if line is None:
            return False, "the email gives a quantity shipped but not which line"
        quantities = {int(line["line_no"]): reading.qty}
    elif whole:
        quantities = {n: ln["left"] for n, ln in dispatch_notes.to_ship(db, po_no).items() if ln["left"] > 0}
    else:
        return False, "the email gives no quantity shipped"
    version = reply_version(db, mail, order)
    if version is None or version != order["version"]:
        return False, "the dispatch does not refer to the current order version"
    shipped = reading.shipped_on or as_of
    expected = reading.new_date if reading.new_date and reading.new_date >= shipped else None
    try:
        recorded = dispatch_notes.record(
            db, tenant, po_no, quantities, shipped_on=shipped, actor=AGENT, source="mail", expected_on=expected, version=version, supplier_code=str(order["supplier_code"]), on=as_of,
            vehicle=reading.vehicle, lr_no=reading.lr_no, invoice_no=reading.invoice_no, email_id=int(mail["id"]),
        )  # fmt: skip
    except dispatch_notes.DispatchNoteError as exc:
        db.rollback()
        return False, f"the dispatch was not recorded: {exc}"
    return True, f"dispatch note {recorded.note_id} recorded for the store" + (" (part)" if recorded.partial else "")


def _dispatched(
    db: Session,
    tenant: str,
    order: dict[str, Any],
    supplier: str,
    reading: step.SupplierMessage,
    mail: Any,
    as_of: date,
) -> Handled:
    stored, said = _note_dispatch(db, tenant, order, reading, mail, as_of, whole=True)
    if stored:
        return Handled("applied", "dispatch", said)
    task = _task(
        db, tenant, "supplier_dispatch", f"{supplier} says it shipped against {order['no']}: {said}"[:200], ("Buyer",), 24,
        {"po_no": order["no"], "email_id": int(mail["id"]), "qty": reading.qty, "why": said},
    )  # fmt: skip
    return Handled("task", "dispatch", said, task)


def _send(
    db: Session, supplier: str, po_no: str, subject: str, body: str, *, document_ids: list[int] | None = None,
    po_version: int | None = None,
) -> bool:  # fmt: skip
    contact = _contact(db, supplier)
    if contact is None:
        return False
    message_id = emails.send_linked_email(
        db, contact[0], subject, body, linked_type="po", linked_ref=po_no, document_ids=document_ids
    )  # sent after the commit
    if po_version is not None:
        versions.mail_carries(db, message_id, po_version)
    return True


# ---- reminders and chasers --------------------------------------------------------------------


@dataclass
class ChaseResult:
    emailed: list[tuple[str, str]] = field(default_factory=list)  # (po_no, kind)
    tasks: list[tuple[str, str]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    overdue: list[str] = field(default_factory=list)  # orders handed to the buyer after the last chaser


def _chasers(db: Session, po_no: str, version: int) -> tuple[list[date], bool]:
    rows = db.execute(
        text("""
        select c.sent_at, e.status from supplier_chase c
        left join email_message e on e.message_id = c.message_id
        where c.po_no = :po and c.po_version = :v and c.kind = 'ack'
        order by c.sent_at, c.id
    """),
        {"po": po_no, "v": version},
    ).all()
    return [sent_at.astimezone(IST).date() for sent_at, _ in rows], any(status == "queued" for _, status in rows)


def chase_run(db: Session, tenant: str, *, as_of: date, now: datetime | None = None) -> ChaseResult:
    """Chase acknowledgements. Delivery reminders own every outstanding goods balance."""
    now = datetime.combine(as_of, (now or datetime.now(UTC)).astimezone(IST).timetz())
    result = ChaseResult()
    policy = autopilot_followup.policy_in_force(db, as_of)
    orders = (
        db.execute(
            text(
                "select no from po where status = 'sent' and acknowledged_version is distinct from version order by no"
            )
        )
        .scalars()
        .all()
    )
    for po_no in orders:
        po = dict(db.execute(text("select * from po where no = :p for update"), {"p": po_no}).mappings().one())
        if not dispatch.waiting_ack(po):
            continue
        version = int(po["version"])
        autopilot_followup.close_delivery_tasks(db, str(po_no), version)
        calendar = reference.calendar_for_location(db, po["ship_to_location"])
        sent_at = db.execute(
            text("select sent_at from po_version where po_no = :p and version = :v"),
            {"p": po_no, "v": version},
        ).scalar()
        if sent_at is None or not calendar.is_working_day(as_of):
            continue
        due = calendar.add_working_days(sent_at.astimezone(IST).date(), policy["supplier_ack_due_days"])
        sent, pending = _chasers(db, str(po_no), version)
        if pending:
            continue
        next_slot = (
            calendar.add_working_days(sent[-1], policy["supplier_chase_days"])
            if sent
            else (calendar.add_working_days(due, 1))
        )
        if as_of < next_slot:
            continue
        if len(sent) >= policy["supplier_chase_max"]:
            if _overdue_task(db, tenant, po, len(sent)):
                result.overdue.append(str(po_no))
            continue
        number = len(sent) + 1
        decision = autopilot_followup.gate(
            db,
            tenant,
            DECISION_REMIND,
            po,
            now=now,
            attempt_key=f"ack:{po_no}:{version}:{number}:{as_of}",
            facts={"authenticated": True, "policy_revision": policy["revision"]},
        )
        if decision["allowed"]:
            po["delivery_policy_revision"] = policy["revision"]
            _chase(db, tenant, po, version, number, now, result, decision)
        else:
            result.tasks.append((str(po_no), str(decision["reason_code"])))
        emails.commit_and_send(db)
    db.commit()
    return result


def _chase(
    db: Session,
    tenant: str,
    po: dict[str, Any],
    version: int,
    number: int,
    now: datetime,
    result: ChaseResult,
    decision: Mapping[str, Any],
) -> None:
    po_no, supplier = str(po["no"]), str(po["supplier_code"])
    contact = _contact(db, supplier)
    if contact is None:
        result.skipped.append(f"{po_no}:missing_supplier_contact")
        return
    link = supplier_links.url(supplier_links.issue(db, tenant, po_no, "respond", sent_to=contact[0]))
    body = _chaser_text(db, po_no, contact[1], version, link)
    subject = f"Reminder: please accept purchase order {po_no} (version {version})"
    stored = versions.issue_document(db, tenant, po_no)
    message_id = emails.send_linked_email(
        db,
        contact[0],
        subject,
        body,
        linked_type="po",
        linked_ref=po_no,
        document_ids=[stored.document_id] if stored else None,
    )
    versions.mail_carries(db, message_id, version)
    autopilot_followup.queue_mail(db, tenant, po, decision, message_id, now=now)
    db.execute(
        text("""
        insert into supplier_chase (po_no, kind, how, sent_at, po_version, ordinal, policy_revision, message_id)
        values (:p, 'ack', 'email', :n, :v, :o, :r, :message)
    """),
        {"p": po_no, "n": now, "v": version, "o": number, "r": po["delivery_policy_revision"], "message": message_id},
    )
    audit.record(
        db,
        AGENT,
        "supplier.chase",
        "po",
        po_no,
        after={"kind": "ack", "number": number, "version": version, "to": contact[0], "message": message_id},
    )
    result.emailed.append((po_no, "ack"))


def _overdue_task(db: Session, tenant: str, po: dict[str, Any], chasers: int) -> bool:
    """After the last chaser: one task for the order's buyer, escalating to the first active purchase manager, once per
    version (OP-14). True when it was made now."""
    po_no, version = str(po["no"]), int(po["version"])
    if db.execute(
        text("select 1 from task where kind = :k and payload->>'po_no' = :p and (payload->>'version')::int = :v"),
        {"k": OVERDUE_TASK, "p": po_no, "v": version},
    ).first():
        return False
    supplier = _supplier_name(db, str(po["supplier_code"]))
    sent = db.execute(
        text("select sent_at from po_version where po_no = :p and version = :v"), {"p": po_no, "v": version}
    ).scalar()
    from p2p.platform import notifications  # noqa: PLC0415 - logins live in the control database

    manager_code = db.execute(
        text("select code from org_user where designation = 'Purchase Manager' and active order by code limit 1")
    ).scalar()
    manager = notifications.login_of(db, tenant, str(manager_code)) if manager_code else None
    buyer = notifications.login_of(db, tenant, po.get("buyer")) if po.get("buyer") else None
    audit.record(
        db, AGENT, "po.ack_overdue", "po", po_no, after={"version": version, "chasers": chasers},
        reason=f"{supplier} has not acknowledged version {version} after {count(chasers, 'reminder')}",
    )  # fmt: skip
    tasks.create_task(
        db, tenant, kind=OVERDUE_TASK,
        title=f"{supplier} has not acknowledged {po_no} version {version} after {count(chasers, 'reminder')}"[:200],
        assignee=buyer or users.first_with_role(db, "Buyer"), sla_hours=OVERDUE_SLA_HOURS,
        escalation_chain=[int(manager)] if manager else None,
        calendar=reference.calendar_for_location(db, po["ship_to_location"]),
        payload={
            "po_no": po_no, "version": version, "sent_on": sent.astimezone(IST).date() if sent else None,
            "chasers": chasers, "reason_code": "no_confirmation", "link": f"#/purchase-orders/{po_no}",
            "next": "Call the supplier, record its acknowledgement with a note, send the order again, or cancel it",
        },
        actor=AGENT,
    )  # fmt: skip
    return True


def _chaser_text(db: Session, po_no: str, contact: str | None, version: int, link: str) -> str:
    sent = db.execute(
        text("select sent_at from po_version where po_no = :p and version = :v"), {"p": po_no, "v": version}
    ).scalar()
    when = f" on {sent.astimezone(IST):%d %b %Y}" if sent else ""
    return (
        _greeting(contact)
        + f"We sent you purchase order {po_no} (version {version}){when} and have not received your acceptance. "
        + f"Please accept it, or tell us what you can do, here: {link}\n"
        + _sign(db)
    )


def next_run(now: datetime) -> datetime:
    tomorrow = now.astimezone(IST).date() + timedelta(days=1)
    return datetime.combine(tomorrow, RUN_AT, tzinfo=IST).astimezone(UTC)


def schedule(tenant: str, run_at: datetime | None = None) -> int | None:
    """Queue the daily chase for a company unless one is already waiting."""
    return worker.enqueue_unique(tenant, JOB, {}, run_at or datetime.now(UTC))


@worker.register(JOB)
def _chase_job(ctx: worker.JobContext) -> None:
    with Session(routing.engine_for(ctx.tenant)) as db:
        chase_run(db, ctx.tenant, as_of=ctx.now.astimezone(IST).date(), now=ctx.now)
    worker.enqueue_unique(ctx.tenant, JOB, {}, next_run(ctx.now), exclude_id=ctx.id)


@worker.register("supplier_message")
def _message_job(ctx: worker.JobContext) -> None:
    from p2p.agents import capabilities  # noqa: PLC0415 - the switch imports the agents
    from p2p.ai_steps.gateway import Gateway  # noqa: PLC0415

    with Session(routing.engine_for(ctx.tenant)) as db:
        if capabilities.job_allowed(db, ctx.tenant, "supplier_message", ctx.payload):  # else handed to a person
            handle_email(db, ctx.tenant, int(ctx.payload["email_id"]), Gateway(), as_of=ctx.now.astimezone(IST).date())
    schedule(ctx.tenant)  # the daily chase keeps itself going once it has started
