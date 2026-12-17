"""Goods receipt: what arrived against a sent order, checked, accepted or rejected, and put into stock.

A receipt is posted by a store person who is not the buyer, an approver or the requester of that order (segregation of
duties). An item that needs inspection (its item or its category says so) waits: a stocked one goes into stock as
quarantine (receiving/quality.py), but nothing counts for the order until an inspection by someone else says how much was
accepted; then the accepted part becomes usable and the rejected part blocked. New receipts must fit the order's remaining
tolerance. Excess held on earlier receipts can still be accepted by revising the order or returned
(`receiving/excess.py`). Units rejected at the gate go back with a
return challan (`receiving/returns.py`). What is accepted raises the received quantity of the order line (which the invoice
match uses later) and, for stocked items, the usable stock.
A service line is not received here: the requester confirms it (receiving/services.py). A serialised item needs one serial
number per unit received; a serial already received for the item is refused, and the serials of rejected units are kept
with their status so they no longer block the replacement (DF-31).
An item kept by batch (the per-item flag `batch_controlled`) needs its batch number, its manufacturing date and its expiry
date on every line: those units become one `stock_lot` (`receiving/batches.py`), the movements carry it, and the
inspection releases the batch (never by the receiver, and only with the certificate its category requires verified).
"""

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import budget_ledger
from p2p.approvals.workflow import org_code_of
from p2p.formulas import receiving as rules
from p2p.formulas.calendar import IST, business_today
from p2p.formulas.money import format_qty
from p2p.formulas.quantities import Policy, ReceiptLimit
from p2p.invoices import tolerances
from p2p.orders import sources as po_sources
from p2p.platform import audit, input_policy, notifications, numbering, outbox, reference, settings, sod_rules, tasks
from p2p.platform.sod import Actor, user
from p2p.receiving import batches, quality
from p2p.receiving.kinds import service_lines
from p2p.requests import reservation

log = logging.getLogger(__name__)
RECEIVABLE = ("sent", "acknowledged", "part_received")
SLA_HOURS = Decimal(18)  # a buyer's next step on a receipt is counted in working hours (as block 8)


class ReceiptError(Exception):
    """A receipt that is refused: `status` is the HTTP answer (`422` for what was typed, else `409`)."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class LineIn:
    po_line_no: int
    qty_received: Decimal
    qty_rejected: Decimal | None = None
    reject_reason: str | None = None
    serials: list[str] | None = None  # one per unit received, for a serialised item
    rejected_serials: list[str] | None = None  # one per unit rejected, from those received
    batch_no: str | None = None  # the batch, for an item kept by batch
    mfg_date: date | None = None
    expiry_date: date | None = None
    qty_refused: Decimal | None = None  # delivered above the tolerance and left on the vehicle: never taken in (L3-11)
    refused_reason: str | None = None


@dataclass
class Header:
    challan: str | None = None
    invoice_ref: str | None = None
    eway_bill: str | None = None
    vehicle: str | None = None
    remarks: str | None = None
    lr_no: str | None = None
    sod_reason: str | None = None  # why the person who asked for the goods receives them (an allowed_logged pair)


@dataclass
class Posted:
    no: str
    po_no: str
    po_status: str
    pending_inspection: list[int] = field(default_factory=list)
    accepted: dict[int, Decimal] = field(default_factory=dict)
    excess: dict[int, Decimal] = field(default_factory=dict)  # units above the order held for the buyer
    return_no: str | None = None  # the gate rejection's return challan
    refused: dict[int, Decimal] = field(default_factory=dict)  # units refused at the dock, by order line
    rematched: list[str] = field(default_factory=list)  # blocked invoices matched again after the goods were accepted


@dataclass
class Decision:
    po_line_no: int
    qty_accepted: Decimal
    qty_rejected: Decimal
    reason: str | None = None
    rejected_serials: list[str] | None = None


def over_pct(db: Session, category: str | None, on: date | None = None) -> Decimal:
    """The over-delivery the company accepts for a category on the date (its own row first, then the one for any
    category), from the tolerance version in force that day."""
    return tolerances.in_force(db, on or business_today()).decimal("receipt_over_pct", "0", category)


BUYER_MAY_RECEIVE = "buyer_may_receive"


def requester_of(db: Session, po: dict[str, Any], *, person_only: bool = False) -> str | None:
    """Who asked for the goods. A request the system made (stock level, ERP demand) has no requester: its owner is the
    department's head, who answers for it but did not ask. `person_only` leaves that owner out."""
    return db.execute(
        text(f"select {'requester' if person_only else 'coalesce(requester, owner_code)'} from request where no = :r"),  # noqa: S608
        {"r": po["request_no"]},
    ).scalar()


def requester_shares(db: Session, po: dict[str, Any], user_id: int, on: date | None = None) -> sod_rules.Rule | None:
    """The rule that lets this person receive goods they asked for (`sod_rule` requester+receiver `allowed_logged`), when
    they are the order's requester; the receipt then needs a reason and is an audit row `sod.exception`."""
    me = org_code_of(db, user_id)
    if me is None or me != requester_of(db, po):
        return None
    rule = sod_rules.mode_of(db, "requester", "receiver", on or business_today())
    return rule if rule.mode == sod_rules.ALLOWED_LOGGED else None


def conflict_of(
    db: Session,
    po: dict[str, Any],
    user_id: int,
    *,
    requester_may: bool = False,
    receiving: bool = False,
    inspecting: bool = False,
    on: date | None = None,
) -> str | None:
    """Why this person may not receive this order, or None. The receiver differs from the buyer, the approvers and the
    requester (`requester_may`: a service is confirmed by the person who asked for it, so that is their duty).
    `receiving`: the question is about booking (or reversing) a receipt. A small team may let the order's buyer do that
    (setting `buyer_may_receive`), since the buyer holds none of the five duties of segregation; never an inspection.
    The requester may book it when the company's `sod_rule` for requester+receiver on the date is `allowed_logged`
    (`requester_shares`: with a reason); never inspect it. `inspecting`: only a person who asked for the goods counts as
    the requester, not the head of the department that a system-made request belongs to (so the store can inspect them)."""
    me = org_code_of(db, user_id)
    if me is None:
        return None  # a login with no place in the organisation holds none of those duties
    approvers = {
        r[0]
        for r in db.execute(
            text("select acted_by from po_approval_step where po_no = :p and acted_by is not null"), {"p": po["no"]}
        )
    }
    if me == po["buyer"] and not (receiving and settings.value(db, BUYER_MAY_RECEIVE, "false") == "true"):
        return "the buyer who ordered cannot also receive the goods"
    if me in approvers:
        return "an approver of the order cannot also receive the goods"
    if me == requester_of(db, po, person_only=inspecting) and not requester_may:
        if receiving and requester_shares(db, po, user_id, on) is not None:
            return None
        return "the person who asked for the goods cannot also receive them"
    return None


