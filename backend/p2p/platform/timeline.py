"""The clean timeline of an order (its History tab) and of a quotation request (its Activity tab): one line for each
thing that happened, oldest first, as date and time, who, and what in a sentence. System steps say "Automated action".

Everything is read from where it was recorded: the audit log for decisions and sends (only the actions named here are
shown, the rest of the log is noise to a buyer), and the tables for goods receipts, dispatch notes, quotes, awards and
supplier mail. A line is never made up: a step with no record is not in the timeline.
"""

from datetime import date, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.invoice_holds import REASON_WORDS
from p2p.formulas.money import format_inr, format_qty
from p2p.orders import changes
from p2p.platform.doc_messages import AUTOMATED, KIND_WORDS, people_names

Event = dict[str, Any]


def _day(value: date | datetime | str | None) -> str:
    if isinstance(value, str):
        value = date.fromisoformat(value[:10])
    if isinstance(value, datetime):
        value = value.date()
    return f"{value.day} {value:%b %Y}" if value else ""


def _names(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}" if items else ""


class _Who:
    """Who did it, from an audit row's actor or a stored user: a person's name, or an automated action."""

    def __init__(self, db: Session) -> None:
        self.names = people_names(db)
        self.suppliers = {
            str(c): str(n)
            for c, n in db.execute(text("select code, coalesce(trade_name, legal_name, code) from supplier"))
        }

    def person(self, who: Any) -> tuple[str, bool]:
        name = self.names.get(str(who).removeprefix("user:")) if who not in (None, "") else None
        return (name, False) if name else (AUTOMATED, True)

    def actor(self, kind: str, actor_id: str, supplier: str | None = None) -> tuple[str, bool]:
        if kind == "user":
            return self.names.get(str(actor_id).removeprefix("user:"), "A former colleague"), False
        if kind == "service" and str(actor_id).startswith("supplier-link:"):
            return (supplier or "The supplier"), False
        return AUTOMATED, True


def _event(at: Any, who: tuple[str, bool], what: str) -> Event:
    return {"at": at.isoformat() if hasattr(at, "isoformat") else at, "who": who[0], "automated": who[1], "what": what}


MADE_AND_SENT = {"rfq": ("rfq.create", "rfq.send"), "po": ("po.create", "po.send")}


def made_and_sent(db: Session, entity: str, no: str, who: _Who | None = None) -> dict[str, Event]:
    """When and by whom a quotation request or an order was made (`made`) and last sent (`sent`), from the audit log.
    The History of the request it came from and the document's own timeline both read these rows, so they cannot tell
    two stories; a step with no audit row is absent."""
    who = who or _Who(db)
    made, sent = MADE_AND_SENT[entity]
    found: dict[str, Event] = {}
    for row in _audit(db, entity, no, (made, sent)):
        event = _event(row["at"], who.actor(row["actor_type"], row["actor_id"]), "")
        if row["action"] == made:
            found.setdefault("made", event)
        else:
            found["sent"] = event
    return found


def _audit(db: Session, entity: str, ref: str, actions: tuple[str, ...]) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in db.execute(
            text(
                "select at, action, actor_type, actor_id, before, after, reason from audit_event "
                "where entity = :e and entity_id = :r and action = any(:a) order by at, id"
            ),
            {"e": entity, "r": ref, "a": list(actions)},
        ).mappings()
    ]


# ---- the order ---------------------------------------------------------------------------------------------------

PO_ACTIONS = (
    "po.create", "po.submit", "po.approved", "po.auto_approve", "po.reject", "po.return", "po.send",
    "po.acknowledge", "po.supplier_answer", "po.cancel", "po.close_balance", "po.short_close", "po.reminder_sent",
    "po.message_sent", "po.promised_date_change", "po.reopen", "po.change_rejected",
)  # fmt: skip


