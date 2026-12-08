"""What waits for the signed-in supplier, from its own records only.

The lists of the portal (quotation requests, orders, invoices) are given a state, and the work list, the menu badges,
the dashboard tiles and the bell are all counted from those same states, so they agree. Every query is scoped to the
supplier of the session. Nothing here shows another supplier's quote, price or result, nor an internal note.
"""

from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text

from p2p.formulas import payment as pay_rules
from p2p.formulas import portal_work as states
from p2p.formulas.calendar import IST, BusinessCalendar
from p2p.formulas.words import working_days_words
from p2p.invoices import payment
from p2p.orders import dispatch_notes
from p2p.platform import doc_messages, reference
from p2p.platform.supplier_portal_auth import PortalContext


def every_page(ctx: PortalContext, read: Callable[[int, int], dict[str, Any]]) -> list[dict[str, Any]]:
    """All of a list: page after page until the last. The size is the company's portal maximum."""
    items: list[dict[str, Any]] = []
    after = 0
    while True:
        page = read(after, ctx.policy.page_max)
        items.extend(page["items"])
        if page["next_after_id"] is None:
            return items
        after = page["next_after_id"]


def quote_by(record: dict[str, Any]) -> date:
    """The last day quotes are taken: the cut-off is an instant, and one at midnight belongs to the day before."""
    return (datetime.fromisoformat(record["quote_cutoff_at"]).astimezone(IST) - timedelta(minutes=1)).date()


def enrich_rfqs(ctx: PortalContext, records: list[dict[str, Any]], today: date) -> None:
    """The state of each request for this supplier, its buyer's name and phone, when it quoted and its order."""
    if not records:
        return
    rows = ctx.db.execute(
        text("""
            select r.no, r.status as raw, i.declined, i.invited_at, u.name as buyer_name, u.phone as buyer_phone,
                   (select max(q.received_at) from quote q
                    where q.rfq_no = r.no and q.supplier_code = i.supplier_code) as quoted_at,
                   exists (select 1 from award a where a.rfq_no = r.no and a.supplier_code = i.supplier_code
                           and a.status in ('final', 'approved') and a.lapsed_at is null) as awarded,
                   (select p.no from po p where p.rfq_no = r.no and p.supplier_code = i.supplier_code
                    and p.sent_at is not null order by p.no limit 1) as po_no
            from rfq r join rfq_supplier i on i.rfq_no = r.no and i.supplier_code = :s
            left join org_user u on u.code = r.buyer
            where r.no = any(:nos)
        """),
        {"s": ctx.supplier, "nos": [record["no"] for record in records]},
    ).mappings()
    meta = {row["no"]: row for row in rows}
    calendar = reference.company_calendar(ctx.db)
    for record in records:
        row = meta[record["no"]]
        state = states.rfq_state(
            is_open=record["status"] == "open",
            declined=bool(row["declined"]),
            quoted=row["quoted_at"] is not None,
            awarded=bool(row["awarded"]),
            decided=row["raw"] == "awarded",
        )
        record.update(
            state=state,
            tab=states.rfq_tab(state),
            quote_by=quote_by(record),
            days_left=states.working_days_left(quote_by(record), today, calendar) if state == states.TO_QUOTE else None,
            declined=bool(row["declined"]),
            received_at=row["invited_at"],
            quoted_at=row["quoted_at"],
            po_no=row["po_no"] if state == states.AWARDED else None,
            buyer={"name": row["buyer_name"], "phone": row["buyer_phone"]} if row["buyer_name"] else None,
        )


