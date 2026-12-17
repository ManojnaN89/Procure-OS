"""Read-only dashboard and work lists for the authenticated supplier."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text

from p2p.formulas.calendar import IST
from p2p.formulas.money import round_money
from p2p.orders import dispatch
from p2p.platform.supplier_portal_auth import PortalContext
from p2p.sourcing import documents
from p2p.suppliers import portal, portal_details

SECTIONS = ("quotes", "confirmations", "changes", "deliveries", "due", "paid", "documents", "bank")


def _order_lists(ctx: PortalContext, today: date) -> dict[str, list[dict[str, Any]]]:
    orders = portal.open_issued_orders(ctx)
    lists: dict[str, list[dict[str, Any]]] = {name: [] for name in ("confirmations", "changes", "deliveries")}
    if not orders:
        return lists
    progress = {
        (no, line): received + short
        for no, line, received, short in ctx.db.execute(
            text("""
                select l.po_no, l.line_no, l.received_qty, l.short_closed_qty
                from po_line l join po p on p.no = l.po_no
                where p.supplier_code = :s and p.no = any(:orders)
            """),
            {"s": ctx.supplier, "orders": [order["no"] for order in orders]},
        )
    }
    promises = {
        (version, line): on
        for version, line, on in ctx.db.execute(
            text("""
                select distinct on (v.id, c.po_line_no) v.id, c.po_line_no, c.promised_date
                from po_commitment c join po_version v on v.id = c.acknowledgement_id
                join po p on p.no = v.po_no and p.no = c.po_no
                where p.supplier_code = :s and v.id = any(:versions) and c.promised_date is not null
                order by v.id, c.po_line_no, c.id desc
            """),
            {"s": ctx.supplier, "versions": [order["issued_id"] for order in orders]},
        )
    }
    monday = today - timedelta(days=today.weekday())
    sunday = monday + timedelta(days=6)
    for order in orders:
        core = {field: order[field] for field in ("id", "no", "version")}
        status = portal.order_answer_status(order)
        if status == "unanswered" and order["current_version"] == order["version"]:
            place = order["snapshot"].get("ship_to_location") or order["ship_to_location"]
            due = dispatch.ack_due_on(ctx.db, {**core, "ship_to_location": place})
            row = {**core, "due_at": due, "status": status}
            lists["changes" if order["revised"] else "confirmations"].append(row)
        lines = []
        for line in order["snapshot"].get("lines", []):
            if line.get("status") in ("cancelled", "closed", "short_closed"):
                continue
            number = line["line_no"]
            remaining = Decimal(line["qty"]) - progress.get((order["no"], number), Decimal(0))
            due = promises.get((order["issued_id"], number))
            if due is None and (day := line.get("promised_date") or line.get("need_by")):
                due = date.fromisoformat(day)
            if remaining > 0 and due and monday <= due <= sunday:
                lines.append(
                    {
                        "line_no": number,
                        "item": line.get("description") or line.get("item_code"),
                        "qty": format(remaining, "f"),
                        "uom": line.get("uom"),
                        "due_at": due,
                    }
                )
        if lines:
            lists["deliveries"].append({**core, "due_at": min(line["due_at"] for line in lines), "lines": lines})
    return lists


def _invoice_lists(ctx: PortalContext) -> dict[str, list[dict[str, Any]]]:
    lists: dict[str, list[dict[str, Any]]] = {"due": [], "paid": []}
    for invoice in portal.payment_items(ctx):
        paid = invoice["status"] == "paid"
        lists["paid" if paid else "due"].append(
            {
                "id": invoice["id"],
                "no": invoice["invoice_no"],
                "status": invoice["status"],
                "amount": invoice["net_paid"] if paid else invoice["gross_amount"],
                "paid_amount": invoice["net_paid"],
                "due_at": invoice["paid_date"] if paid else invoice["due_date"],
            }
        )
    return lists


def _expiring(ctx: PortalContext, today: date) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in ctx.db.execute(
            text("""
                select id, doc_type as document_type, expires_on as due_at,
                       case when verified then 'verified' else 'unverified' end as status
                from supplier_document where supplier_code = :s and expires_on between :today and :until
                order by id
            """),
            {"s": ctx.supplier, "today": today, "until": today + timedelta(days=documents.warn_days(ctx.db))},
        ).mappings()
    ]


def _bank(ctx: PortalContext) -> list[dict[str, Any]]:
    latest = portal_details.latest_bank_change(ctx)
    return [latest] if latest else []


def _tasks(lists: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    for section in ("quotes", "confirmations", "changes", "deliveries", "documents"):
        actions.extend({**row, "section": section} for row in lists[section])
    if lists["bank"] and lists["bank"][0]["status"] == "rejected":
        actions.append({**lists["bank"][0], "section": "bank"})
    return sorted(actions, key=lambda row: (str(row.get("due_at") or "9999"), row["section"], row["id"]))[:7]


def _total(rows: list[dict[str, Any]]) -> str | None:
    amounts = [row["amount"] for row in rows]
    if any(amount is None for amount in amounts):
        return None
    return format(round_money(sum((Decimal(amount) for amount in amounts), Decimal(0))), ".2f")


def summary(ctx: PortalContext, now: datetime) -> dict[str, Any]:
    today = now.astimezone(IST).date()
    name = ctx.db.execute(
        text("select coalesce(trade_name, legal_name) from supplier where code = :s"), {"s": ctx.supplier}
    ).scalar_one()
    lists = {
        "quotes": portal.rfqs_to_quote(ctx, now),
        **_order_lists(ctx, today),
        **_invoice_lists(ctx),
        "documents": _expiring(ctx, today),
        "bank": _bank(ctx),
    }
    return {
        "supplier_name": name,
        "as_of": today,
        "counts": {section: len(lists[section]) for section in SECTIONS},
        "amounts": {section: _total(lists[section]) for section in ("due", "paid")},
        "bank_status": lists["bank"][0]["status"] if lists["bank"] else None,
        "needs": _tasks(lists),
    }


def work_list(ctx: PortalContext, section: str, after: int, limit: int | None, now: datetime) -> dict[str, Any]:
    size = portal.page_limit(ctx, limit)
    today = now.astimezone(IST).date()
    if section == "quotes":
        items = portal.rfqs_to_quote(ctx, now)
    elif section in ("confirmations", "changes", "deliveries"):
        items = _order_lists(ctx, today)[section]
    elif section in ("due", "paid"):
        items = _invoice_lists(ctx)[section]
    elif section == "documents":
        items = _expiring(ctx, today)
    elif section == "bank":
        items = _bank(ctx)
    else:
        raise portal.missing()
    return portal.page([item for item in items if item["id"] > after], size)
