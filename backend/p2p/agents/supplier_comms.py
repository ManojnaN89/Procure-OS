"""Read supplier mail, authenticate its sender and route trusted facts to the order services.

The reading step classifies and transcribes the message. The order services decide what its facts can change.
The acknowledgement job uses the receiving location's calendar. Delivery reminders also chase balances for Autopilot.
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

from p2p.agents import autonomy
from p2p.ai_steps import supplier_message as step
from p2p.ai_steps.evidence import canonical_unit
from p2p.ai_steps.quote_reading import _mentions_code
from p2p.ai_steps.runner import run_step
from p2p.formulas import deliveries, sender_auth
from p2p.formulas import material as material_rules
from p2p.formulas import supplier_changes as rules
from p2p.formulas.calendar import IST, business_today
from p2p.formulas.money import format_inr, format_qty
from p2p.formulas.words import count
from p2p.invoices import tolerances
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


def _tolerance(db: Session) -> tuple[int, Decimal]:
    """The supplier change limits on the day the change is read, from the tolerance version in force then."""
    tol = tolerances.in_force(db, business_today())
    return int(tol.decimal("supplier_date_days", "3")), tol.decimal("supplier_change_pct", "5")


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
    """Match the evidence against open order lines, preferring an explicit code."""
    open_lines = _open_lines(order)
    if not item:
        return open_lines[0] if len(open_lines) == 1 else None
    wanted = _norm(item)
    codes = [
        line
        for line in open_lines
        if (code := line["item_code"])
        and (wanted == _norm(code) or _mentions_code(item, code) or f"({_norm(code)})" in item.casefold())
    ]
    if codes:
        return codes[0] if len(codes) == 1 else None
    names = [
        line
        for line in open_lines
        if (name := _norm(line["description"] or ""))
        and wanted
        and (f" {wanted} " in f" {name} " or f" {name} " in f" {wanted} ")
    ]
    return names[0] if len(names) == 1 else None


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


def _draft_date_noted(db: Session, po_no: str, contact: str | None, requested: date) -> str:
    return (
        _greeting(contact)
        + f"Thank you. We have noted the delivery date of {requested:%d %b %Y} for purchase order {po_no}."
        + "\nPlease keep to it and tell us at once if it changes again.\n"
        + _sign(db)
    )


def _draft_date_refused(
    db: Session, po_no: str, contact: str | None, requested: date | None, latest: date | None
) -> str:
    asked = f"the delivery date of {requested:%d %b %Y}" if requested else "the new delivery date"
    limit = f" The latest we can accept without discussing it is {latest:%d %b %Y}." if latest else ""
    return (
        _greeting(contact)
        + f"We have received your request to move purchase order {po_no} to {asked}.{limit}"
        + " Please tell us whether you can deliver by then, or call us so that we can agree the way forward.\n"
        + _sign(db)
    )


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


def _draft_qty(db: Session, po_no: str, contact: str | None, qty: Decimal | None, ordered: Decimal | None) -> str:
    return (
        _greeting(contact)
        + f"We have received your message about the quantity on purchase order {po_no}"
        + (
            f" ({format_qty(qty)} against {format_qty(ordered)} ordered)"
            if qty is not None and ordered is not None
            else ""
        )
        + ". Please let us know by when the balance will follow; we will confirm whether we accept the change.\n"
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
    if reading.qty is not None and (line := _line_for(order, reading.item)) is not None:
        units = step.quantity_units(reading, f"{mail['subject'] or ''}\n{mail['body_text'] or ''}")
        if units - {canonical_unit(str(line["uom"]))}:
            why = f"the reply gives a different quantity unit from the order ({line['uom']})"
            task = _task(
                db,
                tenant,
                "supplier_change",
                f"Check the quantity unit in the reply to {po_no}",
                ("Buyer",),
                24,
                {"po_no": po_no, "email_id": int(mail["id"]), "reason": why},
            )
            return Handled("task", kind, why, task)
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
    legacy = not autopilot_followup.managed(db, as_of)
    if not legacy and kind in (
        "ack",
        "date_change",
        "delay",
        "partial_dispatch",
        "qty_change",
        "price_change",
        "reject",
    ):
        version = reply_version(db, mail, order)
        verdict = (mail["auth"] or {}).get("verdict")
        if version is not None and version < order["version"]:
            return _old_version(db, tenant, order, supplier, version)
        if version == order["version"] and verdict == sender_auth.PASS:
            handled = _record_mail_answer(db, tenant, order, supplier, mail, reading, as_of)
            if handled is not None:
                return handled
    if kind == "ack" and date_to_judge(order, reading):
        if legacy:
            return _dated_ack(db, tenant, order, supplier, contact_name, reading, mail, as_of)
        return _date(db, tenant, order, supplier, contact_name, reading, mail, on=as_of, automate=False)
    if kind == "ack":
        return _ack(db, tenant, order, supplier, reading, mail, as_of)
    if kind == "dispatch":
        return _dispatched(db, tenant, order, supplier, reading, mail, as_of)
    if kind in ("date_change", "delay", "partial_dispatch"):
        handled = _date(db, tenant, order, supplier, contact_name, reading, mail, on=as_of, automate=legacy)
        if kind == "partial_dispatch" and reading.qty is not None and _line_for(order, reading.item) is not None:
            handled.notes.append(_note_dispatch(db, tenant, order, reading, mail, as_of, whole=False)[1])
        return handled
    if kind == "qty_change":
        return _quantity(db, tenant, order, supplier, contact_name, reading, mail, automate=legacy)
    return _for_a_person(db, tenant, order, contact_name, reading, mail)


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
    status = "task" if result["status"] in ("declined", "to_buyer", "to_purchase_manager") else "applied"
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
    if (
        reading.type == "price_change"
        and line is not None
        and reading.new_price is not None
        and confirmation.already_asked(db, po_no, "price", int(line["line_no"]), str(reading.new_price))
    ):
        return Handled("noted", reading.type, "the same price change is already with the buyer")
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


def _gate(db: Session, decision: str, order: dict[str, Any], reading: step.SupplierMessage) -> autonomy.GateDecision:
    return autonomy.gate(db, decision, value=Decimal(order["total"]), confidence=reading.confidence)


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
    elif not autopilot_followup.managed(db, as_of):
        allowed = _gate(db, DECISION_CHANGE, order, reading)
        why = None if allowed.allowed else f"not recorded automatically: {allowed.reason}"
    else:
        why = "the authenticated answer needs review"
    if why is None:
        try:
            warnings = dispatch.acknowledge(
                db, po_no, AGENT, version=answers, via="email", promised=dates, note="acknowledged by email",
                today=as_of, tenant=tenant,
                detail=dispatch.AckDetail(address=address, email_id=int(mail["id"]), sender_auth=dict(mail["auth"] or {})),
            )  # fmt: skip
        except dispatch.DispatchError as exc:
            db.rollback()
            why = str(exc)
        else:
            autonomy.record_outcome(db, DECISION_CHANGE, auto=True, ref=f"po:{po_no}")
            if warnings:
                _task(
                    db, tenant, "supplier_change", f"{supplier} acknowledged {po_no} with a later date: {warnings[0]}",
                    ("Buyer",), 24, {"po_no": po_no, "warnings": warnings},
                )  # fmt: skip
            return Handled("applied", "ack", f"acknowledgement of version {answers} recorded")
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


def _dated_ack(
    db: Session, tenant: str, order: dict[str, Any], supplier: str, contact: str | None,
    reading: step.SupplierMessage, mail: Any, as_of: date,
) -> Handled:  # fmt: skip
    """An acknowledgement that gives another delivery date is a date change first (date_to_judge): a named line moves
    within the tolerance with no stock effect, else a proposal; no line named on an order of several, a proposal per
    line. Only when the date was applied is a waiting order's acknowledgement then recorded, with the lines' dates."""
    handled = _date(
        db, tenant, order, supplier, contact, reading.model_copy(update={"type": "date_change"}), mail, on=as_of
    )
    handled.kind = "ack"
    if handled.status == "applied" and order["status"] == "sent":
        now = _order(db, order["no"])
        assert now is not None
        acked = _ack(db, tenant, now, supplier, reading.model_copy(update={"new_date": None}), mail, as_of)
        handled.notes.append(acked.action)
        if acked.status != "applied":
            handled.status, handled.task_id = acked.status, acked.task_id
    return handled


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


def _date(
    db: Session,
    tenant: str,
    order: dict[str, Any],
    supplier: str,
    contact: str | None,
    reading: step.SupplierMessage,
    mail: Any,
    *,
    on: date,
    automate: bool = True,
) -> Handled:
    """A new delivery date, judged against the due date of the one line it is about (DF-27)."""
    po_no = order["no"]
    open_lines = _open_lines(order)
    line = _line_for(order, reading.item)
    category = db.scalar(
        text("select category_code from item where code = :item"), {"item": line["item_code"]}
    ) if line else None  # fmt: skip
    rule = tolerances.in_force(db, on)
    date_days = int(rule.decimal("supplier_date_days", "3", category))
    calendar, place = dispatch.ship_to_calendar(db, po_no)
    asked = reading.new_date or reading.balance_date
    current = _due(line) if line else None
    requested = rules.requested_date(current, asked, reading.delay_days) if line else asked
    if line is None:
        verdict = rules.Verdict(
            rules.OUT, f"the email names no line of the {count(len(open_lines), 'line')} on the order"
        )
    else:
        verdict = rules.judge_date(current, requested, date_days, calendar)
        if verdict.ok and requested is not None:
            problem = deliveries.check_promised(int(line["line_no"]), None, requested, 0, on, calendar, place)
            if problem:
                verdict = rules.Verdict(rules.OUT, problem)
    why = verdict.detail
    if verdict.ok and line is not None and requested is not None:
        late = _stock_effect(db, order, line, requested)
        allowed = (
            _gate(db, DECISION_CHANGE, order, reading)
            if automate
            else autonomy.GateDecision(False, "the supplier change requires buyer review")
        )
        if late is None and allowed.allowed:
            return _apply_date(db, order, supplier, contact, line, requested, current, verdict.detail, mail, rule.label)
        why = (
            f"within tolerance, but {late}" if late
            else f"within tolerance, but not applied automatically: {allowed.reason}"
        )  # fmt: skip
    latest = calendar.add_working_days(current, date_days) if current else None
    draft = (
        _draft_date_noted(db, po_no, contact, requested)
        if verdict.ok and requested
        else _draft_date_refused(db, po_no, contact, requested, latest)
    )
    task = _task(
        db, tenant, "supplier_change", f"{supplier} asks to move the delivery of {po_no}: {why}"[:200], ("Buyer",), 24,
        {
            "po_no": po_no, "email_id": int(mail["id"]), "line": line["line_no"] if line else None, "current": current,
            "requested": requested, "kind": reading.type, "within_tolerance": verdict.ok, "reply_draft": draft,
        },
    )  # fmt: skip
    proposed = []
    for ln in [line] if line else open_lines:
        new = requested if line else rules.requested_date(_due(ln), asked, reading.delay_days)
        if new is not None and new != _due(ln):
            proposed.append(confirmation.Proposed("date", ln["line_no"], new.isoformat()))
    _propose(db, tenant, order, proposed, reading, mail, task)
    return Handled("task", reading.type, f"not applied: {why}", task, draft)


def _stock_effect(db: Session, order: dict[str, Any], line: dict[str, Any], new: date) -> str | None:
    """Why the new date would hurt stock: it comes after the latest arrival of an open material requirement the line
    buys for (rule Q17); None when it would not."""
    from p2p.requests import supply_dates  # noqa: PLC0415 - material requests sit above orders

    buffer = supply_dates.buffer_days(db)
    for mr, need_by, place in db.execute(
        text(
            "select m.mr_no, m.need_by, m.location_code from material_request_line m "
            "join material_request_buy b on b.mr_line_id = m.id where m.status = 'open' "
            "and b.request_no = :r and b.request_line_no = :l order by m.need_by"
        ),
        {"r": line["request_no"], "l": line["request_line_no"]},
    ):
        latest = material_rules.latest_arrival(need_by, buffer, reference.calendar_for_location(db, place))
        if new > latest:
            return f"it would come after {mr} needs it ({need_by:%d %b %Y})"
    return None


def _apply_date(
    db: Session,
    order: dict[str, Any],
    supplier: str,
    contact: str | None,
    line: dict[str, Any],
    requested: date,
    current: date | None,
    detail: str,
    mail: Any,
    rule_label: str,
) -> Handled:
    """Move the promised date of that one line, and keep it as a commitment of the order's version."""
    po_no, line_no = order["no"], int(line["line_no"])
    db.execute(
        text("update po_line set promised_date = :d where po_no = :p and line_no = :l"),
        {"d": requested, "p": po_no, "l": line_no},
    )
    db.execute(
        text(
            "insert into po_commitment (po_no, po_line_no, promised_date, email_id, note, po_version, source) "
            "values (:p, :l, :d, :e, :n, :v, 'agent_date')"
        ),
        {"p": po_no, "l": line_no, "d": requested, "e": int(mail["id"]), "n": detail, "v": order["version"]},
    )
    audit.record(
        db, AGENT, "po.promised_date_change", "po", po_no,
        before={"line": line_no, "promised_date": current},
        after={"line": line_no, "promised_date": requested, "version": order["version"]},
        reason=detail, rule_version=rule_label,
    )  # fmt: skip
    autonomy.record_outcome(db, DECISION_CHANGE, auto=True, ref=f"po:{po_no}")
    from p2p.requests import material  # noqa: PLC0415 - material requests sit above orders

    material.after_event(db, None, po_no=po_no, why=f"{supplier} moved the delivery of {po_no}")
    draft = _draft_date_noted(db, po_no, contact, requested)
    _send(db, supplier, po_no, f"Delivery date noted: purchase order {po_no}", draft)
    return Handled(
        "applied", "date_change",
        f"line {line_no}: promised date moved to {requested:%d %b %Y} ({detail})", reply_draft=draft,
    )  # fmt: skip


