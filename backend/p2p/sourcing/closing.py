"""The closing of a request for quotation (task 12.6, block 6): extensions and the no-response case.

An RFQ closes at the end of its due date, India time (OP-1); a first quote received later is refused (orders/quotes.py).
A buyer may move the closing date to a later working day with a reason, as often as needed (OP-5): every invited
supplier that has not declined is told in fixed words. The daily reminder job also looks at every RFQ that closed
without a selection: when fewer quotes count than the RFQ wants (OP-7), the RFQ's buyer gets one case per closing
(a `rfq_no_response` task, escalating to the purchase manager). Nothing else is automatic (AT-10): no mail to a
supplier, no extension, no award, no new invitation. The case is completed when the RFQ is extended, fully awarded,
its award is proposed (a period RFQ) or it is cancelled.
"""

from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.words import count
from p2p.platform import audit, emails, notifications, permissions, reference, tasks, users, worker
from p2p.platform.sod import Actor

ACTOR = Actor("service", "rfq-closing")
NO_RESPONSE = "rfq_no_response"
NO_RESPONSE_SLA_HOURS = 18  # two working days
NEXT = "Extend the closing date, select from the quotes received with a reason, or change the lines' route"


# An invited supplier (alias `rs`, a row of rfq_supplier) that has not replied: no quote, no decline, no quote draft and
# no mail in from its address. The reminders, the resend and the RFQ page's Resend button all use it.
NOT_REPLIED = (
    "rs.invited_at is not null and rs.responded_at is null and not rs.declined and rs.email is not null "
    "and not exists (select 1 from quote_draft d where d.rfq_no = rs.rfq_no and d.supplier_code = rs.supplier_code) "
    "and not exists (select 1 from email_message m where m.direction = 'in' and m.linked_type = 'rfq' "
    "and m.linked_id = rs.rfq_no and strpos(lower(m.from_addr), lower(rs.email)) > 0)"
)


def not_replied(db: Session, rfq_no: str) -> list[str]:
    """The invited suppliers of the RFQ that have not replied, by code."""
    return [
        str(code)
        for code in db.execute(
            text(f"select rs.supplier_code from rfq_supplier rs where rs.rfq_no = :n and {NOT_REPLIED} order by 1"),  # noqa: S608 - fixed text
            {"n": rfq_no},
        ).scalars()
    ]


class ClosingError(Exception):
    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


def buyer_of(db: Session, tenant: str, rfq_no: str) -> int:
    """The login of the RFQ's buyer, else the first buyer of the company."""
    code = db.execute(text("select buyer from rfq where no = :n"), {"n": rfq_no}).scalar()
    found = notifications.login_of(db, tenant, str(code)) if code else None
    return found if found is not None else users.first_with_role(db, "Buyer")


# ---- extending ------------------------------------------------------------------------------------------------------


def extend(db: Session, rfq_no: str, user_id: int, new_date: date, reason: str, *, today: date) -> dict[str, Any]:
    """Move the closing date of an RFQ that is out to a later working day, and tell the suppliers. Commits."""
    if not (reason or "").strip():
        raise ClosingError("a reason is needed to extend the closing date")
    from p2p.orders import autopilot_release
    from p2p.platform.outbox import tenant_of
    from p2p.sourcing import autopilot_buying, replies, rfq_document

    autopilot_release.lock_cases(db, autopilot_release.rfq_cases(db, rfq_no))
    rfq = (
        db.execute(
            text("select * from rfq where no = :n for update"),
            {"n": rfq_no},
        )
        .mappings()
        .first()
    )
    if rfq is None:
        raise ClosingError(f"{rfq_no} does not exist", 404)
    if rfq["status"] != "sent":
        raise ClosingError(
            f"{rfq_no} is {rfq['status']}; only an RFQ that is out with the suppliers can be extended", 409
        )
    if new_date <= today:
        raise ClosingError(f"the new closing date must be after today ({today:%d %b %Y})")
    if not reference.calendar_for_location(db, rfq["delivery_location"]).is_working_day(new_date):
        raise ClosingError(f"{new_date:%d %b %Y} is not a working day")
    old_date = rfq["due_date"]
    if new_date <= old_date:
        raise ClosingError(f"the new closing date must be after the current one ({old_date:%d %b %Y})")
    db.execute(
        text("update rfq set due_date = :d, autopilot_closed_at = null, autopilot_cutoff = null where no = :n"),
        {"d": new_date, "n": rfq_no},
    )
    updated = {**rfq, "due_date": new_date, "revision": rfq_document.revision(db, rfq_no) + 1}
    mailed = _tell_suppliers(db, updated, today)
    actor = Actor("user", str(user_id))
    to_read = replies.release_late(db, rfq_no, new_date, actor)
    audit.record(
        db, actor, "rfq.extend", "rfq", rfq_no, before={"due_date": old_date},
        after={"from": old_date, "to": new_date, "due_date": new_date, "mailed": mailed}, reason=reason.strip(),
    )  # fmt: skip
    emails.commit_and_send(db)
    for email_id in to_read:  # after the commit, so the reading finds the refused draft gone
        worker.enqueue(tenant_of(db), "read_supplier_reply", {"email_id": email_id}, key=f"email:{email_id}")
    if rfq["autopilot_policy_revision"] is not None:
        autopilot_buying.schedule_close(tenant_of(db), {"no": rfq_no, "due_date": new_date})
    settle(db, rfq_no, "the closing date was extended")
    return {"due_date": new_date.isoformat(), "mailed": mailed, **({"reread": len(to_read)} if to_read else {})}


