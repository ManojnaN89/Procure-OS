"""Read the current destination of decisions made through the approval and Stores queues."""

from typing import Any
from urllib.parse import quote

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.workflow import org_code_of
from p2p.invoices import trace, track
from p2p.orders import dispatch
from p2p.platform.outbox import tenant_of
from p2p.platform.rows import rows
from p2p.platform.sod import user


def request_next(db: Session, no: str, reader: track.Reader) -> dict[str, Any]:
    head = db.execute(
        text("""
        select r.status, coalesce(s.delegate, s.approver) as approver,
               coalesce(r.requester, r.owner_code) as requester,
               (select case when count(distinct c.buyer_user) = 1 then min(c.buyer_user) end
                from request_line l join item_category c on c.code = l.category_code
                where l.request_no = r.no and l.status <> 'cancelled') as buyer
        from request r left join approval_step s on s.request_no = r.no
          and s.round = r.approval_round and s.status = 'pending'
        where r.no = :no
        """),
        {"no": no},
    ).one()
    stage, owner, message = {
        "draft": ("request", head.requester, "Ready to submit"),
        "submitted": ("approval", head.approver, "Waiting for approval"),
        "returned": ("request", head.requester, "Returned for changes"),
        "rejected": ("rejected", None, "Request rejected"),
        "cancelled": ("cancelled", None, "Request cancelled"),
        "closed": ("closed", None, "Request closed"),
    }.get(head.status, ("sourcing", head.buyer, "Goes to sourcing"))
    people = trace.People(db)
    documents = []
    owner_name = None
    if head.status in ("approved", "closed"):
        for doc in rows(
            db,
            """
            select 'rfq' as kind, q.no, q.status, q.buyer as owner
            from rfq q where q.request_no = :no or exists (
                select 1 from rfq_line l where l.rfq_no = q.no and l.request_no = :no)
            union all
            select 'po', p.no, p.status, p.buyer from po p
            where p.request_no = :no or exists (select 1 from po_request l where l.po_no = p.no and l.request_no = :no)
            order by kind desc, no
            """,
            no=no,
        ):
            if reader.can_read(doc["kind"], doc["no"]):
                documents.append(
                    {
                        "kind": doc["kind"],
                        "no": doc["no"],
                        "status": doc["status"],
                        "href": reader.link(doc["kind"], doc["no"]),
                    }
                )
                if doc["status"] != "cancelled":
                    if doc["kind"] == "po":
                        downstream = order_next(db, doc["no"])
                        stage, message, owner_name = (downstream[k] for k in ("stage", "message", "next_owner"))
                        owner = None
                    else:
                        stage, message, owner = "sourcing", "Quotation request created", doc["owner"] or owner
    return {
        "no": no,
        "kind": "request",
        "status": head.status,
        "stage": stage,
        "next_owner": owner_name or people.display(people(owner)),
        "message": message,
        "documents": documents,
        "href": _track(no),
    }


def _track(no: str) -> str:
    return f"#/track/{quote(no, safe='')}"


def request_for_user(db: Session, no: str, uid: int) -> dict[str, Any]:
    return request_next(db, no, track.Reader(db, uid))


def order_next(db: Session, no: str) -> dict[str, Any]:
    head = db.execute(
        text("""
        select p.status, p.buyer, p.version, p.hold_reason, coalesce(s.delegate, s.approver) as approver,
               coalesce(supplier.trade_name, supplier.legal_name) as supplier
        from po p join supplier on supplier.code = p.supplier_code
        left join po_approval_step s on s.po_no = p.no and s.round = p.approval_round and s.status = 'pending'
        where p.no = :no
        """),
        {"no": no},
    ).one()
    stage, owner, message = {
        "submitted": ("approval", head.approver, "Waiting for approval"),
        "draft": ("purchase_order", head.buyer, "Purchase order drafted"),
        "approved": ("dispatch", head.buyer, "Ready to send to the supplier"),
        "sent": ("acknowledgement", None, "Waiting for supplier acknowledgement"),
        "acknowledged": ("receiving", None, "Waiting for goods or services"),
        "part_received": ("receiving", None, "Waiting for the remaining delivery"),
        "received": ("invoice", None, "Delivery received"),
        "closed": ("closed", None, "Order closed"),
        "rejected": ("rejected", None, "Order rejected"),
        "cancelled": ("cancelled", None, "Order cancelled"),
    }.get(head.status, ("purchase_order", head.buyer, "With the buyer"))
    if (
        head.status == "approved"
        and not head.hold_reason
        and no in dispatch.pending_sends(tenant_of(db), [(no, head.version)])
    ):
        owner, message = None, "Sending to supplier"
    people = trace.People(db)
    return {
        "no": no,
        "status": head.status,
        "stage": stage,
        "message": message,
        "next_owner": head.supplier if stage == "acknowledgement" else people.display(people(owner)),
        "documents": [],
        "href": _track(no),
    }