def _po_audit_line(db: Session, who: _Who, row: dict[str, Any], po: dict[str, Any]) -> Event | None:
    action, after = row["action"], row["after"] or {}
    supplier = who.suppliers.get(str(po["supplier_code"]), str(po["supplier_code"]))
    actor = who.actor(row["actor_type"], row["actor_id"], supplier)
    version = after.get("version")
    source = (
        f" from {po['rfq_no']}"
        if po["rfq_no"]
        else f" from contract {po['contract_code']}"
        if po["contract_code"]
        else ""
    )
    nth = f" (version {version})" if version and int(version) > 1 else ""
    what: str | None = {
        "po.create": f"Order created{source}",
        "po.submit": "Sent for approval",
        "po.approved": "Approved",
        "po.auto_approve": "Approved by the value rule",
        "po.reject": f"Rejected{': ' + row['reason'] if row['reason'] else ''}",
        "po.return": f"Sent back{': ' + row['reason'] if row['reason'] else ''}",
        "po.send": f"Issued and sent to {supplier}{nth}",
        "po.cancel": f"Cancelled{': ' + row['reason'] if row['reason'] else ''}",
        "po.close_balance": "Closed what was still to come",
        "po.short_close": "Closed what was still to come",
        "po.message_sent": "Replied to the supplier",
        "po.reopen": "Reopened the supplier's answer",
        "po.change_rejected": "Declined the supplier's change request",
    }.get(action)
    if action == "po.acknowledge":
        days = sorted({_day(v) for v in (after.get("lines") or {}).values() if v})
        by_supplier = after.get("via") in ("link", "email")
        head = (
            f"Accepted version {version}"
            if by_supplier
            else f"Recorded the supplier's confirmation of version {version}"
        )
        what = head + (f" · delivery {_names(days)}" if days else "")
        actor = (supplier, False) if by_supplier else actor
    elif action == "po.supplier_answer":
        kind = after.get("kind") or (after.get("answer") or {}).get("kind")
        what = {"decline": "Declined the order", "change": "Asked for a change"}.get(str(kind))
    elif action == "po.reminder_sent":
        what = f"Reminder sent to {supplier} ({'delivery' if after.get('kind') == 'delivery' else 'order not yet confirmed'})"
    elif action == "po.promised_date_change":
        what = f"Delivery date of item {after.get('line')} moved to {_day(after.get('promised_date'))} (read from the supplier's email)"
    return _event(row["at"], actor, what) if what else None


def _versions(db: Session, who: _Who, po_no: str) -> list[Event]:
    """One line for each revision: what changed, and whether the supplier asked for it."""
    asked = {
        int(r["version_made"]): r
        for r in db.execute(
            text(
                "select version_made, decided_by from po_change where po_no = :n and status = 'accepted' "
                "and version_made is not null order by id"
            ),
            {"n": po_no},
        ).mappings()
    }
    out = []
    for h in changes.history(db, po_no):
        said = "; ".join(h["said"]) or "changed"
        request = asked.get(int(h["version"]))
        by = who.names.get(str(request["decided_by"]).removeprefix("user:")) if request else None
        why = f"supplier asked; accepted by {by}" if request and by else "supplier asked" if request else None
        out.append(
            _event(
                h["at"],
                (h["by"] or AUTOMATED, h["by"] is None),
                f"Version {h['version']}: {said}" + (f" ({why})" if why else ""),
            )
        )
    return out


def _receipts(db: Session, who: _Who, po_no: str) -> list[Event]:
    rows = db.execute(
        text(
            "select g.no, g.created_at, g.received_by, l.description, l.uom, x.qty_received, x.qty_rejected, l.qty "
            "from goods_receipt g join gr_line x on x.gr_no = g.no "
            "join po_line l on l.po_no = x.po_no and l.line_no = x.po_line_no "
            "where g.po_no = :n and g.status = 'posted' order by g.created_at, g.no, x.po_line_no"
        ),
        {"n": po_no},
    ).mappings()
    out = []
    for r in rows:
        rejected = f", {format_qty(r['qty_rejected'])} rejected" if r["qty_rejected"] else ""
        out.append(
            _event(
                r["created_at"],
                who.person(r["received_by"]),
                f"Received {r['no']} · {r['description']} {format_qty(r['qty_received'])} of {format_qty(r['qty'])} {r['uom'] or ''}".rstrip()
                + rejected,
            )  # fmt: skip
        )
    return out