def shared_reason(header_reason: str | None, rule: sod_rules.Rule | None) -> str | None:
    """The reason a requester who receives their own goods must give (None when no reason is needed)."""
    if rule is None:
        return None
    why = (header_reason or "").strip()
    if not why:
        raise ReceiptError(
            "segregation of duties: you asked for these goods; say why you receive them yourself (sod_reason)", 422
        )
    return why


def _item(db: Session, item_code: str | None) -> dict[str, Any]:
    none = {
        "stocked": False, "inspection_required": False, "category_inspection": False, "serialised": False,
        "batch_controlled": False, "certificate_required": False, "category_code": None, "name": None, "uom": None, "base_uom": None, "attributes": None,
    }  # fmt: skip
    if not item_code:
        return none
    row = (
        db.execute(
            text(
                "select i.stocked, i.inspection_required, coalesce(c.inspection_required, false) as category_inspection, "
                "coalesce(c.certificate_required, false) as certificate_required, i.batch_controlled, i.serialised, "
                "i.category_code, i.name, coalesce(i.purchase_uom, i.base_uom) as uom, i.base_uom, i.attributes "
                "from item i left join item_category c on c.code = i.category_code where i.code = :c"
            ),
            {"c": item_code},
        )
        .mappings()
        .first()
    )
    return {**none, **dict(row)} if row else none


def needs_inspection(item: dict[str, Any]) -> bool:
    return rules.needs_inspection(item["inspection_required"], item["category_inspection"])


def batch_of(ln: LineIn, item: dict[str, Any]) -> tuple[str, date | None, date | None]:
    """The batch a line of an item kept by batch names: its number, its manufacturing date and its expiry date. An item
    not kept by batch may not carry one."""
    number = (ln.batch_no or "").strip()
    if not item["batch_controlled"]:
        if number or ln.expiry_date or ln.mfg_date:
            raise ReceiptError(
                f"line {ln.po_line_no}: {item['name'] or 'the item'} is not kept by batch, so it has no batch or dates"
            )
        return "", None, None
    if not number:
        raise ReceiptError(
            f"line {ln.po_line_no}: {item['name'] or 'the item'} is kept by batch: give its batch number and its expiry "
            f"date"
        )
    if ln.expiry_date is None:
        raise ReceiptError(f"line {ln.po_line_no}: batch {number} needs its expiry date")
    if ln.mfg_date and ln.expiry_date < ln.mfg_date:
        raise ReceiptError(f"line {ln.po_line_no}: batch {number} expires before it was made")
    return number, ln.mfg_date, ln.expiry_date


def _ratio(line: dict[str, Any]) -> Decimal:
    """Stock units per unit of the order line."""
    return Decimal(line["base_qty"]) / Decimal(line["qty"]) if line["base_qty"] else Decimal(1)


def pending_receipt_sql(order: str, line: str) -> str:
    """Quantity already at the store, awaiting inspection. References are fixed SQL columns or parameters."""
    return (
        "select coalesce(sum(g.qty_received), 0) from gr_line g join goods_receipt h on h.no = g.gr_no "  # noqa: S608
        f"where g.po_no = {order} and g.po_line_no = {line} and g.qty_accepted is null and h.status = 'posted'"
    )


def receipt_limit(
    db: Session,
    po_no: str,
    line: dict[str, Any],
    item: dict[str, Any],
    as_of: date,
    policy: Policy,
    *,
    include_pending: bool = True,
) -> ReceiptLimit:
    pending = (
        db.scalar(
            text(pending_receipt_sql(":p", ":l")),
            {"p": po_no, "l": line["line_no"]},
        )
        if include_pending
        else 0
    )
    unit = line["uom"]
    whole = item["serialised"] or policy.whole(unit, item["attributes"] if unit == item["base_uom"] else None)
    received = Decimal(line["received_qty"]) + Decimal(pending or 0)
    return ReceiptLimit(Decimal(line["qty"]), received, over_pct(db, item["category_code"], as_of), unit, whole)


def check_arrival(
    db: Session,
    po_no: str,
    line: dict[str, Any],
    received: LineIn,
    as_of: date,
    policy: Policy,
) -> tuple[dict[str, Any], rules.SplitResult]:
    """Check a delivery against the same remaining allowance used by the form and the ERP import."""
    item = _item(db, line["item_code"])
    limit = receipt_limit(db, po_no, line, item, as_of, policy)
    try:
        if received.qty_received.is_finite() and received.qty_received > limit.maximum:
            raise ValueError(limit.words)
        policy.quantity(received.qty_received, line["uom"], "Quantity received", whole=limit.whole)
        policy.quantity(
            received.qty_rejected or Decimal(0), line["uom"], "Quantity rejected", whole=limit.whole, zero=True
        )
        refused = received.qty_refused or Decimal(0)
        policy.quantity(refused, line["uom"], "Quantity refused at the dock", whole=limit.whole, zero=True)
        if refused > 0 and not (received.refused_reason or "").strip():
            raise ValueError("a reason is needed for the quantity refused at the dock")
        arriving = rules.split(received.qty_received, received.qty_rejected)
        if item["stocked"]:
            policy.stock_quantity(
                received.qty_received * _ratio(line), item["base_uom"], "Stock quantity received", item["attributes"]
            )
        return item, arriving
    except ValueError as exc:
        raise ReceiptError(f"Line {received.po_line_no}. {exc}", status=422) from None