def own_quote(ctx: PortalContext, rfq_no: str) -> dict[str, Any] | None:
    """This supplier's quote on a request as it stands (also one a buyer entered from the supplier's email), shaped like a
    sent portal quote. Only this supplier's own quote is read."""
    head = (
        ctx.db.execute(
            text("""
                select q.no, q.received_at, q.valid_until, q.freight, q.freight_included, q.warranty_months, t.days
                from quote q left join payment_terms t on t.code = q.payment_terms_code
                where q.rfq_no = :r and q.supplier_code = :s order by q.revision desc, q.received_at desc limit 1
            """),
            {"r": rfq_no, "s": ctx.supplier},
        )
        .mappings()
        .first()
    )
    if head is None:
        return None
    rows = ctx.db.execute(
        text("""
            select l.rfq_line_no, coalesce(l.qty, r.qty) as qty, l.unit_price, l.gst_rate, l.delivery_days, l.discount_pct
            from quote_line l join rfq_line r on r.rfq_no = :r and r.line_no = l.rfq_line_no
            where l.quote_no = :n order by l.rfq_line_no
        """),
        {"r": rfq_no, "n": head["no"]},
    ).mappings()
    return {
        "id": None,
        "status": "submitted",
        "quote_id": head["no"],
        "submitted_at": head["received_at"],
        "payment_days": head["days"],
        "freight_included": head["freight_included"],
        "freight": format(head["freight"], "f") if head["freight"] is not None else None,
        "warranty_months": head["warranty_months"],
        "valid_until": head["valid_until"],
        "has_attachment": False,
        "issues": [],
        "evidence": [],
        "lines": [
            {
                "line_no": row["rfq_line_no"],
                "qty": format(row["qty"], "f"),
                "unit_price": format(row["unit_price"], "f"),
                "currency": "INR",
                "gst_rate": format(row["gst_rate"], "f"),
                "price_includes_gst": False,
                "delivery_on": None,
                "discount_pct": format(row["discount_pct"], "f"),
            }
            for row in rows
        ],
    }


def enrich_orders(ctx: PortalContext, records: list[dict[str, Any]], today: date) -> None:
    """The state of each order, what is left to ship on each line, the day it is due and how late it is."""
    calendar = reference.company_calendar(ctx.db) if records else BusinessCalendar()
    for record in records:
        shipping = record["answer_status"] == "accepted" and record["status"] in ("sent", "part_received")
        left = dispatch_notes.to_ship(ctx.db, record["no"]) if shipping else {}
        for line in record["lines"]:
            amount = left[line["line_no"]]["left"] if line["line_no"] in left else Decimal(0)
            line["left"] = format(amount, "f")
        total = sum((entry["left"] for entry in left.values()), Decimal(0))
        state = states.order_state(record["status"], record["answer_status"], total)
        pending = [line["delivery_on"] for line in record["lines"] if line["delivery_on"] and Decimal(line["left"]) > 0]
        any_date = [line["delivery_on"] for line in record["lines"] if line["delivery_on"]]
        due = min(pending or any_date, default=None)
        ack = record.get("ack_due_on")
        ack = date.fromisoformat(ack) if isinstance(ack, str) else ack
        record.update(
            state=state,
            confirm_late_days=states.late_working_days(ack, today, calendar) if state == states.TO_CONFIRM else 0,
            due_on=due,
            late_days=states.late_working_days(date.fromisoformat(due), today, calendar)
            if due and state == states.TO_SHIP
            else 0,
        )


def enrich_payments(ctx: PortalContext, items: list[dict[str, Any]], today: date) -> None:
    """Per invoice: its items (what it billed against what the store received), its tab, and the legal payment deadline
    when the supplier is a micro or small enterprise (the same rule the company's reconciliation uses)."""
    if not items:
        return
    ids = [item["id"] for item in items]
    lines: dict[int, list[dict[str, Any]]] = {}
    for row in ctx.db.execute(
        text("""
            select i.portal_id, l.line_no, l.description as item, l.qty as invoiced, l.uom,
                   pl.received_qty as received, l.taxable as amount
            from invoice i join invoice_line l on l.invoice_no = i.no
            left join po_line pl on pl.po_no = l.po_no and pl.line_no = l.po_line_no
            where i.supplier_code = :s and i.portal_id = any(:ids) order by i.portal_id, l.line_no
        """),
        {"s": ctx.supplier, "ids": ids},
    ).mappings():
        lines.setdefault(row["portal_id"], []).append(
            {
                "line_no": row["line_no"],
                "item": row["item"],
                "invoiced": format(row["invoiced"], "f"),
                "uom": row["uom"],
                "received": format(row["received"], "f") if row["received"] is not None else None,
                "difference": format(row["invoiced"] - row["received"], "f") if row["received"] is not None else None,
                "amount": format(row["amount"], "f"),
            }
        )
    supplier = ctx.db.execute(
        text(
            "select msme_category, coalesce(msme_agreement, false), agreed_payment_days from supplier where code = :s"
        ),
        {"s": ctx.supplier},
    ).one()
    small = supplier[0] in pay_rules.MSME_CATEGORIES
    limits = payment.msme_limits(ctx.db) if small else None
    facts = {
        row["portal_id"]: dict(row)
        for row in ctx.db.execute(
            text(
                "select portal_id, no, kind, authorised_on, received_on from invoice "
                "where supplier_code = :s and portal_id = any(:ids)"
            ),
            {"s": ctx.supplier, "ids": ids},
        ).mappings()
        if small
    }
    for item in items:
        deadline = None
        if small and item["status"] != "paid" and limits is not None:
            accepted = payment.accepted_on(ctx.db, facts[item["id"]])
            deadline = pay_rules.msme_deadline(accepted, bool(supplier[1]), supplier[2], limits)
        short = next(
            (
                line
                for line in lines.get(item["id"], [])
                if line["difference"] is not None and Decimal(line["difference"]) > 0
            ),
            None,
        )
        item.update(
            tab=states.invoice_tab(item["status"]),
            lines=lines.get(item["id"], []),
            msme_deadline=deadline,
            short={"qty": short["difference"], "uom": short["uom"]} if short and item["status"] == "on_hold" else None,
        )


