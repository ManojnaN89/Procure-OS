"""Service entry: the person who asked for a service confirms that it was done, fully or in part.

The confirmation is the service's receipt (a service entry sheet, numbered SRN-<location>-<FY>-<seq>). It is made by
quantity, by a percentage of the ordered quantity, or by amount for a lump-sum line, in the app or from an emailed link
(receiving/service_links.py). What is confirmed counts as received on the order line, so the supplier's invoice is matched
against the order and the confirmation (a two-way match: there is no goods receipt). More than the order plus the
company's over-delivery tolerance (`receipt_over_pct`) is refused, as for goods.

Confirming is the requester's own duty, so the requester may do it; the buyer and the order's approvers may not, and the
person who confirmed may not later release the invoice's block (invoices/service.py).
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.workflow import name_of, org_code_of
from p2p.formulas import quantities as input_rules
from p2p.formulas import receiving as rules
from p2p.platform import audit, input_policy, numbering
from p2p.platform.sod import Actor, user
from p2p.receiving import goods
from p2p.receiving.kinds import IS_SERVICE, SERVICE_JOINS, service_lines

REMATCH = Actor("service", "service_entry")


class ServiceEntryError(Exception):
    pass


class ServiceQuantityError(ServiceEntryError):
    status = 422


@dataclass
class Confirmation:
    po_no: str
    po_line_no: int
    basis: str  # qty, pct or amount
    value: Decimal
    period_from: date | None = None
    period_to: date | None = None
    remarks: str | None = None


@dataclass
class Confirmed:
    no: str
    po_no: str
    po_line_no: int
    qty: Decimal
    amount: Decimal
    po_status: str
    rematched: list[str] = field(default_factory=list)  # blocked invoices matched again after the confirmation


_LINE = """
    select l.*, r.requester, r.on_behalf_of, coalesce(i.category_code, nullif(rl.category_code, '')) as category_code,
           i.base_uom, i.attributes
    from po_line l left join request r on r.no = l.request_no
    left join request_line rl on rl.request_no = l.request_no and rl.line_no = l.request_line_no
    left join item i on i.code = l.item_code
    where l.po_no = :p and l.line_no = :l
"""


def asked_by(line: dict[str, Any]) -> set[str]:
    """Who may confirm the line: the person who asked for it, and the person it was asked for."""
    return {str(c) for c in (line["requester"], line["on_behalf_of"]) if c}


def confirm(db: Session, c: Confirmation, user_id: int, *, as_of: date, via: str = "app") -> Confirmed:
    """Record that the service on an order line was done (fully or in part) and count it as received."""
    found = db.execute(text("select * from po where no = :n for update"), {"n": c.po_no}).mappings().first()
    if found is None:
        raise ServiceEntryError(f"{c.po_no} does not exist")
    po = dict(found)
    if po["status"] not in goods.RECEIVABLE:
        raise ServiceEntryError(f"{c.po_no} is {po['status']}: a service is confirmed on an order that was sent")
    row = db.execute(text(_LINE + " for update of l"), {"p": c.po_no, "l": c.po_line_no}).mappings().first()
    if row is None or row["status"] not in ("open", "part_received"):
        raise ServiceEntryError(f"line {c.po_line_no} is not open on {c.po_no}")
    line = dict(row)
    if c.po_line_no not in service_lines(db, c.po_no):
        raise ServiceEntryError(f"line {c.po_line_no} ({line['description']}) is goods: the store receives it")
    me = org_code_of(db, user_id)
    if me is None or me not in asked_by(line):
        who = " or ".join(name_of(db, x) for x in sorted(asked_by(line))) or "nobody (the line has no requester)"
        raise ServiceEntryError(f"only the person who asked for the service confirms it: {who}")
    conflict = goods.conflict_of(db, po, user_id, requester_may=True)
    if conflict:
        raise ServiceEntryError(
            f"segregation of duties: {conflict.replace('receive the goods', 'confirm the service')}"
        )
    if c.period_from and c.period_to and c.period_to < c.period_from:
        raise ServiceEntryError("the period ends before it starts")
    if c.period_to and c.period_to > as_of:
        raise ServiceEntryError(f"the period ends on {c.period_to:%d %b %Y}, after today: confirm it once it is done")
    if c.period_from or c.period_to:
        start, end = c.period_from or c.period_to, c.period_to or c.period_from
        earlier = db.execute(
            text(
                "select no, period_from, period_to from service_entry where po_no = :p and po_line_no = :l "
                "and status <> 'reversed' and coalesce(period_from, period_to) is not null "
                "and coalesce(period_from, period_to) <= :e and coalesce(period_to, period_from) >= :s "
                "order by no limit 1"
            ),
            {"p": c.po_no, "l": c.po_line_no, "s": start, "e": end},
        ).first()
        if earlier is not None:
            raise ServiceEntryError(
                f"{earlier[0]} already confirms {earlier[1] or earlier[2]:%d %b %Y} to {earlier[2] or earlier[1]:%d %b %Y} "
                "on this line: a period is confirmed once"
            )
    ordered, price = Decimal(line["qty"]), Decimal(line["unit_price"])
    room = rules.room_left(ordered, Decimal(line["received_qty"]), goods.over_pct(db, line["category_code"], as_of))
    try:
        input_rules.number(c.value, "Amount completed")
        done = rules.confirm_service(c.basis, c.value, ordered, price, room)
        policy = input_policy.load(db)
        unit = line["uom"]
        policy.quantity(
            done.qty, unit, "Quantity confirmed", attributes=line["attributes"] if unit == line["base_uom"] else None
        )
    except ValueError as exc:
        raise ServiceQuantityError(f"Line {c.po_line_no} ({line['description']}). {exc}") from None

    no = numbering.next_number(db, "service_receipt", as_of, location_code=po["ship_to_location"])
    db.execute(
        text(
            "insert into service_entry (no, po_no, po_line_no, period_from, period_to, basis, value, qty_accepted, "
            "amount_accepted, accepted_by, accepted_on, via, remarks, posted_by) values "
            "(:no, :p, :l, :f, :t, :b, :v, :q, :a, :by, :on, :via, :rem, :u)"
        ),
        {
            "no": no, "p": c.po_no, "l": c.po_line_no, "f": c.period_from, "t": c.period_to, "b": c.basis,
            "v": c.value, "q": done.qty, "a": done.amount, "by": me, "on": as_of, "via": via,
            "rem": (c.remarks or "").strip() or None, "u": str(user_id),
        },
    )  # fmt: skip
    goods.count_accepted(db, no, po, line, done.qty, as_of)
    status = goods.refresh_order(db, c.po_no)
    audit.record(
        db,
        user(user_id),
        "service.confirm",
        "service_entry",
        no,
        after={
            "po": c.po_no, "line": c.po_line_no, "basis": c.basis, "value": str(c.value), "qty": str(done.qty),
            "amount": str(done.amount), "via": via, "po_status": status,
        },
    )  # fmt: skip
    db.commit()
    from p2p.invoices import rematch  # noqa: PLC0415 - invoices builds on receiving

    rematched = rematch.after_accepted(db, c.po_no, [c.po_line_no], REMATCH, grn=no)
    return Confirmed(no, c.po_no, c.po_line_no, done.qty, done.amount, status, rematched)


_OPEN = f"""
    select l.po_no, l.line_no, l.description, l.item_code, l.qty, l.uom, l.unit_price, l.received_qty, l.need_by,
           p.status as po_status, p.ship_to_location, coalesce(s.trade_name, s.legal_name) as supplier,
           r.requester, r.on_behalf_of, i.base_uom, i.attributes
    from po_line l join po p on p.no = l.po_no join supplier s on s.code = p.supplier_code
    {SERVICE_JOINS}
    left join request r on r.no = l.request_no
    where p.status = any(:st) and l.status in ('open', 'part_received')
      and ({IS_SERVICE}) is true
      and (cast(:person as text) is null or :person in (r.requester, r.on_behalf_of))
    order by p.sent_at nulls last, l.po_no, l.line_no