def count_accepted(
    db: Session,
    gr_no: str,
    po: dict[str, Any],
    line: dict[str, Any],
    accepted: Decimal,
    as_of: date,
    *,
    in_stock: bool = False,
    move_stock: bool = True,
    actor: Actor = audit.SYSTEM,
    lot_id: int | None = None,
) -> None:
    """What was accepted (or confirmed, for a service) counts against the order line, and stocked goods go into stock
    (unless they are there already, in quarantine: `in_stock`). A stocked line's accepted goods are spent against its
    budget now, at the order price (D-10), one charge for each request line behind the order line (`po_line_source`).
    `move_stock` is False for a receipt from the ERP: its stock comes through the stock import (OP-17). The movement
    carries the line's batch, when it has one."""
    if accepted <= 0:
        return
    total = Decimal(line["received_qty"]) + accepted
    db.execute(
        text("update po_line set received_qty = :t, status = :s where po_no = :p and line_no = :l"),
        {"t": total, "s": rules.line_status(Decimal(line["qty"]), total), "p": po["no"], "l": line["line_no"]},
    )
    item = _item(db, line["item_code"])
    if item["stocked"] and line["item_code"] and not in_stock and move_stock:
        ratio = _ratio(line)
        db.execute(
            text(
                "insert into stock_movement (id, item_code, location_code, date, type, qty, unit_cost, ref_doc, source, "
                "lot_id) values (:id, :i, :loc, :d, 'receipt', :q, :c, :ref, 'platform', :lot)"
            ),
            {
                "id": f"SM-{gr_no}-{line['line_no']}",
                "i": line["item_code"],
                "loc": po["ship_to_location"],
                "d": as_of,
                "q": (accepted * ratio).quantize(rules.QTY),
                "c": rules.stock_unit_cost(Decimal(line["unit_price"]), Decimal(line["qty"]), line["base_qty"]),
                "ref": gr_no,
                "lot": lot_id,
            },
        )
    # the accepted quantity is shared to the request lines behind the order line, earliest need first (6.2)
    shares = po_sources.receive(db, po["no"], int(line["line_no"]), accepted)
    budget_ledger.post_receipt(db, gr_no, po["no"], int(line["line_no"]), accepted, as_of, actor, shares=shares)


def refresh_order(db: Session, po_no: str, *, fallback_to: str | None = None) -> str:
    """The order's status from its lines; when nothing is received any more, `fallback_to` (sent, or the version the
    supplier acknowledged) when one is given."""
    statuses = [r[0] for r in db.execute(text("select status from po_line where po_no = :p"), {"p": po_no})]
    new = rules.order_status(statuses)
    if new is None and fallback_to is not None:
        new = fallback_to
    if new:
        current = db.execute(text("select status from po where no = :p"), {"p": po_no}).scalar_one()
        # a held or closed status is not reopened by a line changing under it
        if current not in ("closed", "cancelled", "draft", "submitted", "approved"):
            db.execute(text("update po set status = :s where no = :p"), {"s": new, "p": po_no})
        return str(current) if current in ("closed", "cancelled") else new
    return str(db.execute(text("select status from po where no = :p"), {"p": po_no}).scalar_one())


def uncount(
    db: Session,
    po: dict[str, Any],
    line: dict[str, Any],
    qty: Decimal,
    as_of: date,
    *,
    source: str,
    gr_no: str | None,
    actor: Actor,
) -> Decimal:
    """Take a counted quantity back off the order line (a counted return, or a receipt reversal): the line and the order
    take their status from the lines, the request lines behind it give the quantity back latest need first, and the
    budget takes back what the goods spent. The caller commits. Returns the quantity the line has received now."""
    left = max(Decimal(line["received_qty"]) - qty, Decimal(0))
    db.execute(
        text("update po_line set received_qty = :t, status = :s where po_no = :p and line_no = :l"),
        {"t": left, "s": rules.line_status(Decimal(line["qty"]), left), "p": po["no"], "l": line["line_no"]},
    )
    shares = po_sources.take_back(db, po["no"], int(line["line_no"]), qty)
    budget_ledger.post_reversal(db, gr_no, po["no"], int(line["line_no"]), qty, as_of, source, actor, shares=shares)
    if source == "return" and gr_no is not None:
        from p2p.receiving import autopilot_receipts

        autopilot_receipts.queue(db, po["no"], gr_no, f"return:{line['line_no']}:{line['received_qty']}", on=as_of)
    return left


def order_fallback(po: dict[str, Any]) -> str:
    """Where a sent order goes back to when nothing is received any more: the version the supplier acknowledged, if it
    acknowledged the version it is at, else sent."""
    if int(po.get("acknowledged_version") or 0) == int(po.get("version") or 0) and po.get("acknowledged_version"):
        return "acknowledged"
    return "sent"


def _serials(db: Session, item_code: str, ln: LineIn, *, as_of: date) -> list[str]:
    """The serial numbers of a serialised item: one per unit received, none already received for the item."""
    try:
        numbers = rules.check_serials(ln.serials or [], ln.qty_received)
    except ValueError as exc:
        raise ReceiptError(f"line {ln.po_line_no}: {exc}") from None
    taken = sorted(
        r[0]
        for r in db.execute(
            text("select serial from serial_number where item_code = :i and serial = any(:s) and status = 'received'"),
            {"i": item_code, "s": numbers},
        )
    )
    if taken:
        raise ReceiptError(
            f"line {ln.po_line_no}: {'serial number' if len(taken) == 1 else 'serial numbers'} already received for {item_code}: {', '.join(taken)}"
        )  # fmt: skip
    return numbers


def open_excess(db: Session, gr_no: str, line_no: int, qty: Decimal, uom: str | None, hold_id: int | None) -> int:
    """One `receipt_excess` row, waiting for the buyer. The caller commits."""
    return int(
        db.execute(
            text(
                "insert into receipt_excess (gr_no, po_no, po_line_no, qty, uom, hold_id) "
                "select :g, po_no, po_line_no, :q, :u, :h from gr_line where gr_no = :g and po_line_no = :l returning id"
            ),
            {"g": gr_no, "l": line_no, "q": qty, "u": uom, "h": hold_id},
        ).scalar_one()
    )