def resend(db: Session, rfq_no: str, user_id: int, *, today: date) -> dict[str, Any]:
    """Send the request for quotation again, with its documents, to the invited suppliers that have not replied.

    A supplier that has replied (a quote draft or an inbound mail counts), declined or was never sent the request is
    left out, as are the other reminders' rules (`reminders.run`): this is the buyer asking again in full, not a
    reminder, so no reminder is counted. Only while the RFQ is out and still open. Commits."""
    from p2p.orders import autopilot_release

    autopilot_release.lock_cases(db, autopilot_release.rfq_cases(db, rfq_no))
    rfq = db.execute(text("select * from rfq where no = :n for update"), {"n": rfq_no}).mappings().first()
    if rfq is None:
        raise ClosingError(f"{rfq_no} does not exist", 404)
    permissions.need(db, user_id, "rfq.send", location=rfq["delivery_location"])
    if rfq["status"] != "sent":
        raise ClosingError(
            f"{rfq_no} is {rfq['status']}; only an RFQ that is out with the suppliers can be resent", 409
        )
    if rfq["due_date"] < today:
        raise ClosingError(f"{rfq_no} closed on {rfq['due_date']:%d %b %Y}; it cannot be resent", 409)
    codes = not_replied(db, rfq_no)
    category = db.execute(text("select name from item_category where code = :c"), {"c": rfq["category_code"]}).scalar()
    mailed = _tell_suppliers(
        db, dict(rfq), today, extended=False, only=codes, category=str(category) if category else None
    )
    audit.record(
        db, Actor("user", str(user_id)), "rfq.resend", "rfq", rfq_no,
        after={"suppliers": codes, "mailed": mailed},
    )  # fmt: skip
    emails.commit_and_send(db)
    return {"mailed": mailed, "suppliers": codes}


def _tell_suppliers(
    db: Session,
    rfq: dict[str, Any],
    today: date,
    *,
    extended: bool = True,
    only: Any = None,
    category: str | None = None,
) -> int:
    from p2p.orders import autopilot_release
    from p2p.sourcing import quote_sheet, rfq_document, service  # noqa: PLC0415 - the service imports neighbours

    rfq_no = str(rfq["no"])
    cases = autopilot_release.rfq_cases(db, rfq_no)
    company = service.company_name(db)
    lines = rfq_document.lines(db, rfq_no, today)
    rows = db.execute(
        text(
            "select rs.supplier_code, rs.email, (select c.name from supplier_contact c where c.supplier_code = rs.supplier_code "
            "and lower(c.email) = lower(rs.email) limit 1) from rfq_supplier rs where rs.rfq_no = :n "
            "and rs.invited_at is not null and not rs.declined and rs.email is not null order by rs.supplier_code"
        ),
        {"n": rfq_no},
    ).all()
    if only is not None:
        rows = [row for row in rows if str(row[0]) in only]
    for supplier_code, address, contact in rows:
        code = str(supplier_code)
        mail = service.invitation_mail(
            db, rfq, lines, code, contact, company=company, extended=extended, category=category
        )
        pdf_id = rfq_document.keep(db, rfq_no, code, mail.pdf, version=mail.revision) if mail.pdf else None
        message = emails.send_linked_email(
            db, str(address), mail.subject, mail.body, linked_type="rfq", linked_ref=rfq_no, supplier_code=code,
            attachments=[(service.form_name(rfq_no), quote_sheet.CONTENT_TYPE, mail.form)],
            document_ids=[pdf_id] if pdf_id else [],
        )  # fmt: skip
        autopilot_release.associate(db, "mail", message, cases)
    return len(rows)


