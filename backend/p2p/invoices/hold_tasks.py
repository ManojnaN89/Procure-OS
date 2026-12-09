"""Each held order invoice goes to the person who can fix it, as a task in their to-do list (one open task per invoice).

* price above the order: the order's buyer
* goods not received and the delivery date has passed: the buyer, to chase the supplier
* the supplier sent a dispatch note but no receipt is recorded: operations, the people who receive goods at the
  delivery place
* service not confirmed: the requester

Goods not received before the delivery date is only waited for: no task. The task closes by itself when the hold clears
or goes to someone else, and a hold looked at again that is still with the same person opens nothing new.
"""

import logging
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import matching as rules
from p2p.formulas.calendar import business_today
from p2p.platform import audit, notifications, permissions, reference, tasks
from p2p.platform.sod import Actor

log = logging.getLogger(__name__)

KIND = "invoice_hold"
ACTOR = Actor("service", "invoice-hold-routing")
# a manual block and a duplicate belong to people, not to a route
HELD = "i.status = 'blocked' and i.type = 'invoice' and i.kind = 'po' and i.payment_block in ('match', 'tax')"


@dataclass(frozen=True)
class Route:
    key: str  # price, chase, receipt or service
    assignee: int
    chain: tuple[int, ...]  # who it goes to when the assignee does not act in time
    title: str
    why: str


def open_reasons(db: Session, no: str) -> list[str]:
    """Every reason the invoice is blocked for now, sorted."""
    return sorted(
        str(r[0])
        for r in db.execute(
            text(
                "select distinct r from match_result m, unnest(coalesce(m.reasons, array[m.reason_codes])) r "
                "where m.invoice_no = :n and m.resolved_at is null and m.result = 'blocked'"
            ),
            {"n": no},
        )
    )


def _case_key(no: str) -> str:
    return f"{KIND}:{no}"