def payment_figures(items: list[dict[str, Any]], today: date, run_date: date | None) -> dict[str, Any]:
    """The three figures at the top of Payments: what is on hold, what is due (and the day it is expected), and what was
    paid in the last 90 days. All at invoice value, in Decimal."""

    def total(rows: list[dict[str, Any]]) -> dict[str, Any]:
        amount = sum((Decimal(row["gross_amount"]) for row in rows if row["gross_amount"] is not None), Decimal(0))
        return {"amount": format(amount, ".2f"), "count": len(rows)}

    due = [row for row in items if row["tab"] == "due"]
    recent = today - timedelta(days=90)
    paid = [
        row
        for row in items
        if row["tab"] == "paid" and row["paid_date"] and date.fromisoformat(str(row["paid_date"])) > recent
    ]
    due_days = sorted(row["due_date"] for row in due if row["due_date"])
    return {
        "held": total([row for row in items if row["tab"] == "on_hold"]),
        "due": {**total(due), "expected": run_date or (due_days[0] if due_days else None)},
        "paid_90": total(paid),
    }


def buyers(rfqs: list[dict[str, Any]], orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The people at the buyer this supplier deals with, so there is always someone to call."""
    found: dict[str, dict[str, Any]] = {}
    for rfq in rfqs:
        if rfq.get("buyer"):
            found.setdefault(
                rfq["buyer"]["name"], {"name": rfq["buyer"]["name"], "phone": rfq["buyer"]["phone"], "place": None}
            )
    for order in orders:
        if order.get("buyer"):
            entry = found.setdefault(
                order["buyer"], {"name": order["buyer"], "phone": order.get("buyer_phone"), "place": None}
            )
            entry["place"] = entry["place"] or order.get("deliver_to")
            entry["phone"] = entry["phone"] or order.get("buyer_phone")
    return sorted(found.values(), key=lambda row: row["name"])


def _item_name(record: dict[str, Any]) -> str | None:
    line = (record.get("lines") or [None])[0]
    return (line or {}).get("item_name") or (line or {}).get("description") or (line or {}).get("item") or None


def _quantity(record: dict[str, Any]) -> tuple[str | None, str | None]:
    line = (record.get("lines") or [None])[0]
    return ((line or {}).get("qty"), (line or {}).get("uom"))


def build(
    *,
    rfqs: list[dict[str, Any]],
    orders: list[dict[str, Any]],
    invoices: list[dict[str, Any]],
    unread: list[dict[str, Any]],
) -> dict[str, Any]:
    """The to-do list (soonest first) and the counts the menu, tiles and bell show: all counted before any display limit."""
    todo: list[dict[str, Any]] = []
    for rfq in (r for r in rfqs if r["state"] == states.TO_QUOTE):
        qty, uom = _quantity(rfq)
        todo.append(_row("quote", rfq["no"], _item_name(rfq), qty, uom, None, rfq["quote_by"], None, rfq["no"]))
        todo[-1]["days_left"] = rfq["days_left"]
    for order in orders:
        if not states.order_needs_supplier(order["state"]):
            continue
        qty, uom = _quantity(order)
        kind = "confirm" if order["state"] == states.TO_CONFIRM else "ship"
        todo.append(
            _row(
                kind,
                order["no"],
                _item_name(order),
                qty,
                uom,
                order.get("total"),
                order["due_on"],
                order["late_days"],
                order["no"],
            )
        )
    for invoice in (i for i in invoices if i["tab"] == "on_hold"):
        todo.append(
            _row(
                "resolve",
                invoice["invoice_no"],
                None,
                None,
                None,
                invoice["gross_amount"],
                invoice["due_date"],
                None,
                str(invoice["id"]),
            )
        )
    for message in unread:
        row = _row(
            "message", message["linked_id"] or "", message["subject"], None, None, None, None, None, str(message["id"])
        )
        row.update(from_name=message["from_name"], sort=str(message["sent_at"])[:10])
        todo.append(row)
    todo.sort(key=lambda row: (row["sort"] or "9999", row["doc"]))
    counts = {
        "rfqs": sum(row["type"] == "quote" for row in todo),
        "orders": sum(row["type"] in ("confirm", "ship") for row in todo),
        "payments": sum(row["type"] == "resolve" for row in todo),
        "messages": len(unread),
    }
    counts["total"] = sum(counts.values())
    return {"counts": counts, "items": todo}


def _row(
    kind: str,
    doc: str,
    item: str | None,
    qty: str | None,
    uom: str | None,
    value: str | None,
    due: Any,
    late: int | None,
    ref: str,
) -> dict[str, Any]:
    day = due.isoformat() if hasattr(due, "isoformat") else due
    return {
        "type": kind,
        "doc": doc,
        "ref": ref,
        "item": item,
        "qty": qty,
        "uom": uom,
        "value": value,
        "due": day,
        "late_days": late or 0,
        "late_words": working_days_words(late) if late else None,
        "sort": str(day) if day else None,
    }


PERSON_MESSAGE = """
    e.direction = 'out' and e.status = 'sent' and e.inbox_body is not null
    and exists (select 1 from audit_event a where a.after ->> 'message' = e.message_id
                and a.action in ('po.message_sent', 'rfq.message_sent'))
"""


def unread_messages(ctx: PortalContext) -> list[dict[str, Any]]:
    """Every message from a person at the buyer that this contact has not opened."""
    found: list[dict[str, Any]] = []
    before = None
    while True:
        page = messages(ctx, before, ctx.policy.page_max)
        found.extend(item for item in page["items"] if item["unread"])
        before = page["next_before_id"]
        if before is None:
            return found


def messages(ctx: PortalContext, before: int | None, limit: int, query: str = "") -> dict[str, Any]:
    """The messages people at the buyer wrote to this supplier (not the order, quotation or sign-in emails), newest
    first, with who wrote each. Opening one uses the portal's message route."""
    rows = (
        ctx.db.execute(
            text(f"""
                select e.id, e.message_id, e.subject, e.sent_at, e.linked_type, e.linked_id, e.job_kind, e.po_version,
                       seen.read_at is null as unread, jsonb_array_length(e.attachment_ids) as attachment_count
                from email_message e
                left join email_inbox_read seen on seen.email_id = e.id
                    and seen.principal_kind = 'supplier' and seen.principal_id = :principal
                where {PERSON_MESSAGE}
                  and exists (select 1 from email_inbox_recipient r where r.email_id = e.id and r.supplier_code = :s
                              and not e.inbox_is_code)
                  and (:q = '' or strpos(lower(concat_ws(' ', e.subject, e.linked_id, e.body_text)), lower(:q)) > 0)
                  and (cast(:before as integer) is null
                       or (e.sent_at, e.id) < (select x.sent_at, x.id from email_message x where x.id = :before))
                order by e.sent_at desc, e.id desc limit :limit
            """),  # noqa: S608 - fixed predicates
            {"principal": ctx.user_id, "s": ctx.supplier, "before": before, "limit": limit + 1, "q": query.strip()},
        )
        .mappings()
        .all()
    )
    names = doc_messages.people_names(ctx.db)
    items = []
    for row in rows[:limit]:
        sender, _ = doc_messages._sender_of_out(ctx.db, row, names)
        items.append(
            {
                "id": row["id"],
                "subject": row["subject"],
                "sent_at": row["sent_at"],
                "linked_type": row["linked_type"],
                "linked_id": row["linked_id"],
                "attachment_count": row["attachment_count"],
                "unread": row["unread"],
                "from_name": sender,
            }
        )
    return {"items": items, "next_before_id": rows[limit - 1]["id"] if len(rows) > limit else None}


def sender_name(ctx: PortalContext, email_id: int) -> str | None:
    """The person at the buyer who wrote a message, or nothing when the system sent it."""
    row = (
        ctx.db.execute(
            text(
                "select message_id, linked_id, linked_type, job_kind, po_version from email_message "
                "where id = :id and direction = 'out'"
            ),
            {"id": email_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    name, automated = doc_messages._sender_of_out(ctx.db, row, doc_messages.people_names(ctx.db))
    return None if automated else name