def _dispatches(db: Session, who: _Who, po: dict[str, Any]) -> list[Event]:
    supplier = who.suppliers.get(str(po["supplier_code"]), str(po["supplier_code"]))
    rows = db.execute(
        text(
            "select n.id, n.created_at, coalesce(n.source_ref, n.invoice_no, n.lr_no) as ref, n.shipped_on, "
            "string_agg(l.description || ' ' || trim(trailing '.' from trim(trailing '0' from d.qty::text)), ', ') as items "
            "from dispatch_note n join dispatch_note_line d on d.note_id = n.id "
            "join po_line l on l.po_no = n.po_no and l.line_no = d.po_line_no "
            "where n.po_no = :n group by n.id order by n.created_at, n.id"
        ),
        {"n": po["no"]},
    ).mappings()
    return [
        _event(
            r["created_at"],
            (supplier, False),
            f"Dispatch note{' ' + r['ref'] if r['ref'] else ''} · {r['items']} · shipped {_day(r['shipped_on'])}",
        )
        for r in rows
    ]


def _reminders_and_mail(db: Session, who: _Who, po: dict[str, Any]) -> list[Event]:
    supplier = who.suppliers.get(str(po["supplier_code"]), str(po["supplier_code"]))
    out = [
        _event(
            r["sent_at"],
            (AUTOMATED, True),
            f"{'Delivery reminder' if r['kind'] == 'delivery' else 'Reminder'} sent to {supplier}",
        )
        for r in db.execute(
            text("select sent_at, kind from supplier_chase where po_no = :n and how = 'email' order by sent_at"),
            {"n": po["no"]},
        ).mappings()
    ]
    out += [
        _event(r["sent_at"], (AUTOMATED, True), f"Delivery reminder sent to {supplier}")
        for r in db.execute(
            text("select sent_at from delivery_reminder where po_no = :n and sent_to is not null order by sent_at"),
            {"n": po["no"]},
        ).mappings()
    ]
    out += [
        _event(
            r["created_at"],
            (AUTOMATED, True),
            "Read supplier email: "
            + KIND_WORDS.get(str(r["kind"]), "could not be read")
            + (f" · {r['action']}" if r["action"] else ""),
        )  # fmt: skip
        for r in db.execute(
            text(
                "select created_at, kind, action from supplier_message where linked_type = 'po' and linked_ref = :n "
                "order by id"
            ),
            {"n": po["no"]},
        ).mappings()
    ]
    return out


def _invoices(db: Session, who: _Who, po_no: str, readable: set[str]) -> list[Event]:
    return [
        _event(r["created_at"], who.person(r["entered_by"]), f"Entered invoice {r['no']}")
        for r in db.execute(
            text(
                "select i.no, i.created_at, i.entered_by from invoice i where i.type = 'invoice' and i.status <> 'cancelled' "
                "and exists (select 1 from invoice_line l where l.invoice_no = i.no and l.po_no = :n) order by i.created_at"
            ),
            {"n": po_no},
        ).mappings()
        if r["no"] in readable
    ]


def order_timeline(db: Session, po_no: str, *, readable_invoices: set[str] | None = None) -> list[Event]:
    """The order's timeline. `readable_invoices` are the invoice numbers the caller may see; none are shown by default."""
    po = db.execute(text("select * from po where no = :n"), {"n": po_no}).mappings().first()
    if po is None:
        return []
    who = _Who(db)
    events = [e for row in _audit(db, "po", po_no, PO_ACTIONS) if (e := _po_audit_line(db, who, row, dict(po)))]
    events += _versions(db, who, po_no) + _receipts(db, who, po_no) + _dispatches(db, who, dict(po))
    events += _reminders_and_mail(db, who, dict(po)) + _invoices(db, who, po_no, readable_invoices or set())
    return sorted(events, key=lambda e: e["at"] or "")