def excess_task(
    db: Session,
    tenant: str,
    gr_no: str,
    po: dict[str, Any],
    line: dict[str, Any],
    excess_id: int,
    qty: Decimal,
    uom: str | None,
    item_name: str | None,
    location: str,
) -> int | None:
    """The buyer's task: accept the excess by revising the order, or return it (18 working hours)."""
    if not po.get("buyer"):
        return None
    assignee = notifications.login_of(db, tenant, str(po["buyer"]))
    if assignee is None:
        return None
    words = f"{format_qty(qty)} {uom or ''}".strip()
    title = f"{words} of {item_name or 'an item'} arrived above {po['no']} on {gr_no}"
    task_id = tasks.create_task(
        db,
        tenant,
        kind="receipt_excess",
        title=title,
        assignee=assignee,
        sla_hours=SLA_HOURS,
        escalation_chain=notifications.purchase_manager_chain(db, tenant, never=assignee),
        payload={
            "gr_no": gr_no,
            "po_no": po["no"],
            "line_no": line["line_no"],
            "excess_id": excess_id,
            "calendar_location": location,
        },
        email_note="Accept them by revising the order, or return them",
        calendar=reference.calendar_for_location(db, location),
    )
    db.execute(text("update receipt_excess set task_id = :t where id = :i"), {"t": task_id, "i": excess_id})
    return task_id


def _gate_return(
    db: Session,
    tenant: str | None,
    user_id: int,
    po: dict[str, Any],
    gr_no: str,
    rejected: list[dict[str, Any]],
    as_of: date,
) -> str | None:
    """The units rejected at the gate go back with the delivery: one return challan, already dispatched (OP-9)."""
    if not rejected:
        return None
    from p2p.receiving import returns  # noqa: PLC0415 - returns builds on receipts

    return returns.gate_return(db, tenant, user_id, po, gr_no, rejected, as_of)