"""  # noqa: S608 - fixed SQL fragments


def open_lines(db: Session, *, for_person: str | None = None) -> list[dict[str, Any]]:
    """Service lines on sent orders that still wait for confirmation; only those a person asked for, when one is named."""
    out: list[dict[str, Any]] = []
    policy = input_policy.load(db)
    for r in db.execute(text(_OPEN), {"st": list(goods.RECEIVABLE), "person": for_person}).mappings():
        price, ordered, done = Decimal(r["unit_price"]), Decimal(r["qty"]), Decimal(r["received_qty"])
        out.append(
            {
                **dict(r),
                "amount": (ordered * price).quantize(Decimal("0.01")),
                "confirmed_amount": (done * price).quantize(Decimal("0.01")),
                "left": max(ordered - done, Decimal(0)),
                "whole_quantity": policy.whole(r["uom"], r["attributes"] if r["uom"] == r["base_uom"] else None),
            }
        )
    return out


def invoice_states(db: Session, orders: set[str]) -> dict[tuple[str, int], str]:
    """Show the requester the invoice state of their service line without exposing the supplier's invoice."""
    if not orders:
        return {}
    rows = db.execute(
        text(
            "select l.po_no, l.po_line_no, bool_or(i.status = 'blocked' and "
            "(m.reason_codes = 'service_not_confirmed' or 'service_not_confirmed' = any(m.reasons))) as held "
            "from invoice_line l join invoice i on i.no = l.invoice_no "
            "left join match_result m on m.invoice_no = i.no and m.invoice_line_no = l.line_no "
            "where l.po_no = any(:orders) and i.type = 'invoice' and i.status <> 'cancelled' "
            "group by l.po_no, l.po_line_no"
        ),
        {"orders": sorted(orders)},
    )
    return {(po, line): "held" if held else "invoiced" for po, line, held in rows}


def entries(db: Session, *, po_no: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    """Service entries, newest first (all of them, or one order's). Reconciliation counts them as receipts."""
    return [
        dict(r)
        for r in db.execute(
            text(
                "select e.*, l.description, l.uom, coalesce(s.trade_name, s.legal_name) as supplier, u.name as accepted_by_name "
                "from service_entry e join po_line l on l.po_no = e.po_no and l.line_no = e.po_line_no "
                "join po p on p.no = e.po_no join supplier s on s.code = p.supplier_code "
                "left join org_user u on u.code = e.accepted_by where (cast(:p as text) is null or e.po_no = :p) "
                "order by e.created_at desc, e.no desc limit :n"
            ),
            {"p": po_no, "n": limit},
        ).mappings()
    ]