# ---- the quotation request ----------------------------------------------------------------------------------------


def _items(db: Session, rfq_no: str, lines: list[int]) -> str:
    rows = db.execute(
        text("select line_no, coalesce(description, item_code) as name, qty from rfq_line where rfq_no = :n"),
        {"n": rfq_no},
    ).mappings()
    named = {r["line_no"]: f"{r['name']} ({format_qty(r['qty'])})" for r in rows}
    return _names([named.get(n, f"item {n}") for n in lines])


def _quotes(db: Session, who: _Who, rfq_no: str) -> list[Event]:
    out = []
    drafts = {
        int(r["email_id"]): r
        for r in db.execute(
            text("select email_id, status, decided_by, decided_at, created_at from quote_draft where rfq_no = :n"),
            {"n": rfq_no},
        ).mappings()
    }
    for q in db.execute(
        text(
            "select q.no, q.supplier_code, q.revision, q.received_at, q.channel, q.entered_by, q.email_id, "
            "(select count(*) from quote_line l where l.quote_no = q.no) as items, "
            "(select count(*) from rfq_line f where f.rfq_no = q.rfq_no) as total from quote q where q.rfq_no = :n "
            "order by q.received_at, q.no"
        ),
        {"n": rfq_no},
    ).mappings():
        supplier = who.suppliers.get(q["supplier_code"], q["supplier_code"])
        revised = f" (revision {q['revision']})" if q["revision"] > 1 else ""
        items = f" · {q['items']} of {q['total']} {'item' if q['total'] == 1 else 'items'}" if q["items"] else ""
        draft = drafts.get(int(q["email_id"])) if q["email_id"] else None
        if q["channel"] == "portal":
            out.append(_event(q["received_at"], (supplier, False), f"Quote received via portal{revised}{items}"))
        elif q["channel"] == "email" and draft:
            out.append(
                _event(
                    draft["created_at"],
                    (supplier, False),
                    "Quote received by email · read by the system, waiting for the buyer to check",
                )
            )
            out.append(
                _event(
                    draft["decided_at"] or q["received_at"],
                    who.person(draft["decided_by"]),
                    f"Confirmed the quote read from the {supplier} email{revised}",
                )
            )
        else:
            out.append(
                _event(
                    q["received_at"], who.person(q["entered_by"]), f"Entered the quote of {supplier}{revised}{items}"
                )
            )
    unconfirmed = {i for i, d in drafts.items() if d["status"] in ("pending", "needs_person")}
    for email_id in unconfirmed:
        d = drafts[email_id]
        if not any(
            e["what"].startswith("Quote received by email") and e["at"] == d["created_at"].isoformat() for e in out
        ):
            out.append(
                _event(
                    d["created_at"],
                    (AUTOMATED, True),
                    "Read a quote from a supplier email · waiting for the buyer to check",
                )
            )
    return out


def _awards(db: Session, who: _Who, rfq_no: str) -> list[Event]:
    """One line per supplier chosen. A choice that is not the recommended supplier says which was recommended and the
    written reason; it never needs an approval, only the reason."""
    out = []
    for row in _audit(db, "rfq", rfq_no, ("rfq.award",)):
        after = row["after"] or {}
        overridden = {int(n) for n in after.get("overridden") or []}
        by_supplier: dict[str, list[int]] = {}
        for line, picked in (after.get("awards") or {}).items():
            for part in picked:
                by_supplier.setdefault(part["supplier"], []).append(int(line))
        actor = who.actor(row["actor_type"], row["actor_id"])
        for supplier, lines in by_supplier.items():
            name = who.suppliers.get(supplier, supplier)
            what = f"Awarded {_items(db, rfq_no, sorted(lines))} to {name}"
            recommended: set[str] = set()
            for n in lines:
                ranked = (after.get("ranking") or {}).get(str(n), []) if n in overridden else []
                first = next((str(o["supplier"]) for o in ranked if o.get("rank") == 1), None)
                if first and first != supplier:
                    recommended.add(first)
            if recommended:
                what += f" instead of recommended {_names(sorted(who.suppliers.get(c, c) for c in recommended))}"
                if row["reason"]:
                    what += f" · reason: {row['reason']}"
            out.append(_event(row["at"], actor, what))
    return out