def _order(db: Session, no: str) -> dict[str, Any] | None:
    """The invoice's first order, the earliest delivery date of its lines, and whether more was shipped on any line
    than arrived (everything received, rejected or waiting for inspection included: that is not at the gate)."""
    row = (
        db.execute(
            text(
                "select p.no as po_no, p.buyer, p.ship_to_location, "
                "min(coalesce(pl.promised_date, pl.need_by)) as due, "
                "bool_or(coalesce((select sum(d.qty) from dispatch_note n join dispatch_note_line d on d.note_id = n.id "
                "where n.po_no = l.po_no and d.po_line_no = l.po_line_no and n.shipped_on <= :today), 0) "
                "> (select coalesce(sum(g.qty_received), 0) from gr_line g join goods_receipt h on h.no = g.gr_no "
                "where g.po_no = l.po_no and g.po_line_no = l.po_line_no and h.status = 'posted')) as shipped "
                "from invoice_line l join po_line pl on pl.po_no = l.po_no and pl.line_no = l.po_line_no "
                "join po p on p.no = l.po_no where l.invoice_no = :n "
                "group by p.no, p.buyer, p.ship_to_location order by p.no limit 1"
            ),
            {"n": no, "today": business_today()},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def _requester(db: Session, tenant: str, no: str) -> int | None:
    codes = db.execute(
        text(
            "select coalesce(q.requester, q.on_behalf_of) from invoice_line il "
            "join po_line_source s on s.po_no = il.po_no and s.po_line_no = il.po_line_no and s.status <> 'cancelled' "
            "join request q on q.no = s.request_no where il.invoice_no = :n order by il.line_no, s.request_no"
        ),
        {"n": no},
    ).scalars()
    return next((login for c in codes if c and (login := notifications.login_of(db, tenant, str(c)))), None)


def _receivers(db: Session, location: str) -> list[int]:
    """The logins that may record a receipt at the delivery place."""
    users = sorted(int(u) for u in db.execute(text("select distinct user_id from user_role")).scalars())
    return [u for u in users if permissions.can(db, u, "grn.create", location=location)]


def route_of(db: Session, tenant: str, no: str, today: date | None = None) -> Route | None:
    """Who the held invoice belongs to now, or None when nobody has to act (waiting for the goods, or another hold)."""
    from p2p.agents import invoice_exceptions  # noqa: PLC0415 - the agents build on the invoices
    from p2p.orders import confirmation  # noqa: PLC0415 - the order's buyer login is found there

    today = today or business_today()
    order = _order(db, no)
    reasons = set(open_reasons(db, no))
    buyer = confirmation._buyer_login(db, tenant, order) if order else 0
    if order is None or not reasons or not buyer:
        return None
    number = db.execute(text("select supplier_invoice_no from invoice where no = :n"), {"n": no}).scalar_one()
    name = f"{number} ({no})"
    if rules.PRICE in reasons:
        return Route("price", buyer, (), f"Invoice {name}: price above the order", "Price above the order")
    if rules.SERVICE in reasons:
        requester = _requester(db, tenant, no)
        if requester is None:
            return None
        return Route("service", requester, (), f"Invoice {name}: confirm the service", "Service not confirmed")
    found = invoice_exceptions.diagnose(db, no) if reasons == {rules.QTY} else None
    if found is None or not found.waiting:
        return None
    if order["shipped"]:
        receivers = _receivers(db, str(order["ship_to_location"]))
        first, rest = (receivers[0], tuple(receivers[1:])) if receivers else (buyer, ())
        return Route(
            "receipt", first, rest, f"Invoice {name}: record the receipt", "Sent by the supplier, not received"
        )
    if order["due"] is not None and order["due"] < today:
        return Route("chase", buyer, (), f"Invoice {name}: goods late, chase the supplier", "Delivery date passed")
    return None


def _open_task(db: Session, no: str) -> dict[str, Any] | None:
    row = (
        db.execute(
            text(
                "select id, assignee, payload->>'route' as route from task where case_key = :k "
                "and status in ('open', 'overdue') for update"
            ),
            {"k": _case_key(no)},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def sync(db: Session, tenant: str, no: str, *, now: datetime | None = None) -> int | None:
    """Make the invoice's task what its hold says: open one for its route, leave one that is still right, close one
    that is not (the hold cleared, or it belongs to someone else now). Returns the open task, if any. Commits."""
    inv = db.execute(
        text(f"select 1 from invoice i where i.no = :n and {HELD}"),  # noqa: S608 - fixed text
        {"n": no},
    ).first()
    route = route_of(db, tenant, no) if inv else None
    task = _open_task(db, no)
    if task and route and task["route"] == route.key and int(task["assignee"]) == route.assignee:
        db.rollback()  # nothing to change: release the row lock
        return int(task["id"])
    if task:
        why = "The hold no longer applies." if route is None else "The hold now belongs to someone else."
        tasks.complete_task(db, int(task["id"]), None, actor=ACTOR, reason=why, now=now, commit=False)
    if route is None:
        db.commit()
        return None
    order = _order(db, no) or {}
    calendar = reference.calendar_for_location(db, order.get("ship_to_location"))
    made = tasks.create_task(
        db, tenant, kind=KIND, title=route.title, assignee=route.assignee, sla_hours=calendar.hours_per_day,
        escalation_chain=list(route.chain) or None, case_key=_case_key(no), now=now, email=False, actor=ACTOR,
        calendar=calendar, payload={"invoice_no": no, "route": route.key, "po_no": order.get("po_no")},
    )  # fmt: skip
    audit.record(
        db, ACTOR, "invoice.hold_routed", "invoice", no,
        after={"route": route.key, "assignee": route.assignee, "task": made}, reason=route.why,
    )  # fmt: skip
    db.commit()
    return made


def after_match(db: Session, tenant: str, no: str) -> None:
    """Called after a match is committed: keep the invoice's task right. It never stops the match's own caller."""
    try:
        sync(db, tenant, no)
    except Exception:  # noqa: BLE001 - a task that cannot be opened must not undo or hide the match
        db.rollback()
        log.warning("the task for invoice %s could not be kept right", no, exc_info=True)


def sync_all(db: Session, tenant: str) -> None:
    """Every held invoice, and every invoice with an open task whose hold may be gone, kept right (the nightly check:
    a delivery date passes and a dispatch note arrives without any event on the invoice)."""
    numbers = {
        str(r[0]) for r in db.execute(text(f"select i.no from invoice i where {HELD}"))  # noqa: S608 - fixed text
    } | {str(r[0]) for r in db.execute(text("select payload->>'invoice_no' from task where kind = :k and status in ('open', 'overdue')"), {"k": KIND})}  # fmt: skip
    for no in sorted(numbers):
        after_match(db, tenant, no)