def post_receipt(
    db: Session,
    po_no: str,
    lines: list[LineIn],
    header: Header,
    user_id: int,
    *,
    as_of: date,
    tenant: str | None = None,
    source: str = "platform",
    external_ref: str | None = None,
    external_lines: dict[int, str] | None = None,
    erp: bool = False,
    received_by: str | None = None,
    skip_conflict: bool = False,
    move_stock: bool = True,
) -> Posted:
    found = db.execute(text("select * from po where no = :n for update"), {"n": po_no}).mappings().first()
    if found is None:
        raise ReceiptError(f"{po_no} does not exist")
    po = dict(found)
    if po["status"] not in RECEIVABLE:
        raise ReceiptError(f"{po_no} is {po['status']}; goods can only be received against an order that was sent")
    if not lines:
        raise ReceiptError("a receipt needs at least one line")
    if len({ln.po_line_no for ln in lines}) != len(lines):
        raise ReceiptError("a line appears twice in the receipt")
    shared: sod_rules.Rule | None = None
    if not skip_conflict:
        conflict = conflict_of(db, po, user_id, receiving=True, on=as_of)
        if conflict:
            raise ReceiptError(f"segregation of duties: {conflict}")
        shared = requester_shares(db, po, user_id, as_of)
    shared_why = shared_reason(header.sod_reason, shared)
    order_lines = {
        r["line_no"]: dict(r)
        for r in db.execute(
            text("select * from po_line where po_no = :n order by line_no for update"), {"n": po_no}
        ).mappings()
    }
    plan: list[
        tuple[LineIn, dict[str, Any], dict[str, Any], rules.SplitResult | None, tuple[str, date | None, date | None]]
    ] = []  # fmt: skip
    result: rules.SplitResult | None
    services = service_lines(db, po_no)
    serials: dict[int, list[str]] = {}
    rejected_serials: dict[int, list[str]] = {}
    policy = input_policy.load(db)
    for ln in lines:
        row = order_lines.get(ln.po_line_no)
        if row is None or row["status"] not in ("open", "part_received"):
            raise ReceiptError(f"line {ln.po_line_no} is not open on {po_no}")
        if ln.po_line_no in services:
            raise ReceiptError(
                f"line {ln.po_line_no} ({row['description']}) is a service: the person who asked for it confirms it"
            )
        item, arriving = check_arrival(db, po_no, row, ln, as_of, policy)
        if item["serialised"]:
            serials[ln.po_line_no] = _serials(db, row["item_code"], ln, as_of=as_of)
        batch = batch_of(ln, item)
        waiting = needs_inspection(item) and not erp
        if waiting:
            if ln.qty_rejected:
                raise ReceiptError(f"line {ln.po_line_no} needs inspection: the inspection decides what is rejected")
            plan.append((ln, row, item, None, batch))
            continue
        result = arriving
        if result.rejected > 0 and not (ln.reject_reason or "").strip():
            raise ReceiptError(f"line {ln.po_line_no}: a reason is needed for the rejected quantity")
        if item["serialised"] and result.rejected > 0:
            try:
                rejected_serials[ln.po_line_no] = rules.check_rejected_serials(
                    result.rejected, ln.rejected_serials or [], serials[ln.po_line_no], ln.po_line_no
                )
            except ValueError as exc:
                raise ReceiptError(str(exc), status=422) from None
        plan.append((ln, row, item, result, batch))

    pending = [ln.po_line_no for ln, _, _, res, _ in plan if res is None]
    me = org_code_of(db, user_id) or f"user:{user_id}"
    by = received_by or me
    gr_no = numbering.next_number(db, "goods_receipt", as_of, location_code=po["ship_to_location"])
    db.execute(
        text(
            "insert into goods_receipt (no, po_no, location_code, gate_entry_at, received_by, delivery_challan_no, "
            "supplier_invoice_ref, eway_bill_no, vehicle_no, inspection_status, accepted_on, remarks, posted_by, "
            "tolerance_version, source, external_ref) values (:no, :po, :loc, :gate, :by, :dc, :inv, :ew, :veh, :ins, "
            ":acc, :rem, :u, :tv, :src, :ext)"
        ),
        {
            "tv": tolerances.in_force(db, as_of).version,
            "no": gr_no,
            "po": po_no,
            "loc": po["ship_to_location"],
            # the gate entry is the posting day, not the clock: the reversal window counts from it (OP-14)
            "gate": datetime.combine(as_of, time(10), IST),
            "by": by,
            "dc": header.challan,
            "inv": header.invoice_ref,
            "ew": header.eway_bill,
            "veh": header.vehicle,
            "ins": "pending" if pending else "not_required",
            "acc": None if pending else as_of,
            "rem": header.remarks,
            "u": str(user_id),
            "src": source,
            "ext": external_ref,
        },
    )
    for line_no, numbers in serials.items():
        for serial in numbers:
            db.execute(
                text(
                    "insert into serial_number (item_code, serial, gr_no, po_no, po_line_no, status) "
                    "values (:i, :s, :g, :p, :l, 'received') on conflict do nothing"
                ),
                {"i": order_lines[line_no]["item_code"], "s": serial, "g": gr_no, "p": po_no, "l": line_no},
            )
    for line_no, numbers in rejected_serials.items():
        db.execute(
            text(
                "update serial_number set status = 'rejected' where gr_no = :g and po_line_no = :l and serial = any(:s)"
            ),
            {"g": gr_no, "l": line_no, "s": numbers},
        )
    accepted_by_line: dict[int, Decimal] = {}
    excess_by_line: dict[int, Decimal] = {}
    refused_by_line = {ln.po_line_no: ln.qty_refused for ln, *_ in plan if ln.qty_refused and ln.qty_refused > 0}
    quarantined: dict[int, str] = {}
    gate: list[dict[str, Any]] = []
    lots_made: dict[int, str] = {}
    for ln, row, item, result, batch in plan:
        batch_no, mfg_date, expiry_date = batch
        lot_id = None
        if batch_no:
            lot_id = batches.open_lot(
                db,
                gr_no=gr_no,
                line_no=ln.po_line_no,
                item=str(row["item_code"]),
                location=po["ship_to_location"],
                batch_no=batch_no,
                mfg_date=mfg_date,
                expiry_date=expiry_date,
                waiting=result is None,
            )
            lots_made[ln.po_line_no] = batch_no
        db.execute(
            text(
                "insert into gr_line (gr_no, po_no, po_line_no, qty_received, qty_accepted, qty_rejected, "
                "reject_reason, qty_excess, external_line, batch_no, mfg_date, expiry_date, lot_id, qty_refused, "
                "refused_reason) values (:g, :p, :l, :r, :a, :x, :why, :e, :ext, :b, :m, :ex, :lot, :rf, :rfwhy)"
            ),
            {
                "g": gr_no,
                "p": po_no,
                "l": ln.po_line_no,
                "r": ln.qty_received,
                "a": None if result is None else result.accepted,
                "x": None if result is None else result.rejected,
                "why": (ln.reject_reason or "").strip() or None,
                "e": Decimal(0),
                "ext": (external_lines or {}).get(ln.po_line_no),
                "b": batch_no or None,
                "m": mfg_date,
                "ex": expiry_date,
                "lot": lot_id,
                "rf": ln.qty_refused or Decimal(0),
                "rfwhy": (ln.refused_reason or "").strip() or None,
            },
        )
        if result is None:
            if item["stocked"] and row["item_code"]:
                qty = (ln.qty_received * _ratio(row)).quantize(rules.QTY)
                cost = rules.stock_unit_cost(Decimal(row["unit_price"]), Decimal(row["qty"]), row["base_qty"])
                quality.receive_into_quarantine(
                    db, gr_no, ln.po_line_no, row["item_code"], po["ship_to_location"], qty, cost, me, as_of,
                    lot_id=lot_id,
                )  # fmt: skip
                quarantined[ln.po_line_no] = str(qty)
            continue
        if result.rejected > 0:
            gate.append(
                {
                    "line": ln.po_line_no,
                    "row": row,
                    "qty": result.rejected,
                    "reason": (ln.reject_reason or "").strip(),
                    "serials": rejected_serials.get(ln.po_line_no, []),
                }
            )
        accepted_by_line[ln.po_line_no] = result.accepted
        excess_by_line[ln.po_line_no] = Decimal(0)
        count_accepted(
            db, gr_no, po, row, result.accepted, as_of, in_stock=False, move_stock=move_stock, actor=user(user_id),
            lot_id=lot_id,
        )  # fmt: skip
    return_no = _gate_return(db, tenant, user_id, po, gr_no, gate, as_of)
    status = refresh_order(db, po_no)
    if gate:
        audit.record(
            db,
            user(user_id),
            "grn.gate_return",
            "goods_receipt",
            gr_no,
            after={"return": return_no},
        )
    if shared is not None and shared_why:
        sod_rules.record_exception(
            db, user(user_id), "goods_receipt", gr_no, shared, shared_why, po_no=po_no, request_no=po["request_no"]
        )
    audit.record(
        db,
        user(user_id),
        "grn.post",
        "goods_receipt",
        gr_no,
        after={
            "po": po_no,
            "lines": {ln.po_line_no: str(ln.qty_received) for ln in lines},
            "accepted": {k: str(v) for k, v in accepted_by_line.items()},
            "excess": {k: str(v) for k, v in excess_by_line.items()},
            **({"refused": {k: str(v) for k, v in refused_by_line.items()}} if refused_by_line else {}),
            "pending_inspection": pending,
            "quarantine": quarantined,
            "batches": lots_made,
            "po_status": status,
            "return_no": return_no,
            **({"lr_no": header.lr_no} if header.lr_no else {}),
            **({"serials": serials} if serials else {}),
        },
    )
    from p2p.receiving import autopilot_receipts

    autopilot_receipts.queue(db, po_no, gr_no, "post", on=as_of)
    db.commit()
    if return_no:  # the goods leave with the delivery: the supplier is told, as for any other return
        from p2p.receiving import returns  # noqa: PLC0415 - returns builds on receipts

        returns.mail_supplier(db, tenant or "", return_no, as_of)
    rematched = _rematch_accepted(db, po_no, [line for line, qty in accepted_by_line.items() if qty > 0], gr_no)
    return Posted(
        gr_no, po_no, status, pending, accepted_by_line, excess_by_line, return_no, refused_by_line, rematched
    )