# ---- the no-response case -------------------------------------------------------------------------------------------


def settle(db: Session, rfq_no: str, why: str) -> int:
    """Complete the RFQ's open no-response cases (extended, awarded, proposed or cancelled). Commits."""
    ids = [
        int(r[0])
        for r in db.execute(
            text("select id from task where kind = :k and status in ('open', 'overdue') and payload->>'rfq_no' = :n"),
            {"k": NO_RESPONSE, "n": rfq_no},
        )
    ]
    for task_id in ids:
        audit.record(db, ACTOR, "rfq.no_response_settled", "task", task_id, reason=why)
        tasks.complete_task(db, task_id, None)
    return len(ids)


def _closed_without_selection(db: Session, as_of: date) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in db.execute(
            text(
                "select r.no, r.due_date from rfq r where r.status = 'sent' and r.due_date < :d and r.autopilot_policy_revision is null and not exists ("
                "select 1 from award a where a.rfq_no = r.no and a.lapsed_at is null "
                "and a.status in ('final', 'approved', 'proposed')) order by r.no"
            ),
            {"d": as_of},
        ).mappings()
    ]


def run(db: Session, tenant: str, as_of: date) -> list[str]:
    """Every RFQ out with the suppliers that closed before `as_of` without a selection: its ranking is written, and a
    case opens when too few quotes count (once per closing). Returns the RFQs a case was opened for."""
    from p2p.orders import quotes  # noqa: PLC0415 - orders build on sourcing
    from p2p.sourcing import notes  # noqa: PLC0415

    for (rfq_no,) in db.execute(
        text(
            "select distinct t.payload->>'rfq_no' from task t join rfq r on r.no = t.payload->>'rfq_no' "
            "where t.kind = :k and t.status in ('open', 'overdue') and r.status <> 'sent'"
        ),
        {"k": NO_RESPONSE},
    ).all():
        settle(db, str(rfq_no), "the RFQ is no longer out with the suppliers")
    opened: list[str] = []
    for rfq in _closed_without_selection(db, as_of):
        rfq_no, due = str(rfq["no"]), rfq["due_date"]
        notes.on_quote(db, rfq_no)
        comp = quotes.comparison(db, rfq_no, as_of)
        if comp.counting >= comp.min_quotes:
            continue
        if db.execute(
            text("select 1 from task where kind = :k and payload->>'rfq_no' = :n and payload->>'due_date' = :d"),
            {"k": NO_RESPONSE, "n": rfq_no, "d": due.isoformat()},
        ).first():
            continue  # once per closing
        _open_case(db, tenant, rfq_no, due, comp)
        opened.append(rfq_no)
    return opened


def _open_case(db: Session, tenant: str, rfq_no: str, due: date, comp: Any) -> int:
    invited = db.execute(
        text("select supplier_code, declined from rfq_supplier where rfq_no = :n order by supplier_code"), {"n": rfq_no}
    ).all()
    answered = sorted(s["supplier_code"] for s in comp.suppliers)
    declined = sorted(str(r[0]) for r in invited if r[1])
    silent = sorted(str(r[0]) for r in invited if not r[1] and str(r[0]) not in answered)
    k = comp.counting
    title = (
        f"{rfq_no} closed on {due:%d %b %Y} with no quotes"
        if k == 0
        else f"{rfq_no} closed on {due:%d %b %Y} with {k} of {comp.min_quotes} quotes wanted"
    )
    payload = {
        "rfq_no": rfq_no, "due_date": due.isoformat(), "answered": answered, "silent": silent, "declined": declined,
        "counting": k, "min_quotes": comp.min_quotes, "next": NEXT, "link": f"#/rfqs/{rfq_no}",
    }  # fmt: skip
    audit.record(
        db, ACTOR, "rfq.no_response", "rfq", rfq_no, after=payload,
        reason=f"{count(k, 'quote')} counted at closing; {comp.min_quotes} wanted",
    )  # fmt: skip
    db.commit()
    buyer = buyer_of(db, tenant, rfq_no)
    return tasks.create_task(
        db, tenant, kind=NO_RESPONSE, title=title, assignee=buyer, sla_hours=NO_RESPONSE_SLA_HOURS,
        escalation_chain=notifications.purchase_manager_chain(db, tenant, never=buyer), payload=payload,
        actor=ACTOR, email=False,
    )  # fmt: skip