def rfq_timeline(db: Session, rfq_no: str) -> list[Event]:
    rfq = db.execute(text("select * from rfq where no = :n"), {"n": rfq_no}).mappings().first()
    if rfq is None:
        return []
    who = _Who(db)
    invited = db.execute(
        text(
            "select supplier_code from rfq_supplier where rfq_no = :n and invited_at is not null order by supplier_code"
        ),
        {"n": rfq_no},
    ).scalars()
    names = sorted(who.suppliers.get(str(c), str(c)) for c in invited)
    events: list[Event] = []
    if rfq["sent_at"]:
        sent_at = made_and_sent(db, "rfq", rfq_no, who).get("sent", {}).get("at") or rfq["sent_at"]
        sender = (
            who.person(rfq["confirmed_by"])
            if rfq["confirmed_by"] and rfq["confirmed_via"] != "autopilot"
            else (AUTOMATED, True)
        )
        due = f" · replies due {_day(rfq['due_date'])}" if rfq["due_date"] else ""
        events.append(
            _event(
                sent_at,
                sender,
                f"Sent to {len(names)} {'supplier' if len(names) == 1 else 'suppliers'}: {_names(names)}{due}",
            )
        )
    for row in _audit(db, "rfq", rfq_no, ("rfq.remind", "rfq.extend")):
        after = row["after"] or {}
        actor = who.actor(row["actor_type"], row["actor_id"])
        if row["action"] == "rfq.remind":
            to = who.suppliers.get(str(after.get("supplier")), "the suppliers who have not replied")
            events.append(_event(row["at"], actor, f"Reminder sent to {to}"))
        else:
            events.append(
                _event(
                    row["at"],
                    actor,
                    f"Extended the closing date{' to ' + _day(after['due_date']) if after.get('due_date') else ''}",
                )
            )
    events += _quotes(db, who, rfq_no) + _awards(db, who, rfq_no)
    orders = db.execute(
        text(
            "select no, supplier_code, created_at from po where rfq_no = :n and status <> 'cancelled' order by created_at, no"
        ),
        {"n": rfq_no},
    ).mappings()
    made: dict[Any, list[str]] = {}
    for o in orders:
        at = made_and_sent(db, "po", o["no"], who).get("made", {}).get("at") or o["created_at"]
        made.setdefault(at, []).append(f"{o['no']} ({who.suppliers.get(o['supplier_code'], o['supplier_code'])})")
    for at, items in made.items():
        events.append(_event(at, (AUTOMATED, True), f"Created {_names(items)}"))
    for r in db.execute(
        text(
            "select l.queued_at, l.supplier_code from award_letter l "
            "where l.kind = 'regret' and l.decision_id in (select id from award_decision where rfq_no = :n) "
            "order by l.queued_at"
        ),
        {"n": rfq_no},
    ).mappings():
        events.append(
            _event(
                r["queued_at"],
                (AUTOMATED, True),
                f"Told {who.suppliers.get(r['supplier_code'], r['supplier_code'])} that the order went to another supplier",
            )
        )
    for row in _audit(db, "rfq", rfq_no, ("rfq.suppliers_told",)):
        told = [who.suppliers.get(code, code) for code in (row["after"] or {}).get("sent", {})]
        if told:
            events.append(
                _event(
                    row["at"],
                    who.actor(row["actor_type"], row["actor_id"]),
                    f"Told {_names(told)} that the order went to another supplier",
                )
            )
    return sorted(events, key=lambda e: e["at"] or "")


# ---- the invoice ---------------------------------------------------------------------------------------------------

INVOICE_ACTIONS = (
    "invoice.enter", "invoice.match", "invoice.duplicate", "invoice.not_duplicate", "invoice.authorise",
    "invoice.approve", "invoice.reject", "invoice.cancel", "invoice.release_block", "invoice.supplier_asked",
    "invoice.query_sent", "invoice.variance_accepted",
)  # fmt: skip
CHANNEL_WORDS = {
    "manual": "entered by hand",
    "upload": "read from an uploaded document",
    "email": "read from an email",
    "portal": "sent through the supplier portal",
}