def award_next(db: Session, no: str, contracts: list[str] | None = None) -> dict[str, Any]:
    status, buyer = db.execute(text("select status, buyer from rfq where no = :no"), {"no": no}).one()
    awarded = status == "awarded"
    people = trace.People(db)
    return {
        "no": no,
        "status": status,
        "stage": "contract" if awarded else "sourcing",
        "next_owner": people.display(people(buyer)),
        "message": "Award approved. Draft contracts are with the buyer"
        if awarded
        else "Quotation request is with the buyer",
        "documents": [{"kind": "contract", "no": ref, "href": "#/contracts"} for ref in contracts or []],
        "href": _track(no),
    }


def mine(db: Session, user_id: int, *, limit: int, offset: int) -> list[dict[str, Any]]:
    reader = track.Reader(db, user_id)
    choices = rows(
        db,
        """
        select 'request' as kind, request_no as record, status as decision, acted_at as decided_at,
               request_no as subject, id from approval_step
        where acted_by = :person and acted_at is not null and status in ('approved', 'rejected', 'returned')
        union all
        select 'po', po_no, status, acted_at, po_no, id from po_approval_step
        where acted_by = :person and acted_at is not null and status in ('approved', 'rejected', 'returned')
        union all
        select 'rfq', rfq_no, status, decided_at, rfq_no, id from award_decision
        where decided_by = :uid and decided_at is not null and status in ('approved', 'rejected')
        union all
        select 'material_request', no, status, confirmed_at, mr_no, id from stock_check
        where confirmed_by = :identity and confirmed_at is not null and status in ('confirmed', 'corrected')
        order by decided_at desc, kind, id desc
        """,
        person=org_code_of(db, user_id),
        identity=user(user_id).identity,
        uid=str(user_id),
    )
    visible = []
    for choice in choices:
        kind, subject = choice["kind"], choice["subject"]
        action = {
            "request": "request.approve",
            "po": "po.approve",
            "rfq": "po.approve",
            "material_request": "material.manage",
        }[kind]
        if not reader.has(kind, subject, action) or not reader.can_read(kind, subject):
            continue
        if offset:
            offset -= 1
            continue
        if kind == "request":
            current = request_next(db, subject, reader)
        elif kind == "po":
            current = order_next(db, subject)
        elif kind == "rfq":
            current = award_next(db, subject)
        else:
            current = stock_next(db, subject, reader)
        visible.append({**choice, **current, "link": current["href"]})
        if len(visible) == limit:
            break
    return visible


def stock_next(
    db: Session, mr_no: str, reader: track.Reader, *, request_nos: list[str] | None = None
) -> dict[str, Any]:
    linked = (
        request_nos
        if request_nos is not None
        else db.execute(
            text("""
        select distinct b.request_no from material_request_buy b
        join material_request_line l on l.id = b.mr_line_id where l.mr_no = :no
        order by b.request_no
        """),
            {"no": mr_no},
        )
        .scalars()
        .all()
    )
    destinations = [request_next(db, no, reader) for no in linked]
    for destination in destinations:
        if not reader.can_read("request", destination["no"]):
            destination["href"] = _track(mr_no)
    status = db.execute(text("select status from material_request where no = :no"), {"no": mr_no}).scalar_one()
    return {
        "no": mr_no,
        "status": status,
        "stage": destinations[0]["stage"] if destinations else "stores",
        "message": destinations[0]["message"]
        if destinations
        else ("Materials issued" if status == "issued" else "Stores issue the stock when needed"),
        "next_owner": destinations[0]["next_owner"] if destinations else None,
        "documents": destinations,
        "href": _track(mr_no),
    }
