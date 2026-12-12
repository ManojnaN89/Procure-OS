"""Read the operational facts of a purchase order for people without price access."""

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import BusinessCalendar, business_today
from p2p.formulas.deliveries import line_due, working_days_late
from p2p.formulas.money import format_qty
from p2p.orders import dispatch_notes, document
from p2p.platform import reference
from p2p.platform.permissions import can
from p2p.receiving import goods
from p2p.receiving.kinds import service_lines


def _lines(db: Session, no: str, today: date, sent: bool, calendar: BusinessCalendar) -> list[dict[str, Any]]:
    rows = db.execute(
        text("""
            select l.line_no, l.item_code, l.description, l.qty, l.uom, l.need_by, l.promised_date, l.status,
                   l.received_qty, l.short_closed_qty, coalesce(g.pending, 0) as pending, coalesce(g.passed, 0) as passed
            from po_line l
            left join (
                select g.po_line_no,
                       sum(g.qty_received) filter (where g.qty_accepted is null) as pending,
                       sum(g.qty_accepted) filter (where h.inspected_at is not null) as passed
                from gr_line g join goods_receipt h on h.no = g.gr_no
                where g.po_no = :n and h.status = 'posted' group by g.po_line_no
            ) g on g.po_line_no = l.line_no
            where l.po_no = :n order by l.line_no
        """),
        {"n": no},
    ).mappings()
    services = service_lines(db, no)
    out = []
    for line in rows:
        due, _ = line_due(line["promised_date"], line["need_by"])
        received = line["received_qty"] + line["pending"]
        open_line = line["status"] in ("open", "part_received")
        still_due = max(Decimal(0), line["qty"] - line["short_closed_qty"] - received) if open_line else Decimal(0)
        out.append(
            {
                "line_no": line["line_no"],
                "item_code": line["item_code"],
                "name": line["description"],
                "uom": line["uom"],
                "qty": format_qty(line["qty"]),
                "received_qty": format_qty(received),
                "passed_qty": format_qty(line["passed"]),
                "still_due": format_qty(still_due),
                "due": due,
                "days_late": working_days_late(due, today, calendar) if sent and still_due else 0,
                # past its date even when no working day has passed since (a Friday date seen on Saturday)
                "past_due": bool(sent and still_due and due is not None and due < today),
                "status": line["status"],
                "open": still_due > 0,
                "service": line["line_no"] in services,
            }
        )
    return out


def _receipts(db: Session, no: str) -> list[dict[str, Any]]:
    rows = db.execute(
        text("""
            select g.no as id, g.created_at as at, g.status, g.inspection_status as inspection, g.inspected_at,
                   g.delivery_challan_no as challan, r.name as receiver, q.name as inspector,
                   l.uom, d.qty_received, d.qty_accepted,
                   exists (select 1 from stock_movement m where m.ref_doc = g.no and m.qty > 0
                           and m.type in ('receipt', 'requalify') and m.quality = 'usable') as stock_recorded
            from goods_receipt g
            left join org_user r on r.code = g.received_by left join org_user q on q.code = g.inspected_by
            left join gr_line d on d.gr_no = g.no
            left join po_line l on l.po_no = g.po_no and l.line_no = d.po_line_no
            where g.po_no = :n order by g.created_at desc, g.no, d.po_line_no
        """),
        {"n": no},
    ).mappings()
    receipts: dict[str, dict[str, Any]] = {}
    for row in rows:
        receipt = receipts.setdefault(
            row["id"],
            {
                k: row[k]
                for k in (
                    "id",
                    "at",
                    "status",
                    "inspection",
                    "inspected_at",
                    "challan",
                    "receiver",
                    "inspector",
                    "stock_recorded",
                )
            },
        )
        quantities = receipt.setdefault("quantities", [])
        if row["qty_received"] is not None:
            quantities.append(
                {
                    "received": format_qty(row["qty_received"]),
                    "passed": format_qty(row["qty_accepted"]) if row["qty_accepted"] is not None else None,
                    "uom": row["uom"],
                }
            )
    return list(receipts.values())