def _invoice_match_line(who: _Who, row: dict[str, Any]) -> Event:
    after = row["after"] or {}
    reasons = [REASON_WORDS.get(str(code), str(code).replace("_", " ")) for code in after.get("reasons") or []]
    if after.get("result") == "blocked":
        return _event(
            row["at"], who.actor(row["actor_type"], row["actor_id"]), "Held: " + (", ".join(reasons) or "match failed")
        )
    if after.get("status") == "approved":
        return _event(
            row["at"], (AUTOMATED, True), "Matched to the order and receipt; approved for payment by the match rule"
        )
    return _event(row["at"], who.actor(row["actor_type"], row["actor_id"]), "Matched to the order and receipt")


def _invoice_audit_line(who: _Who, row: dict[str, Any]) -> Event | None:
    action, after, reason = row["action"], row["after"] or {}, row["reason"]
    if action == "invoice.match":
        return _invoice_match_line(who, row)
    suffix = f": {reason}" if reason else ""
    what = {
        "invoice.enter": f"Invoice {CHANNEL_WORDS.get(str(after.get('channel')), 'entered')}",
        "invoice.duplicate": f"Possible duplicate of {after.get('duplicate_of')}",
        "invoice.not_duplicate": f"Marked as not a duplicate{suffix}",
        "invoice.authorise": "Authorised",
        "invoice.approve": "Approved for payment",
        "invoice.reject": f"Rejected{suffix}",
        "invoice.cancel": f"Cancelled{suffix}",
        "invoice.release_block": f"Released for payment{suffix}",
        "invoice.supplier_asked": "Asked the supplier for a corrected invoice or a credit note",
        "invoice.query_sent": "Sent a query to the supplier",
        "invoice.variance_accepted": "Price difference accepted",
    }.get(action)
    return _event(row["at"], who.actor(row["actor_type"], row["actor_id"]), what) if what else None


def invoice_timeline(db: Session, invoice_no: str) -> list[Event]:
    """The invoice's timeline: entered, matched or held, release asked and decided, approved, cancelled."""
    who = _Who(db)
    events = [e for row in _audit(db, "invoice", invoice_no, INVOICE_ACTIONS) if (e := _invoice_audit_line(who, row))]
    for p in db.execute(
        text(
            "select created_at, proposed_by_type, proposed_by_id, summary, status, decided_by, decided_at, decision_note "
            "from proposal where action = 'invoice.release_block' and payload->>'invoice' = :n order by id"
        ),
        {"n": invoice_no},
    ).mappings():
        events.append(
            _event(
                p["created_at"], who.actor(p["proposed_by_type"], p["proposed_by_id"]), f"Release asked: {p['summary']}"
            )
        )
        if p["status"] == "rejected":
            note = f": {p['decision_note']}" if p["decision_note"] else ""
            events.append(_event(p["decided_at"], who.person(p["decided_by"]), f"Release declined{note}"))
    for pay in db.execute(
        text(
            "select p.no, a.amount - a.discount as amount, p.recorded_at, p.recorded_by, p.failed_at, p.failed_by "
            "from payment_allocation a join payment p on p.no = a.payment_no where a.invoice_no = :n "
            "and (p.recorded_at is not null or p.failed_at is not null) order by p.created_at, p.no"
        ),
        {"n": invoice_no},
    ).mappings():
        if pay["recorded_at"]:
            what = f"Payment {pay['no']} of {format_inr(pay['amount'])} recorded"
            events.append(_event(pay["recorded_at"], who.person(pay["recorded_by"]), what))
        if pay["failed_at"]:
            events.append(
                _event(pay["failed_at"], who.person(pay["failed_by"]), f"Payment {pay['no']} came back from the bank")
            )
    return sorted(events, key=lambda e: e["at"] or "")