def inspect(
    db: Session, gr_no: str, decisions: list[Decision], user_id: int, *, as_of: date, tenant: str | None = None
) -> Posted:
    """Record what the inspection accepted and rejected on the lines that were waiting. The person who received the
    goods, the order's buyer, an approver or the requester may not inspect them (DF-35)."""
    gr = db.execute(text("select * from goods_receipt where no = :n for update"), {"n": gr_no}).mappings().first()
    if gr is None:
        raise ReceiptError(f"{gr_no} does not exist")
    if gr["inspection_status"] != "pending":
        raise ReceiptError(f"{gr_no} is not waiting for inspection")
    me = org_code_of(db, user_id) or f"user:{user_id}"
    if me == gr["received_by"] or str(user_id) == str(gr["posted_by"]):
        # a small company with one store and quality person may allow it (setting receiver_may_inspect)
        if settings.value(db, "receiver_may_inspect", "false").strip().lower() != "true":
            raise ReceiptError("segregation of duties: the person who received the goods cannot also inspect them")
        audit.record(
            db, user(user_id), "grn.inspect_by_receiver", "goods_receipt", gr_no,
            reason="the company allows the person who received the goods to inspect them (receiver_may_inspect)",
        )  # fmt: skip
    po = dict(db.execute(text("select * from po where no = :n for update"), {"n": gr["po_no"]}).mappings().one())
    conflict = conflict_of(db, po, user_id, inspecting=True)
    if conflict:
        raise ReceiptError(
            "segregation of duties: "
            + conflict.replace("receive the goods", "inspect the goods").replace("receive them", "inspect them")
        )
    waiting = {
        r["po_line_no"]: dict(r)
        for r in db.execute(
            text("select * from gr_line where gr_no = :g and qty_accepted is null order by po_line_no"), {"g": gr_no}
        ).mappings()
    }
    given = {d.po_line_no: d for d in decisions}
    if set(given) != set(waiting) or len(given) != len(decisions):
        raise ReceiptError(
            "the inspection must decide every line that is waiting, once: " + ", ".join(map(str, sorted(waiting)))
        )
    order_lines = {
        r["line_no"]: dict(r)
        for r in db.execute(
            text("select * from po_line where po_no = :n order by line_no for update"), {"n": po["no"]}
        ).mappings()
    }
    for line_no, line in waiting.items():
        d = given[line_no]
        if d.qty_accepted < 0 or d.qty_rejected < 0 or d.qty_accepted + d.qty_rejected != Decimal(line["qty_received"]):
            raise ReceiptError(
                f"line {line_no}: accepted and rejected must add up to the {line['qty_received']} received"
            )
        if d.qty_rejected > 0 and not (d.reason or "").strip():
            raise ReceiptError(f"line {line_no}: a reason is needed for the rejected quantity")
    total_rejected = Decimal(0)
    policy = input_policy.load(db)
    accepted_by_line: dict[int, Decimal] = {}
    excess_by_line: dict[int, Decimal] = {}
    blocked: dict[int, int] = {}
    inspected_serials: dict[int, list[str]] = {}
    for line_no, d in given.items():
        row = order_lines[line_no]
        item = _item(db, row["item_code"])
        received_serials = [
            r[0]
            for r in db.execute(
                text("select serial from serial_number where gr_no = :g and po_line_no = :l and status = 'received'"),
                {"g": gr_no, "l": line_no},
            )
        ]
        rejected = d.qty_rejected
        if item["serialised"] and rejected > 0:
            try:
                numbers = rules.check_rejected_serials(rejected, d.rejected_serials or [], received_serials, line_no)
            except ValueError as exc:
                raise ReceiptError(str(exc)) from None
        else:
            numbers = []
        limit = receipt_limit(db, po["no"], row, item, as_of, policy, include_pending=False)
        # A receipt entered before whole-unit validation may already carry a fractional arrival.
        legacy_fraction = limit.whole and Decimal(waiting[line_no]["qty_received"]) % 1 != 0
        try:
            policy.quantity(
                d.qty_accepted, row["uom"], "Quantity accepted", zero=True, whole=limit.whole and not legacy_fraction
            )
            policy.quantity(
                d.qty_rejected, row["uom"], "Quantity rejected", zero=True, whole=limit.whole and not legacy_fraction
            )
        except ValueError as exc:
            raise ReceiptError(f"Line {line_no}. {exc}", status=422) from None
        room = limit.maximum
        if item["serialised"] and d.qty_accepted > room:
            raise ReceiptError(
                f"line {line_no} ({row['description']}): {d.qty_accepted} is more than the {room} that may still be received"
            )  # fmt: skip
        split = rules.split_excess(d.qty_accepted, room)
        lot = batches.lot_of(db, gr_no, line_no)
        lot_id = int(lot["id"]) if lot else None
        if lot_id is not None and split.counted > 0:
            try:
                batches.release(
                    db,
                    user_id,
                    lot_id,
                    receiver=gr["received_by"],
                    certificate_required=bool(item["certificate_required"]),
                    today=as_of,
                )
            except batches.BatchError as exc:
                raise ReceiptError(str(exc)) from None
        db.execute(
            text(
                "update gr_line set qty_accepted = :a, qty_rejected = :x, reject_reason = :why, qty_excess = :e "
                "where gr_no = :g and po_line_no = :l"
            ),
            {
                "a": d.qty_accepted,
                "x": rejected,
                "why": (d.reason or "").strip() or None,
                "e": split.excess,
                "g": gr_no,
                "l": line_no,
            },
        )
        total_rejected += rejected
        accepted_by_line[line_no] = split.counted
        if d.qty_accepted > split.counted:
            excess_by_line[line_no] = split.excess
        for serial in numbers:
            inspected_serials.setdefault(line_no, []).append(serial)
        ratio = _ratio(row)
        held, excess_hold = quality.inspect_hold(
            db, gr_no, line_no, (split.counted * ratio).quantize(rules.QTY),
            (split.excess * ratio).quantize(rules.QTY), (rejected * ratio).quantize(rules.QTY), d.reason, me, as_of,
            lot_id=lot_id,
        )  # fmt: skip
        if held is not None:
            blocked[line_no] = held
        if split.excess > 0:
            excess_id = open_excess(db, gr_no, line_no, split.excess, row["uom"], excess_hold)
            if tenant:
                excess_task(
                    db,
                    tenant,
                    gr_no,
                    po,
                    row,
                    excess_id,
                    split.excess,
                    row["uom"],
                    row["description"],
                    po["ship_to_location"],
                )
        count_accepted(
            db,
            gr_no,
            po,
            row,
            split.counted,
            as_of,
            in_stock=True,
            actor=user(user_id),
            lot_id=lot_id,
        )
        if numbers:
            db.execute(
                text(
                    "update serial_number set status = 'rejected' where gr_no = :g and po_line_no = :l "
                    "and serial = any(:s)"
                ),
                {"g": gr_no, "l": line_no, "s": numbers},
            )
    db.execute(
        text(
            "update goods_receipt set inspection_status = :s, accepted_on = :d, inspected_by = :by, inspected_at = now() "
            "where no = :n"
        ),
        {"s": "failed" if total_rejected > 0 else "passed", "d": as_of, "by": me, "n": gr_no},
    )
    status = refresh_order(db, po["no"])
    audit.record(
        db,
        user(user_id),
        "grn.inspect",
        "goods_receipt",
        gr_no,
        after={
            "accepted": {k: str(v) for k, v in accepted_by_line.items()},
            "rejected": str(total_rejected),
            "excess": {k: str(v) for k, v in excess_by_line.items()},
            "quarantine": "decided",
            "blocked_holds": blocked,
            "inspected_by": me,
            "serials": inspected_serials or None,
        },
    )
    from p2p.receiving import autopilot_receipts

    autopilot_receipts.queue(db, po["no"], gr_no, "inspect", on=as_of)
    db.commit()
    rematched = _rematch_accepted(db, po["no"], list(accepted_by_line), gr_no)
    return Posted(gr_no, po["no"], status, [], accepted_by_line, excess_by_line, rematched=rematched)