def _quantity(
    db: Session,
    tenant: str,
    order: dict[str, Any],
    supplier: str,
    contact: str | None,
    reading: step.SupplierMessage,
    mail: Any,
    *,
    automate: bool = True,
) -> Handled:
    po_no = order["no"]
    _, pct = _tolerance(db)
    line = _line_for(order, reading.item)
    if line is None or reading.qty is None:
        why = "the message does not say which line it is about" if line is None else "the message gives no quantity"
        verdict = rules.Verdict(rules.OUT, why)
    else:
        verdict = rules.judge_quantity(Decimal(line["qty"]), reading.qty, pct)
    if verdict.ok and line is not None:
        allowed = (
            _gate(db, DECISION_CHANGE, order, reading)
            if automate
            else autonomy.GateDecision(False, "the supplier change requires buyer review")
        )
        if allowed.allowed:
            db.execute(
                text(
                    "insert into po_commitment (po_no, po_line_no, promised_qty, promised_date, email_id, note, "
                    "po_version, source) values (:p, :l, :q, :d, :e, :n, :v, 'agent_qty')"
                ),
                {
                    "p": po_no,
                    "l": line["line_no"],
                    "q": reading.qty,
                    "d": reading.balance_date or reading.new_date,
                    "e": int(mail["id"]),
                    "n": verdict.detail,
                    "v": order["version"],
                },
            )
            audit.record(
                db, AGENT, "po.commitment", "po", po_no,
                after={"line": line["line_no"], "promised_qty": reading.qty, "ordered": line["qty"]}, reason=verdict.detail,
            )  # fmt: skip
            autonomy.record_outcome(db, DECISION_CHANGE, auto=True, ref=f"po:{po_no}")
            return Handled(
                "applied", "qty_change", f"quantity noted as a commitment, the order is unchanged ({verdict.detail})"
            )
        why = f"within tolerance, but not applied automatically: {allowed.reason}"
    else:
        why = verdict.detail
    draft = _draft_qty(db, po_no, contact, reading.qty, Decimal(line["qty"]) if line else None)
    task = _task(
        db, tenant, "supplier_change", f"{supplier} can supply a different quantity on {po_no}: {why}"[:200], ("Buyer",), 24,
        {"po_no": po_no, "email_id": int(mail["id"]), "qty": reading.qty, "line": line["line_no"] if line else None, "reply_draft": draft},
    )  # fmt: skip
    if line is not None and reading.qty is not None:
        asked = [confirmation.Proposed("qty", line["line_no"], str(reading.qty))]
        _propose(db, tenant, order, asked, reading, mail, task)
    return Handled("task", "qty_change", f"not applied: {why}", task, draft)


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
    legacy = not autopilot_followup.managed(db, as_of)
    if not legacy and (mail["auth"] or {}).get("verdict") != sender_auth.PASS:
        return False, "the sender was not authenticated by our mail server"
    if (version is None and not legacy) or (version is not None and version != order["version"]):
        return False, "the dispatch does not refer to the current order version"
    shipped = reading.shipped_on or as_of
    expected = reading.new_date if reading.new_date and reading.new_date >= shipped else None
    try:
        recorded = dispatch_notes.record(
            db, tenant, po_no, quantities, shipped_on=shipped, actor=AGENT, source="email" if legacy else "mail", expected_on=expected, version=version or int(order["version"]), supplier_code=str(order["supplier_code"]), on=as_of,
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
        db,
        contact[0],
        subject,
        body,
        linked_type="po",
        linked_ref=po_no,
        supplier_code=supplier,
        document_ids=document_ids,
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


def _balance_lines(db: Session, po_no: str) -> list[tuple[str, Decimal, Decimal]]:
    rows = db.execute(
        text(
            "select description, qty, received_qty from po_line where po_no = :p and status in ('open', 'part_received') "
            "and received_qty < qty order by line_no"
        ),
        {"p": po_no},
    ).all()
    return [(r[0], Decimal(r[1]), Decimal(r[2])) for r in rows]


def _balance_late(db: Session, po_no: str, as_of: date) -> bool:
    """A part delivery whose balance is past its due date (or has none)."""
    dues = [
        deliveries.line_due(r[0], r[1])[0]
        for r in db.execute(
            text(
                "select promised_date, need_by from po_line where po_no = :p and status in ('open', 'part_received') "
                "and received_qty < qty"
            ),
            {"p": po_no},
        )
    ]
    return bool(dues) and any(d is None or d < as_of for d in dues)


def chase_run(db: Session, tenant: str, *, as_of: date, now: datetime | None = None) -> ChaseResult:
    """Chase acknowledgements and preserve the original balance job until Autopilot owns delivery."""
    now = datetime.combine(as_of, (now or datetime.now(UTC)).astimezone(IST).timetz())
    result = ChaseResult()
    policy = autopilot_followup.policy_in_force(db, as_of)
    legacy = not autopilot_followup.managed(db, as_of)
    orders = (
        db.execute(
            text(
                "select no from po where (status = 'sent' and acknowledged_version is distinct from version) "
                "or (:legacy and status = 'part_received') order by no"
            ),
            {"legacy": legacy},
        )
        .scalars()
        .all()
    )
    for po_no in orders:
        po = dict(db.execute(text("select * from po where no = :p for update"), {"p": po_no}).mappings().one())
        if legacy and po["status"] == "part_received":
            _chase_legacy_balance(db, tenant, po, policy, as_of, now, result)
            continue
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
            if sent:
                result.skipped.append(f"{po_no}:ack")
            continue
        if len(sent) >= policy["supplier_chase_max"]:
            if _overdue_task(db, tenant, po, len(sent)):
                result.overdue.append(str(po_no))
            else:
                result.skipped.append(f"{po_no}:ack")
            continue
        number = len(sent) + 1
        decision = None if legacy else _ack_gate(db, tenant, po, policy, as_of, now, number)
        po["delivery_policy_revision"] = policy["revision"]
        if decision is None or decision["allowed"]:
            _chase(db, tenant, po, version, number, now, result, decision)
        else:
            result.tasks.append((str(po_no), str(decision["reason_code"])))
        emails.commit_and_send(db)
    db.commit()
    return result


def _ack_gate(
    db: Session,
    tenant: str,
    po: dict[str, Any],
    policy: dict[str, Any],
    day: date,
    now: datetime,
    number: int,
) -> Mapping[str, Any]:
    return autopilot_followup.gate(
        db,
        tenant,
        DECISION_REMIND,
        po,
        now=now,
        attempt_key=f"ack:{po['no']}:{po['version']}:{number}:{day}",
        facts={"authenticated": True, "policy_revision": policy["revision"]},
    )


def _chase_legacy_balance(
    db: Session,
    tenant: str,
    po: dict[str, Any],
    policy: dict[str, Any],
    day: date,
    now: datetime,
    result: ChaseResult,
) -> None:
    po_no = str(po["no"])
    calendar = reference.calendar_for_location(db, po["ship_to_location"])
    if not calendar.is_working_day(day) or not _balance_late(db, po_no, day):
        return
    prior = (
        db.execute(
            text("select sent_at from supplier_chase where po_no = :p and kind = 'balance' order by sent_at"),
            {"p": po_no},
        )
        .scalars()
        .all()
    )
    if len(prior) >= policy["supplier_chase_max"] or (
        prior and day < calendar.add_working_days(prior[-1].astimezone(IST).date(), policy["supplier_chase_days"])
    ):
        result.skipped.append(f"{po_no}:balance")
        return
    po["delivery_policy_revision"] = policy["revision"]
    _chase(db, tenant, po, int(po["version"]), len(prior) + 1, now, result, None, kind="balance")
    emails.commit_and_send(db)


def _chase(
    db: Session,
    tenant: str,
    po: dict[str, Any],
    version: int,
    number: int,
    now: datetime,
    result: ChaseResult,
    decision: Mapping[str, Any] | None,
    *,
    kind: str = "ack",
) -> None:
    po_no, supplier = str(po["no"]), str(po["supplier_code"])
    contact = _contact(db, supplier)
    legacy_gate = (
        autonomy.gate(db, DECISION_REMIND, value=Decimal(po["total"]), confidence=1.0) if decision is None else None
    )
    allowed = contact is not None and (legacy_gate is None or legacy_gate.allowed)
    link = (
        supplier_links.url(supplier_links.issue(db, tenant, po_no, "respond", sent_to=contact[0]))
        if (kind == "ack" and allowed and contact is not None)
        else None
    )
    body = _chaser_text(db, po_no, contact[1] if contact else None, version, link, kind=kind)
    if not allowed or contact is None:
        why = (
            legacy_gate.reason
            if legacy_gate is not None and not legacy_gate.allowed
            else "no supplier email is on file"
        )
        with Session(db.connection(), join_transaction_mode="create_savepoint") as task_db:
            task_id = _task(
                task_db,
                tenant,
                "supplier_chase",
                f"Chase {supplier} about {po_no}",
                ("Buyer",),
                24,
                {"po_no": po_no, "kind": kind, "version": version, "draft": body, "why_not_automatic": why},
            )
        db.execute(
            text(
                "insert into supplier_chase (po_no, kind, how, sent_at, task_id, po_version, ordinal, policy_revision) "
                "values (:p, :kind, 'task', :n, :task, :v, :o, :r)"
            ),
            {
                "p": po_no,
                "kind": kind,
                "n": now,
                "task": task_id,
                "v": version,
                "o": number,
                "r": po["delivery_policy_revision"],
            },
        )
        audit.record(
            db,
            AGENT,
            "supplier.chase",
            "po",
            po_no,
            after={"kind": kind, "how": "task", "task": task_id, "number": number, "version": version},
            reason=why,
        )
        result.tasks.append((po_no, kind))
        return
    subject = (
        f"Reminder: please accept purchase order {po_no}" + (f" (version {version})" if version > 1 else "")
        if kind == "ack"
        else (f"Balance of purchase order {po_no}")
    )
    stored = versions.issue_document(db, tenant, po_no) if kind == "ack" else None
    message_id = emails.send_linked_email(
        db,
        contact[0],
        subject,
        body,
        linked_type="po",
        linked_ref=po_no,
        supplier_code=supplier,
        document_ids=[stored.document_id] if stored else None,
    )
    versions.mail_carries(db, message_id, version)
    if decision is not None:
        autopilot_followup.queue_mail(db, tenant, po, decision, message_id, now=now)
    else:
        autonomy.record_outcome(db, DECISION_REMIND, auto=True, ref=f"{po_no}:{kind}")
    db.execute(
        text("""
        insert into supplier_chase (po_no, kind, how, sent_at, po_version, ordinal, policy_revision, message_id)
        values (:p, :kind, 'email', :n, :v, :o, :r, :message)
    """),
        {
            "p": po_no,
            "kind": kind,
            "n": now,
            "v": version,
            "o": number,
            "r": po["delivery_policy_revision"],
            "message": message_id,
        },
    )
    audit.record(
        db,
        AGENT,
        "supplier.chase",
        "po",
        po_no,
        after={
            "kind": kind,
            "how": "email",
            "number": number,
            "version": version,
            "to": contact[0],
            "message": message_id,
        },
    )
    result.emailed.append((po_no, kind))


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


def _chaser_text(db: Session, po_no: str, contact: str | None, version: int, link: str | None, *, kind: str) -> str:
    if kind == "ack":
        sent = db.execute(
            text("select sent_at from po_version where po_no = :p and version = :v"), {"p": po_no, "v": version}
        ).scalar()
        when = f" on {sent.astimezone(IST):%d %b %Y}" if sent else ""
        here = (
            f", here (the link works once and asks for a code we email to you): {link}"
            if link
            else " by replying to this email"
        )
        return (
            _greeting(contact)
            + f"We sent you purchase order {po_no} (version {version}){when} and have not received your acceptance. "
            + f"Please accept it, or tell us what you can do{here}\n"
            + _sign(db)
        )
    lines = "\n".join(
        f"  {n}. {name}: {format_qty(qty)} ordered, {format_qty(got)} received, {format_qty(qty - got)} to come"
        for n, (name, qty, got) in enumerate(_balance_lines(db, po_no), start=1)
    )
    return (
        _greeting(contact)
        + f"The delivery against purchase order {po_no} is not complete:\n{lines}\n\nPlease confirm the date by which the balance will "
        + "be delivered.\n"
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