def detail(db: Session, po: dict[str, Any], user_id: int, status: str) -> dict[str, Any]:
    no = po["no"]
    context = (
        db.execute(
            text("""
            select b.email as buyer_email, b.phone as buyer_phone, u.name as requester,
                   r.created_at as request_at, r.decided_at as request_decided_at,
                   a.name as approver, f.sent_at as rfq_sent_at, f.confirmed_via,
                   coalesce(fc.display_name, fb.name) as rfq_buyer, aw.at as awarded_at,
                   coalesce(au.display_name, ao.name) as awarded_by,
                   s.acceptor_name, sc.name as contact_name, sp.display_name as sent_by
            from po p
            left join org_user b on b.code = p.buyer
            left join request r on r.no = p.request_no
            left join org_user u on u.code = coalesce(r.on_behalf_of, r.requester, r.owner_code)
            left join lateral (
                select acted_by from approval_step where request_no = r.no and round = r.approval_round
                and status = 'approved' order by step desc limit 1
            ) ap on true
            left join org_user a on a.code = ap.acted_by
            left join rfq f on f.no = p.rfq_no left join org_user fb on fb.code = f.buyer
            left join user_profile fc on fc.user_id = f.confirmed_by
            left join lateral (
                select coalesce(d.decided_at, aw.at) as at, aw.by_user from award aw
                left join award_decision d on d.id = aw.decision_id
                where aw.rfq_no = f.no and aw.supplier_code = p.supplier_code and exists (
                    select 1 from po_line l where l.po_no = p.no and l.source_ref = aw.quote_no
                ) order by aw.at desc limit 1
            ) aw on true
            left join user_profile au on cast(au.user_id as text) = aw.by_user
            left join org_user ao on ao.code = aw.by_user and au.user_id is null
            left join lateral (
                select acceptor_name from po_supplier_acceptance where po_no = p.no and po_version = p.version
                order by accepted_at desc, source, source_ref limit 1
            ) s on true
            left join po_version v on v.po_no = p.no and v.version = p.version
            left join lateral (
                select name from supplier_contact where supplier_code = p.supplier_code and lower(email) = lower(v.ack_address)
                order by is_primary desc nulls last, id limit 1
            ) sc on true
            left join lateral (
                select actor_type, actor_id from audit_event where entity = 'po' and entity_id = p.no
                and action = 'po.send' order by id desc limit 1
            ) sender on true
            left join user_profile sp on sender.actor_type = 'user' and cast(sp.user_id as text) = sender.actor_id
            where p.no = :n
        """),
            {"n": no},
        )
        .mappings()
        .one()
    )
    receivable = po["status"] in goods.RECEIVABLE
    calendar = reference.calendar_for_location(db, po["ship_to_location"])  # lateness in its working days
    lines = _lines(db, no, business_today(), receivable, calendar)
    open_goods = [line for line in lines if line["open"] and not line["service"]]
    due = min((line["due"] for line in (open_goods or lines) if line["due"]), default=None)
    place, address = document.delivery_place(db, po["ship_to_location"])
    return {
        "delivery_view": True,
        "id": no,
        "supplier": po["supplier_name"],
        "status": status,
        "version": po["version"],
        "ship_to_name": place,
        "ship_to_address": address,
        "due": due,
        "days_late": max((line["days_late"] for line in open_goods), default=0),
        "past_due": any(line["past_due"] for line in open_goods),
        "request_no": po["request_no"],
        "requester": context["requester"],
        "request_at": context["request_at"],
        "approved_at": context["request_decided_at"] or po["approved_at"],
        "approver": context["approver"] or ("Autopilot" if po["touchless"] else None),
        "rfq_no": po["rfq_no"],
        "rfq_sent_at": context["rfq_sent_at"],
        "rfq_sent_by": "Autopilot" if context["confirmed_via"] == "autopilot" else context["rfq_buyer"],
        "awarded_at": context["awarded_at"],
        "awarded_by": context["awarded_by"],
        "sent_at": po["sent_at"],
        "sent_by": context["sent_by"] or ("Autopilot" if po["touchless"] else None),
        "accepted_at": po["acknowledged_at"] if po["acknowledged_version"] == po["version"] else None,
        "acceptor": context["acceptor_name"] or context["contact_name"],
        "buyer": {"name": po["buyer_name"], "email": context["buyer_email"], "phone": context["buyer_phone"]},
        "can_receive": receivable
        and any(line["status"] in ("open", "part_received") and not line["service"] for line in lines)
        and can(db, user_id, "grn.create", location=po["ship_to_location"])
        and goods.conflict_of(db, po, user_id, receiving=True) is None,
        # the person who asked for the goods may receive them only with a reason (`sod_reason` on the receipt)
        "receive_needs_reason": goods.requester_shares(db, po, user_id) is not None,
        "awaiting_delivery": receivable and bool(open_goods),
        "lines": lines,
        "receipts": _receipts(db, no),
        "dispatches": [
            {k: note[k] for k in ("shipped_on", "expected_on", "lr_no", "lines", "in_transit_lines")}
            for note in dispatch_notes.notes(db, no, version=po["version"])
        ],
    }