def _rematch_accepted(db: Session, po_no: str, line_nos: list[int], grn: str) -> list[str]:
    """A receipt or an inspection raised what may be invoiced: the waiting quantity holds are matched again (block 11)."""
    from p2p.invoices import rematch  # noqa: PLC0415 - invoices builds on receiving

    return rematch.after_accepted(db, po_no, line_nos, grn=grn)


def reserve_arrived(db: Session, tenant: str, gr_no: str) -> None:
    """Stocked goods accepted on a receipt (at posting or inspection) are set aside at once for the open material requests
    that need them, by the system. It never undoes the receipt: a failure is only logged (the store check does it too)."""
    try:
        places = [
            (str(r[0]), str(r[1]))
            for r in db.execute(
                text(
                    "select distinct item_code, location_code from stock_movement "
                    "where ref_doc = :g and type in ('receipt', 'requalify') and quality = 'usable' and qty > 0"
                ),
                {"g": gr_no},
            )
        ]
        reservation.stock_rose(db, tenant, places, why=f"Goods accepted on {gr_no}")
    except Exception:  # noqa: BLE001 - setting stock aside must never undo or hide a receipt
        db.rollback()
        log.warning("could not set aside the stock of receipt %s", gr_no, exc_info=True)


def tell_requesters(db: Session, tenant: str, gr_no: str, *, inspected: bool = False) -> int:
    """Tell the people who asked for the goods what arrived on a receipt (or what the inspection decided), and the buyer.
    One notification each, in the app and by email. It never undoes or hides the receipt: a failure is only logged."""
    try:
        gr = db.execute(text("select po_no from goods_receipt where no = :n"), {"n": gr_no}).mappings().first()
        if gr is None:
            return 0
        rows = (
            db.execute(
                text(
                    "select g.po_line_no, l.description, l.uom, s.request_no, s.qty as source_qty, "
                    "g.qty_received, g.qty_accepted, g.qty_rejected, g.qty_excess, "
                    "count(*) over (partition by g.po_line_no) as sources "
                    "from gr_line g join po_line l on l.po_no = g.po_no and l.line_no = g.po_line_no "
                    "left join po_line_source s on s.po_no = g.po_no and s.po_line_no = g.po_line_no "
                    "and s.status <> 'cancelled' "
                    "where g.gr_no = :n order by g.po_line_no, s.need_by, s.request_no"
                ),
                {"n": gr_no},
            )
            .mappings()
            .all()
        )
        po = db.execute(text("select buyer, status from po where no = :p"), {"p": gr["po_no"]}).mappings().one()
        told = 0
        wanted = {str(r["request_no"]) for r in rows if r["request_no"]}
        people: dict[str, list[Any]] = {}
        for request_no in sorted(wanted):
            who = db.execute(
                text("select coalesce(requester, owner_code) from request where no = :r"), {"r": request_no}
            ).scalar()
            people.setdefault(str(who) if who else "", []).append(request_no)
        recipients = [(code, mine) for code, mine in people.items() if code]
        if po["buyer"] and str(po["buyer"]) not in {c for c, _ in recipients}:
            recipients.append((str(po["buyer"]), sorted(wanted)))
        for code, mine in recipients:
            uid = notifications.login_of(db, tenant, code)
            if uid is None:
                continue
            by_line: dict[int, dict[str, Any]] = {}
            for r in rows:
                if r["request_no"] not in mine:
                    continue
                entry = by_line.setdefault(int(r["po_line_no"]), {"row": r, "shares": []})
                entry["shares"].append((str(r["request_no"]), r["source_qty"]))
            lines = []
            for entry in by_line.values():
                r = entry["row"]
                what = f"{r['description'] or 'Item'} ({r['uom'] or 'units'})"
                if r["qty_accepted"] is None:
                    lines.append(f"- {what}: {format_qty(r['qty_received'])} received, waiting for inspection")
                elif Decimal(r["qty_rejected"] or 0) > 0:
                    lines.append(
                        f"- {what}: {format_qty(r['qty_accepted'])} accepted, {format_qty(r['qty_rejected'])} rejected"
                    )
                else:
                    lines.append(f"- {what}: {format_qty(r['qty_accepted'])} accepted")
                if int(r["sources"]) > 1:  # a consolidated line: say how much of it was for which request
                    lines.append("  " + ", ".join(f"{format_qty(qty or 0)} for {no}" for no, qty in entry["shares"]))
                if Decimal(r["qty_excess"] or 0) > 0:
                    lines.append(
                        f"  {format_qty(r['qty_excess'])} above the order held in quarantine; the buyer decides"
                    )
            if not lines:
                continue
            refused = all(  # every line sent back whole
                e["row"]["qty_accepted"] is not None
                and Decimal(e["row"]["qty_accepted"]) == 0
                and Decimal(e["row"]["qty_rejected"] or 0) > 0
                for e in by_line.values()
            )
            title = (
                f"Inspection done for {gr['po_no']}"
                if inspected
                else f"Goods refused for {gr['po_no']}"
                if refused
                else f"Goods arrived for {gr['po_no']}"
            )
            notifications.notify(
                db,
                tenant,
                uid,
                "goods_received",
                title,
                f"{title} (receipt {gr_no}):\n" + "\n".join(lines),
                link=f"#/purchase-orders/{gr['po_no']}",
            )
            told += 1
        return told
    except Exception:  # noqa: BLE001 - telling people must never undo or hide a receipt
        db.rollback()
        log.warning("could not notify about receipt %s", gr_no, exc_info=True)
        return 0


def tell_refused(db: Session, tenant: str, gr_no: str) -> int:
    """The buyer and the supplier hear what was left on the vehicle: the units refused at the dock and why. Returns how
    many people were told; a notice that fails never undoes the receipt."""
    try:
        gr = (
            db.execute(text("select po_no, delivery_challan_no from goods_receipt where no = :n"), {"n": gr_no})
            .mappings()
            .one()
        )
        lines = db.execute(
            text(
                "select g.qty_refused, g.refused_reason, d.uom, coalesce(d.description, d.item_code) as what "
                "from gr_line g join po_line d on d.po_no = g.po_no and d.line_no = g.po_line_no "
                "where g.gr_no = :n and g.qty_refused > 0 order by g.po_line_no"
            ),
            {"n": gr_no},
        ).mappings().all()  # fmt: skip
        if not lines:
            return 0
        po = db.execute(text("select buyer, supplier_code from po where no = :p"), {"p": gr["po_no"]}).mappings().one()
        words = [
            f"{format_qty(r['qty_refused'])} {r['uom'] or ''} {r['what']}: {r['refused_reason']}".replace("  ", " ")
            for r in lines
        ]
        told = 0
        uid = notifications.login_of(db, tenant, str(po["buyer"])) if po["buyer"] else None
        if uid is not None:
            notifications.notify(
                db, tenant, uid, "goods_refused", f"Goods refused at the dock on {gr['po_no']}",
                f"On {gr_no} the store refused what came above the tolerance: " + "; ".join(words),
                link=f"#/receiving/{gr_no}",
            )  # fmt: skip
            told += 1
        from p2p.masters import suppliers  # noqa: PLC0415 - supplier records build on masters

        found = suppliers.order_contact(db, str(po["supplier_code"]))
        if found:
            challan = f" (your challan {gr['delivery_challan_no']})" if gr["delivery_challan_no"] else ""
            body = (
                f"Your delivery against {gr['po_no']}{challan} had more than the order allows. "
                "The store took in what the order allows and did not accept the rest, which stays with you:\n"
                + "\n".join(f"- {w}" for w in words)
            )
            outbox.queue_email(
                db, to=found[0], subject=f"Goods refused at the dock on {gr['po_no']}", body=body, record=body,
                linked_type="goods_receipt", linked_ref=gr_no, supplier_code=po["supplier_code"],
            )  # fmt: skip
            audit.record(db, audit.SYSTEM, "grn.refused_mail", "goods_receipt", gr_no, after={"to": found[0]})
            told += 1
        db.commit()
        return told
    except Exception:  # noqa: BLE001 - telling people must never undo or hide the receipt
        db.rollback()
        log.warning("could not notify about the goods refused on %s", gr_no, exc_info=True)
        return 0


def tell_reversed(db: Session, tenant: str, gr_no: str, reason: str) -> int:
    """The buyer and the people who asked for the goods hear that a receipt was reversed (3.6)."""
    try:
        gr = db.execute(text("select po_no from goods_receipt where no = :n"), {"n": gr_no}).mappings().first()
        if gr is None:
            return 0
        po = db.execute(text("select buyer from po where no = :p"), {"p": gr["po_no"]}).mappings().one()
        codes = {
            r[0]
            for r in db.execute(
                text(
                    "select distinct r.requester from po_line l join request r on r.no = l.request_no "
                    "where l.po_no = :p and r.requester is not null"
                ),
                {"p": gr["po_no"]},
            )
        }
        if po["buyer"]:
            codes.add(str(po["buyer"]))
        told = 0
        for code in sorted(codes):
            uid = notifications.login_of(db, tenant, code)
            if uid is None:
                continue
            notifications.notify(
                db,
                tenant,
                uid,
                "goods_reversed",
                f"Receipt {gr_no} was reversed: {reason}",
                f"Receipt {gr_no} of {gr['po_no']} was reversed: {reason}",
                link=f"#/receiving/{gr_no}",
            )
            told += 1
        return told
    except Exception:  # noqa: BLE001 - telling people must never undo or hide the reversal
        db.rollback()
        log.warning("could not notify about the reversal of %s", gr_no, exc_info=True)
        return 0
