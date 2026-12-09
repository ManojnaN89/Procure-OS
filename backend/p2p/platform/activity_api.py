"""A read-only view of the work that led to a record and where it stands now."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from p2p.formulas import matching as match_rules
from p2p.formulas.calendar import IST
from p2p.formulas.money import format_inr, format_qty
from p2p.formulas.touchless import PRICE_LIST
from p2p.formulas.words import count
from p2p.invoices import service as invoices
from p2p.invoices import trace
from p2p.invoices.runs import AUTOMATIC as AUTOMATIC_PAYMENT
from p2p.invoices.track import Reader
from p2p.platform import audit, payment_api, permissions, routing, users
from p2p.platform.rows import rows
from p2p.receiving import goods, handoff

router = APIRouter(prefix="/api/activity", tags=["activity"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]


@dataclass(frozen=True)
class Record:
    stage: int
    route: str
    access: tuple[str, ...]
    query: str


# Read only the information needed to name a milestone or a hand-off.
RECORDS = {
    "production_order": Record(1, "plan-tracker?plan=", permissions.PLAN,
        "select status, created_at as at, location_code as location from production_order where order_no = :n"),
    "mrp_run": Record(1, "mrp/", ("mrp.run", "mrp.release"),
        "select status, run_at as at, run_by::text as owner, parameters->>'location' as location from mrp_run where no = :n"),
    "material_request": Record(1, "material-requests/", ("material.manage", "stock.view", "mrp.run"),
        "select status, created_at as at, created_by as owner, location_code as location, "
        "department_code as department from material_request where no = :n"),
    "stock_check": Record(2, "store-check/", ("material.manage", "mrp.run", "mrp.release", "stock.view"),
        "select c.status, c.created_at as at, c.confirmed_at, c.confirmed_by as owner, m.location_code as location, "
        "(select a.action from audit_event a where a.entity = 'stock_check' and a.entity_id = c.no "
        " and a.action in ('stock_check.send_back', 'stock_check.reject', 'stock_check.resend', 'stock_check.supersede') "
        " order by a.id desc limit 1) as decision, "
        "m.department_code as department from stock_check c join material_request m on m.no = c.mr_no where c.no = :n"),
    "request": Record(3, "requisitions/", (*permissions.REQUESTS, "request.approve"),
        "select status, created_at as at, coalesce(nullif(owner_code, ''), requester) as owner from request where no = :n"),
    "rfq": Record(4, "rfqs/", permissions.QUOTATIONS,
        "select status, created_at as at, buyer as owner, delivery_location as location from rfq where no = :n"),
    "po": Record(5, "purchase-orders/", permissions.SCREENS["orders_read"],
        "select p.status, p.created_at as at, p.buyer as owner, p.ship_to_location as location, "
        "coalesce(s.trade_name, s.legal_name) as supplier, "
        "(select a.after->>'status' from audit_event a where a.entity = 'po' and a.entity_id = p.no "
        "and a.action in ('po.supplier_answer', 'po.supplier_answer_reopened', 'po.send', 'po.acknowledge') "
        "order by a.id desc limit 1) as response "
        "from po p left join supplier s on s.code = p.supplier_code where p.no = :n"),
    "goods_receipt": Record(6, "receiving/", permissions.RECEIVING,
        "select status, created_at as at, received_by as owner, inspection_status as inspection, location_code as location "
        "from goods_receipt where no = :n"),
    "service_entry": Record(6, "services?tab=done&entry=", ("request.view_own", *permissions.RECEIVING),
        "select e.status, e.accepted_on as at, e.accepted_by as owner, p.ship_to_location as location "
        "from service_entry e join po p on p.no = e.po_no where e.no = :n"),
    "invoice": Record(7, "invoices/", permissions.INVOICES,
        "select status, created_at as at, entered_by as creator, coalesce(authoriser, entered_by) as owner "
        "from invoice where no = :n"),
    "payment": Record(8, "payments/runs/", permissions.PAYMENTS,
        "select p.status, p.created_at as at, coalesce(p.recorded_by, r.proposed_by) as owner, "
        "p.recorded_at, p.settled_at, p.run_no, r.status as run_status "
        "from payment p join payment_run r on r.no = p.run_no where p.no = :n"),
    "payment_run": Record(8, "payments/runs/", permissions.PAYMENTS,
        "select status, created_at as at, proposed_by as owner from payment_run where no = :n"),
}  # fmt: skip

ALIASES = {"mrp": "mrp_run", "check": "stock_check", "receipt": "goods_receipt"}
# A selected work view only narrows the activity of a role the user actually holds.
VIEW_ROLES = {
    "requester": ("Requester", 3),
    "planner": ("Planner", 1),
    "storekeeper": ("Store", 6),
    "quality": ("Quality", 6),
    "buyer": ("Buyer", 5),
    "plant_head": ("Approver", 3),
    "approver": ("Approver", 3),
    "purchase_manager": ("Approver", 5),
    "director": ("Approver", 5),
    "ap": ("AP", 7),
    "finance": ("Finance", 8),
    "payment_preparer": (users.PAYMENT_PREPARER, 8),
    "admin": ("Admin", 8),
}

# Audit payloads can hold documents, amounts, contact details or internal notes. Return only these actions.
EVENTS = {
    "mrp.run": "Ran MRP",
    "mrp.release": "Released the plan",
    "material_request.create": "Created the material request",
    "material_request.issue": "Issued stock",
    "stock_check.propose": "Sent a stock check to Stores",
    "stock_check.confirm": "Confirmed the stock check",
    "stock_check.correct": "Corrected the stock check",
    "stock_check.reject": "Rejected the stock check",
    "stock_check.send_back": "Sent the stock check back to Planning",
    "stock_check.resend": "Sent the stock check back to Stores",
    "stock_check.supersede": "Replaced the stock check",
    "request.create": "Created the purchase request",
    "request.submit": "Submitted the purchase request",
    "request.approve": "Approved an approval step",
    "request.approved": "Approved the purchase request",
    "request.auto_approve": "Automatically approved the purchase request",
    "request.return": "Returned the purchase request",
    "request.reject": "Rejected the purchase request",
    "request.withdraw": "Withdrew the purchase request",
    "request.cancel": "Cancelled the purchase request",
    "rfq.create": "Created the quotation request",
    "rfq.confirm": "Confirmed the quotation request",
    "rfq.send": "Sent the quotation request",
    "quote.enter": "Recorded a supplier quote",
    "quote.submit": "Submitted a quote",
    "rfq.award": "Awarded the quotation request",
    "rfq.cancel": "Cancelled the quotation request",
    "po.create": "Created the purchase order",
    "po.submit": "Submitted the purchase order",
    "po.approve": "Approved an order approval step",
    "po.approved": "Approved the purchase order",
    "po.auto_approve": "Automatically approved the purchase order",
    "po.reject": "Rejected the purchase order",
    "po.send": "Sent the order to the supplier",
    "po.acknowledge": "Confirmed the order",
    "po.supplier_answer": "Answered the purchase order",
    "po.cancel": "Cancelled the purchase order",
    "grn.post": "Posted the goods receipt",
    "grn.inspect": "Inspected the delivery",
    "grn.reverse": "Reversed the goods receipt",
    "po.supplier_answer_reopened": "Reopened the order for a supplier answer",
    "service.confirm": "Confirmed the service",
    "service.reverse": "Reversed the service confirmation",
    "invoice.enter": "Entered the invoice",
    "invoice.match": "Checked the invoice against its documents",
    "invoice.approve": "Approved the invoice",
    "invoice.cancel": "Cancelled the invoice",
    "payment_run.propose": "Proposed the payment run",
    "payment_run.approve": "Approved the payment run",
    "payment_run.step_approved": "Approved a payment run step",
    "payment_run.file": "Prepared the bank file",
    "payment_run.reject": "Rejected the payment run",
    "payment_run.cancel": "Cancelled the payment run",
    "payment.record": "Recorded the payment",
    "payment.settle": "Settled the payment",
}
CASE_STAGES = {
    "request": 3,
    "approval": 3,
    "sourcing": 4,
    "order": 5,
    "supplier": 5,
    "receipt": 6,
    "invoice": 7,
    "payment": 8,
    "closed": 8,
}
CASE_WORDS = {
    "request": "Sent back to the requester",
    "approval": "Sent for approval",
    "sourcing": "Sent to Purchasing",
    "order": "Sent for ordering",
    "supplier": "Sent to the supplier",
    "receipt": "Sent to Stores",
    "invoice": "Sent to Accounts",
    "payment": "Sent to Finance",
    "closed": "Closed the case",
}


def _role(db: Session, ctx: routing.TenantContext, selected: str | None) -> tuple[str, int]:
    roles = {r["role"] for r in rows(db, "select role from user_role where user_id = :u", u=ctx.user_id)}
    if users.PAYMENT_PREPARER in roles:
        roles.add("Finance")
    if selected in VIEW_ROLES:
        role, stage = VIEW_ROLES[selected]
        if role in roles and (
            stage != 5 or role != "Approver" or permissions.can_anywhere(db, ctx.user_id, "po.approve")
        ):
            return selected, stage
    primary = ctx.role.split(",", 1)[0].strip()
    for key, (role, stage) in VIEW_ROLES.items():
        if role in roles and primary == role and key not in {"plant_head", "purchase_manager", "director"}:
            return key, stage
    return max(
        (
            (key, stage)
            for key, (role, stage) in VIEW_ROLES.items()
            if role in roles and key not in {"plant_head", "purchase_manager", "director"}
        ),
        key=lambda entry: entry[1],
        default=("", 3),
    )


def _record(db: Session, kind: str, ref: str) -> dict[str, Any] | None:
    found = rows(db, RECORDS[kind].query, n=ref)
    return {"kind": kind, "id": ref, **found[0]} if found else None


def _can_read(reader: Reader, ctx: routing.TenantContext, row: dict[str, Any]) -> bool:
    kind, ref = row["kind"], row["id"]
    if (None, None) in reader.grants.get(permissions.AUDIT, ()):
        return True
    if kind not in {"mrp_run", "stock_check"} and reader.can_read(kind, ref):
        return True
    if kind == "request" and reader.person and row.get("owner") == reader.person:
        return reader.has(kind, ref, "request.view_own", "request.create")
    if kind == "material_request":
        return reader.has(kind, ref, "stock.view")
    if kind == "invoice":
        return invoices.can_read(reader.db, ctx.user_id, ref)
    if kind == "payment_run":
        try:
            payment_api._may_read(reader.db, ctx, ref)  # noqa: SLF001 - same access as the payment run
        except HTTPException:
            return False
        return True
    if kind == "service_entry" and reader.person and row.get("owner") in {reader.person, f"user:{ctx.user_id}"}:
        return reader.has(kind, ref, "request.view_own")
    if kind in {"mrp_run", "stock_check"}:
        return any(
            (location is None or location == row.get("location"))
            and (department is None or department == row.get("department"))
            for action in RECORDS[kind].access
            for location, department in reader.grants.get(action, ())
        )
    return False


# Traverse predecessors and successors separately. A shared RFQ, PO or payment run never
# leads sideways into another request's audits.
LINKS_SQL = """
    with recursive edges(parent_kind, parent, child_kind, child) as not materialized (
        select 'production_order', pegged_order_no, 'mrp_run', r.no
        from mrp_line l join mrp_run r on r.id = l.run_id where pegged_order_no is not null
        union all select 'production_order', p.order_no, 'material_request', m.no
        from material_request m join production_order p on p.id = m.production_order_id
        union all select 'mrp_run', r.no, 'material_request', l.mr_no
        from material_request_line l join material_requirement q on q.id = l.requirement_id
        join mrp_run r on r.id = q.mrp_run_id
        union all select 'material_request', mr_no, 'stock_check', no from stock_check
        union all select 'stock_check', a.entity_id, 'stock_check', a.after->>'replacement'
        from audit_event a where a.entity = 'stock_check' and a.action = 'stock_check.supersede'
            and a.after->>'replacement' is not null
        union all select 'material_request', l.mr_no, 'request', b.request_no
        from material_request_buy b join material_request_line l on l.id = b.mr_line_id
        union all select 'material_request', m.no, 'request', r.no from request r
        join material_request m on m.no = r.source_ref
        union all select 'stock_check', a.after->>'check', 'request', n.ref
        from audit_event a cross join lateral jsonb_array_elements_text(
            case when jsonb_typeof(a.after->'requests') = 'array' then a.after->'requests'
                 when jsonb_typeof(a.after->'created_requests') = 'array' then a.after->'created_requests'
                 else '[]'::jsonb end
        ) n(ref)
        where a.entity = 'material_request' and a.action = 'stock_check.confirm' and a.after->>'check' is not null
        union all select 'request', request_no, 'rfq', no from rfq where request_no is not null
        union all select 'request', request_no, 'rfq', rfq_no from rfq_line where request_no is not null
        union all select 'rfq', rfq_no, 'po', no from po where rfq_no is not null
        union all select 'request', request_no, 'po', no from po where request_no is not null
        union all select 'request', request_no, 'po', po_no from po_line where request_no is not null
        union all select 'request', request_no, 'po', po_no from po_line_source where status <> 'cancelled'
        union all select 'po', po_no, 'goods_receipt', no from goods_receipt
        union all select 'po', po_no, 'service_entry', no from service_entry
        union all select 'po', po_no, 'invoice', invoice_no from invoice_line where po_no is not null
        union all select 'goods_receipt', l.gr_no, 'invoice', i.invoice_no from gr_line l
        join invoice_line i on i.po_no = l.po_no and i.po_line_no = l.po_line_no
        union all select 'service_entry', e.no, 'invoice', i.invoice_no from service_entry e
        join invoice_line i on i.po_no = e.po_no and i.po_line_no = e.po_line_no
        union all select 'invoice', invoice_no, 'payment', payment_no from payment_allocation
        union all select 'po', po_no, 'payment', no from payment where po_no is not null
        union all select 'payment', no, 'payment_run', run_no from payment
    ), incoming(kind, ref) as (
        select cast(:kind as text), cast(:ref as text)
        union
        select e.parent_kind, e.parent from incoming i join edges e on (e.child_kind, e.child) = (i.kind, i.ref)
    ), outgoing(kind, ref) as (
        select cast(:kind as text), cast(:ref as text)
        union
        select e.child_kind, e.child from outgoing o join edges e on (e.parent_kind, e.parent) = (o.kind, o.ref)
        where (e.parent_kind, e.child_kind) <> ('rfq', 'po') or :kind = 'rfq'
    )
    select i.kind, i.ref, false as downstream, false as has_next from incoming i
    where (i.kind, i.ref) <> (:kind, :ref)
    union all
    select o.kind, o.ref, true, exists (
        select 1 from edges e join outgoing n on (e.child_kind, e.child) = (n.kind, n.ref)
        where (e.parent_kind, e.parent) = (o.kind, o.ref)
    ) from outgoing o
    order by kind, ref
"""


AUDIT_SQL = """
    with refs as (
        select * from unnest(cast(:kinds as text[]), cast(:ids as text[])) as r(kind, ref)
    ), activity as (
        select a.id, a.at, a.action, case when creator.code is not null then 'user' else a.actor_type end as actor_type,
            coalesce(creator.code, a.actor_id) as actor_id, a.after->>'status' as status, r.kind, r.ref
        from refs r join audit_event a on a.entity = r.kind and a.entity_id = r.ref
        left join org_user creator on a.actor_type = 'agent' and a.actor_id = 'intake' and creator.code = case
            when a.action = 'request.create' and a.after->>'channel' = 'form' then a.after->>'on_behalf_of'
            when a.action = 'material_request.create' and a.after->>'from' like '% by form on %' then a.after->>'requester'
        end
        where a.action = any(:actions) and a.action not in ('stock_check.confirm', 'stock_check.propose')
        union all
        select a.id, a.at, a.action, a.actor_type, a.actor_id, null, r.kind, r.ref
        from refs r join audit_event a on a.entity = 'material_request' and a.after->>'check' = r.ref
        where r.kind = 'stock_check' and a.action in ('stock_check.confirm', 'stock_check.propose')
        union all
        select a.id, a.at, a.action, a.actor_type, a.actor_id, null, r.kind, r.ref
        from refs r join quote q on r.kind = 'rfq' and q.rfq_no = r.ref
        join audit_event a on a.entity = 'quote' and a.entity_id = q.no
        where a.action = any(:actions)
        union all
        select e.id, e.at, 'case.' || e.to_state, e.actor_type, e.actor_id, null, r.kind, r.ref
        from refs r join purchase_case c on c.ref = r.ref
        join case_event e on e.case_id = c.id
        where e.from_state is not null and e.from_state <> e.to_state
    )
    select a.*, coalesce(u.display_name, o.name) as person_name,
        coalesce(s.trade_name, s.legal_name) as supplier_name
    from activity a
    left join user_profile u on a.actor_type = 'user' and u.user_id::text = replace(a.actor_id, 'user:', '')
    left join org_user o on a.actor_type = 'user' and o.code = a.actor_id
    left join supplier s on a.actor_type = 'service' and a.actor_id = 'supplier-link:' || s.code
    order by a.at, a.id, a.kind, a.ref
"""

APPROVAL_OWNER = {
    "request": "select coalesce(s.delegate, s.approver) as owner from approval_step s join request r on r.no = s.request_no "
    "where r.no = :n and s.round = r.approval_round and s.status = 'pending' order by s.step limit 1",
    "po": "select coalesce(s.delegate, s.approver) as owner from po_approval_step s join po p on p.no = s.po_no "
    "where p.no = :n and s.round = p.approval_round and s.status = 'pending' order by s.step limit 1",
    "payment_run": "select coalesce(delegate, approver) as owner from payment_run_approval "
    "where run_no = :n and approved_at is null order by step limit 1",
    "invoice": "select coalesce(delegate, approver) as owner from invoice_approval_step "
    "where invoice_no = :n and status = 'pending' order by step limit 1",
}


def _href(row: dict[str, Any]) -> str:
    return "#/" + RECORDS[row["kind"]].route + quote(str(row.get("run_no") or row["id"]), safe="")


def _steps(
    db: Session,
    ctx: routing.TenantContext,
    visible: list[dict[str, Any]],
    view: str,
    cutoff: int,
    people: trace.People,
    me: str | None,
) -> list[dict[str, Any]]:
    if not visible:
        return []
    kinds, ids = zip(*((r["kind"], r["id"]) for r in visible), strict=True)
    events = rows(db, AUDIT_SQL, kinds=list(kinds), ids=list(ids), actions=list(EVENTS))
    by_key = {(r["kind"], r["id"]): r for r in visible}
    result = []
    recorded: set[tuple[str, str]] = set()
    for event in events:
        key = event["kind"], event["ref"]
        action = event["action"]
        state = action.removeprefix("case.")
        if action.startswith("case.") and (state not in CASE_WORDS or CASE_STAGES[state] > cutoff):
            continue
        if view == "requester" and action in {
            "request.approve",
            "request.approved",
            "request.auto_approve",
            "case.approval",
        }:
            continue
        mine = event["actor_type"] == "user" and event["actor_id"].removeprefix("user:") in {str(ctx.user_id), me}
        label = CASE_WORDS[state] if action.startswith("case.") else EVENTS[action]
        if action == "po.supplier_answer":
            label = {
                "declined": "Declined the order",
                "accepted": "Accepted the order",
                "to_buyer": "Asked Purchasing for a change",
                "to_purchase_manager": "Asked for an order change",
                "commitment_recorded": "Confirmed the delivery",
            }.get(event["status"], label)
        recorded.add(key)
        result.append(
            {
                "id": event["ref"],
                "at": event["at"],
                "action": label,
                "who": event["supplier_name"] or audit._activity_actor(event),
                "mine": mine,
                "href": _href(by_key[key]),
            }
        )  # noqa: SLF001
    created = {
        "production_order": "Received the production plan",
        "mrp_run": "Ran MRP",
        "material_request": "Created the material request",
        "stock_check": "Created the stock check",
        "request": "Created the purchase request",
        "rfq": "Created the quotation request",
        "po": "Created the purchase order",
        "goods_receipt": "Received the goods",
        "service_entry": "Recorded the service",
        "invoice": "Entered the invoice",
        "payment": "Recorded the payment",
        "payment_run": "Prepared the payment run",
    }
    for record in visible:
        if (record["kind"], record["id"]) not in recorded:
            kind = record["kind"]
            owner = people(record.get("creator") if kind == "invoice" else record.get("owner"))
            who = people.display(owner)
            if kind in {"invoice", "payment", "payment_run"} and not who:
                automatic = (
                    not owner
                    or owner == AUTOMATIC_PAYMENT.id
                    or owner.split(":", 1)[0] in {"system", "service", "policy", "rule", "agent"}
                )
                who = "System" if automatic else "Former user"
            payment_pending = kind == "payment" and not (record["recorded_at"] or record["settled_at"])
            result.append(
                {
                    "id": record["id"],
                    "at": record["at"],
                    "action": "Prepared the payment" if payment_pending else created[kind],
                    "who": who,
                    "mine": False,
                    "href": _href(record),
                }
            )
    return result


def _stock_origins(documents: list[dict[str, Any]], events: list[dict[str, Any]], people: trace.People) -> None:
    """A confirmed check's hand-off is part of a purchase request's origin."""
    refs = {event["id"] for event in events}
    for doc in documents:
        if doc["kind"] != "stock_check" or doc["readable"] or doc["downstream"] or not doc["confirmed_at"]:
            continue
        if doc["id"] not in refs:
            events.append(
                {
                    "id": doc["id"],
                    "at": doc["confirmed_at"],
                    "action": "Confirmed the stock check",
                    "who": people.display(people(doc["owner"])),
                    "mine": False,
                    "href": None,
                }
            )


ACTIVITY_READ = permissions.require_any(
    *dict.fromkeys(
        (
            permissions.AUDIT,
            "decision_records.view",
            *(action for record in RECORDS.values() for action in record.access),
        )
    ),
    what="see record activity",
)


DECISION_ACTIONS = {
    **EVENTS,
    "mrp.release.guard": "Checked the MRP run for automatic release",
    "po.touchless_check": "Checked whether the order could be issued automatically",
    "po.touchless_failed": "Automatic order issue stopped",
    "po.touchless_lost": "The order needs a person after it changed",
    "po.promised_date_change": "Updated the supplier’s delivery date",
    "po.commitment": "Recorded the supplier’s commitment",
    "po.supplier_amendment": "Updated the order after a supplier change",
    "po.change_referred": "Sent the supplier’s price rise for approval",
    "invoice.release_block": "Released the invoice block",
    "invoice.variance_band": "Checked the invoice price variance band",
    "invoice.variance_accepted": "Accepted the price variance",
    "invoice.supplier_asked": "Asked for a corrected invoice or credit note",
    "po.amendment_proposed": "Sent an order amendment for approval",
    "po.revise": "Revised the purchase order",
    "stock_check.correct": "Applied corrections to the stock check",
    "material_request.check": "Checked the material request against stock",
    "material_request.release": "Released reserved stock",
    "rfq.send": "Queued the quotation request",
    "rfq.no_response": "Closed short of quotes",
    "payment_run.item_removed": "Left an item out of the payment run",
    "payment_run.lapse": "Cancelled the expired payment run",
    "quote_draft.create": "Prepared a supplier reply for review",
}
HANDOFF_AUDITS = {
    "invoice.match",
    "invoice.release_block",
    "invoice.variance_band",
    "invoice.variance_accepted",
    "invoice.supplier_asked",
    "po.amendment_proposed",
    "po.revise",
    "po.supplier_answer",
    "po.change_referred",
    "po.touchless_lost",
    "request.return",
    "stock_check.send_back",
    "stock_check.propose",
    "stock_check.confirm",
    "stock_check.reject",
    "stock_check.resend",
}
POLICY_ACTIONS = {
    "mrp.run": "Run MRP",
    "stock_check.confirm": "Confirm the stock check",
    "request.create": "Create purchase request",
    "request.approve": "Approve purchase request",
    "source.route": "Choose buying route",
    "rfq.send": "Send quotation request",
    "quote.read": "Read quotation",
    "rfq.award": "Award quotation",
    "po.draft": "Draft purchase order",
    "po.issue": "Issue purchase order",
    "po.send": "Send purchase order",
    "supplier.change": "Apply supplier change",
    "supplier.remind": "Remind supplier",
    "delivery.remind": "Follow up delivery",
    "receipt.reconcile": "Reconcile the receipt",
}
OUTCOMES = {
    "request": ("request.approve",),
    "rfq": ("rfq.send", "rfq.award"),
    "quote": ("quote.read",),
    "po": ("po.issue", "supplier.change", "supplier.remind"),
    "stock_check": ("stock_check.confirm",),
}
PROPOSAL_LINKS = {
    "request": "p.action in ('sourcing.agree_direct', 'sourcing.loosen_route') and p.payload->>'request_no' = :n",
    "rfq": "p.action in ('rfq.send', 'rfq.award_approve') and p.payload->>'rfq_no' = :n",
    "po": """p.id in (select hold_proposal_id from po where no = :n
                     union select proposal_id from po_change where po_no = :n)
              or (p.action = 'po.short_close' and p.payload->>'po_no' = :n)
              or (p.action = 'po.invoice_price' and p.payload->>'po' = :n)""",
    "invoice": "p.action in ('invoice.release_block', 'po.invoice_price') and p.payload->>'invoice' = :n",
    "goods_receipt": """p.id in (select proposal_id from receipt_excess where gr_no = :n
                               union select reversal_proposal_id from goods_receipt where no = :n)""",
    "payment_run": "p.action = 'payment_run.approve' and p.payload->>'run_no' = :n",
}
MATCH_REASONS = {
    match_rules.PRICE: "Price above tolerance",
    match_rules.QTY: "Quantity above tolerance",
    match_rules.SERVICE: "Service confirmation missing",
    match_rules.GST: "GST differs",
    match_rules.TAX: "The supplier cannot charge GST",
    match_rules.TAX_HEAD: "GST type differs",
    match_rules.ARITH: "Invoice amounts do not add up",
    match_rules.GSTIN: "GSTIN differs",
    match_rules.GSTIN_MISSING: "GSTIN missing",
    match_rules.IRN: "E-invoice reference missing",
}
TASK_LINKS = {
    "request": ("sourcing_agreement", "forward_buy", "approval"),
    "stock_check": ("stock_check", "stock_check_discrepancy"),
    "material_request": ("demand_change", "late_supply", "supply_risk"),
    "rfq": ("rfq_no_response", "quote_sender_check", "quote_expired", "award_approval", "rfq_send"),
    "po": (
        "order",
        "po_ack_overdue",
        "supplier_ack_confirm",
        "supplier_price_change",
        "supplier_change",
        "po_short_close",
    ),
    "goods_receipt": ("inspection", "receipt_excess"),
    "invoice": ("invoice", "invoice_authorise", "invoice_approve", "invoice_sender_check", "invoice_price_variance"),
    "payment_run": ("payment_run",),
}
AUDIT_PO_VERSION = {
    "po.create",
    "po.approved",
    "po.send",
    "po.acknowledge",
    "po.supplier_answer",
    "po.supplier_amendment",
    "po.promised_date_change",
    "po.commitment",
    "po.touchless_lost",
    "po.revise",
}


def _rule(code: Any, version: Any = None) -> str:
    return " ".join(part for part in (str(code or ""), f"v{version}" if version is not None else "") if part)


POLICY_RULE_NAMES = {
    "budget": "Budget",
    "contract": "Contract",
    "price": "Price",
    "quotes": "Quotation",
    "rules": "Company rule",
}


def _policy_rule_label(kind: Any, version: Any) -> str:
    name = POLICY_RULE_NAMES.get(str(kind), "Rule")
    # a quotation rule names where its minimum came from ("category RAW"), not a version number
    if kind == "quotes" and not str(version).isdigit():
        return _rule(f"{name} ({version})")
    return _rule(name, version)


def _quantity(value: Any) -> str:
    number, dot, fraction = format_qty(value).partition(".")
    sign = "-" if number.startswith("-") else ""
    whole = number.removeprefix("-")
    head, tail = whole[:-3], whole[-3:]
    groups = [head[:1]] if len(head) % 2 else []
    groups.extend(head[i : i + 2] for i in range(len(head) % 2, len(head), 2))
    return sign + ",".join([*groups, tail]) + dot + fraction


def _audit_decisions(db: Session, kind: str, no: str) -> list[dict[str, Any]]:
    return rows(
        db,
        """
        select a.at, a.action, a.reason, coalesce(a.rule_version, a.after->>'rule') as rule,
               a.after->'checks' as checks, a.after->>'status' as status,
               a.after->>'check' as check_no, a.after->>'trigger' as trigger, a.after->>'touchless' as touchless,
               coalesce(a.after->>'po_version', case when a.action = any(:versioned) then a.after->>'version' end,
                   c.po_version::text) as version,
               coalesce(a.after->>'approver', a.after->>'to') as owner,
               coalesce(a.after->'set_aside', a.after->'reserved_now') as set_aside,
               a.after->'short' as short, a.after->>'purchase_request' as request_no,
               case when a.action = 'payment_run.item_removed' then a.after->>'reason' end as item_reason,
               a.after->>'band' as band
        from audit_event a
        left join po_change c on :kind = 'po' and a.action = 'po.change_referred'
             and c.po_no = :n and c.id::text = a.after->>'change'
        where ((a.entity = :kind and a.entity_id = :n)
            or (:kind = 'stock_check' and a.entity = 'material_request' and a.after->>'check' = :n))
          and a.action = any(:actions)
          and (a.actor_type in ('rule', 'agent', 'service') or a.action = any(:handoffs))
        order by a.id
        """,
        kind=kind,
        n=no,
        actions=list(DECISION_ACTIONS),
        handoffs=list(HANDOFF_AUDITS),
        versioned=list(AUDIT_PO_VERSION),
    )


def _policy_decisions(db: Session, kind: str, no: str) -> list[dict[str, Any]]:
    return rows(
        db,
        """
        select l.occurred_at as at, l.action, l.decision, l.phase,
               case when l.phase in ('queued', 'committed', 'sent')
                    then coalesce(nullif(d.reason_text, ''), l.reason_text) else l.reason_text end as reason,
               l.policy_revision, l.assignee_id as owner, l.next_action->>'label' as next_action,
               l.subject_version as version, coalesce(d.checks, l.checks) as checks,
               coalesce(d.related_rule_versions, l.related_rule_versions) as rules, t.assignee as current_owner
        from autopilot_log l
        left join autopilot_log d on d.phase = 'decision' and d.case_key = l.case_key and d.action = l.action
             and (d.id::text = l.evidence->>'decision_log_id' or l.attempt_key = 'phase:' || d.id::text || ':' || l.phase)
        left join task t on t.id = l.task_id and t.status in ('open', 'overdue')
        where l.subject_type = :kind and l.subject_ref = :n
        order by l.id
        """,
        kind=kind,
        n=no,
    )


def _approval_decisions(db: Session, kind: str, no: str) -> list[dict[str, Any]]:
    if kind == "request":
        return rows(
            db,
            """
            select coalesce(s.opened_at, t.created_at, v.made_at, r.submitted_at, s.acted_at) as at,
                   s.step, s.approver, s.delegate, s.role, s.status, s.route_reason as reason,
                   s.rule_code, s.rule_version, a.min_value, a.max_value,
                   coalesce(v.total_value, case when r.approval_round = s.round then r.total_value end) as value
            from approval_step s join request r on r.no = s.request_no
            left join approval_rule a on a.id = s.rule_id
            left join task t on t.id = s.task_id
            left join request_version v on v.request_no = s.request_no and v.version = s.request_version
            where s.request_no = :n and s.status <> 'waiting' order by s.round, s.step
        """,
            n=no,
        )
    if kind == "po":
        return rows(
            db,
            """
            with submissions as (
                select at, rule_version, row_number() over (order by id) as round
                from audit_event where entity = 'po' and entity_id = :n and action in ('po.submit', 'po.auto_approve')
            )
            select coalesce(t.created_at, a.at, v.made_at) as at, s.step, s.approver, s.delegate, s.role, s.status,
                   s.version, case when s.round = p.approval_round then p.decision_reason end as reason,
                   a.rule_version as rule_code, v.snapshot->>'total' as value
            from po_approval_step s join po p on p.no = s.po_no
            left join po_version v on v.po_no = s.po_no and v.version = s.version
            left join submissions a on a.round = s.round
            left join task t on t.id = s.task_id
            where s.po_no = :n and s.status <> 'waiting' order by s.round, s.step
        """,
            n=no,
        )
    if kind == "invoice":
        return rows(
            db,
            """
            select coalesce(t.created_at, i.authorised_at, i.created_at) as at,
                   s.step, s.approver, s.delegate, s.role, s.status, s.rule_code, s.rule_version,
                   a.min_value, a.max_value, i.total as value
            from invoice_approval_step s join invoice i on i.no = s.invoice_no
            left join approval_rule a on a.id = s.rule_id left join task t on t.id = s.task_id
            where s.invoice_no = :n and s.status <> 'waiting' order by s.step
        """,
            n=no,
        )
    if kind == "payment_run":
        return rows(
            db,
            """
            select coalesce(lag(s.approved_at) over (order by s.step), r.created_at) as at,
                   s.step, s.approver, s.delegate, s.role, r.rule_code, r.rule_version,
                   r.total as value,
                   case when s.approved_at is not null then 'approved'
                        when row_number() over (partition by (s.approved_at is null) order by s.step) = 1
                        then 'pending' else 'waiting' end as status
            from payment_run_approval s join payment_run r on r.no = s.run_no where s.run_no = :n order by s.step
        """,
            n=no,
        )
    return []


def _checks(items: Any) -> str:
    """Only display phrases the decision recorded for display."""
    facts = []
    for item in items or []:
        if not isinstance(item, dict) or not isinstance(item.get("detail"), str) or item.get("status") == "skip":
            continue
        detail = item["detail"]
        evidence = item.get("evidence") or {}
        if item.get("code") in {"over_limit_po", "over_limit_request"}:
            amount, limit = _stored_number(evidence.get("taxable")), _stored_number(evidence.get("limit"))
            if amount is not None and limit is not None:
                detail += f" ({format_inr(amount)} before GST · limit {format_inr(limit)})"
        if item.get("code") == "price_jump" and (limit_pct := _stored_number(evidence.get("limit_pct"))) is not None:
            detail += f" ({_quantity(limit_pct)}% limit)"
        if detail:
            facts.append(detail)
    return " · ".join(dict.fromkeys(facts))


def _stored_number(value: Any) -> Decimal | None:
    if not isinstance(value, (Decimal, int, str)) or isinstance(value, bool):
        return None
    try:
        number = Decimal(value)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


class DecisionTrail:
    def __init__(self, db: Session, reader: Reader, kind: str, no: str) -> None:
        self.db = db
        self.people = trace.People(db)
        self.me = {str(reader.user_id), reader.person} - {None}
        self.kind, self.no = kind, no
        self.steps: list[dict[str, Any]] = []
        self._seen: set[tuple[Any, ...]] = set()

    def add(
        self,
        at: Any,
        action: str,
        *,
        reason: Any = None,
        rule: str = "",
        checked: str = "",
        owner: Any = None,
        team: str = "",
        version: Any = None,
        source: str = "",
    ) -> None:
        reason = str(reason or "").strip()
        owner_id = str(owner or "").removeprefix("user:")
        mine = owner_id in self.me
        who = self.people.display(self.people(owner)) or team
        key = (at, action, reason, rule, checked, who, version)
        if key in self._seen:
            return
        self._seen.add(key)
        self.steps.append(
            dict(
                at=at,
                action=action,
                checked=checked,
                reason=reason,
                rule=rule,
                who=who,
                mine=mine,
                version=str(version) if version is not None else None,
                source=source,
            )
        )

    def journal(self, audits: list[dict[str, Any]]) -> dict[str, Any] | None:
        policy = _policy_decisions(self.db, self.kind, self.no)
        equivalents = {(a["action"], a["at"]) for a in audits}
        current = None
        for row in policy:
            verb = POLICY_ACTIONS.get(
                row["action"], DECISION_ACTIONS.get(row["action"], row["action"].replace(".", " "))
            )
            phase = row["phase"]
            if phase != "decision":
                action = f"{verb} · {phase.replace('_', ' ')}"
            elif row["decision"] == "stop":
                action = row["next_action"] or f"{verb} stopped"
            else:
                action = f"{verb} · " + {"allow": "allowed", "trial": "trial check"}.get(row["decision"], "checked")
            labels = [_rule("Autopilot policy", row["policy_revision"])]
            for rule in row["rules"] or []:
                if isinstance(rule, dict) and rule.get("version") is not None:
                    labels.append(_policy_rule_label(rule.get("type"), rule["version"]))
            self.add(
                row["at"],
                action,
                reason=row["reason"],
                rule=" · ".join(dict.fromkeys(labels)),
                checked=_checks(row["checks"]),
                owner=row["owner"],
                version=row["version"],
                source="autopilot",
            )
            if row["decision"] == "stop" and row["current_owner"]:
                current = {"who": self.people.display(self.people(row["current_owner"])), "action": action}
        for row in rows(
            self.db,
            """
            select o.at, o.auto, o.decision_type, r.summary, r.decision_note
            from autonomy_outcome o left join recommendation r on r.id = o.recommendation_id
            where o.decision_type = any(:actions) and (o.ref = :n
                or (:kind = 'po' and o.decision_type = 'supplier.change' and o.ref = 'po:' || :n)
                or (:kind = 'po' and o.decision_type = 'supplier.remind'
                    and starts_with(o.ref, :n || ':')))
            order by o.id
        """,
            n=self.no,
            kind=self.kind,
            actions=list(OUTCOMES.get(self.kind, ())),
        ):
            action = row["decision_type"]
            if (action, row["at"]) in equivalents or (
                action == "po.issue" and ("po.touchless_check", row["at"]) in equivalents
            ):
                continue
            verb = POLICY_ACTIONS.get(action, "Confirm the stock check")
            self.add(
                row["at"],
                f"{verb} · " + ("automatic" if row["auto"] else "sent for review"),
                checked=row["summary"] or "",
                reason=row["decision_note"],
                source="autonomy",
            )
        return current

    def approvals(self) -> None:
        for row in _approval_decisions(self.db, self.kind, self.no):
            if row["status"] == "waiting":
                continue
            facts = []
            for key, label in (("value", ""), ("min_value", "from "), ("max_value", "up to ")):
                if row.get(key) is not None:
                    facts.append(label + format_inr(row[key]))
            self.add(
                row["at"],
                f"Sent for approval · step {row['step']}",
                checked=" · ".join(facts),
                reason=row.get("reason"),
                rule=_rule(row["rule_code"], row.get("rule_version")),
                owner=row["delegate"] or row["approver"],
                team=row["role"],
                version=row.get("version"),
                source="approval",
            )

    def audit(self, audits: list[dict[str, Any]], current_team: str, current_owner: Any) -> dict[str, Any] | None:
        match = next((row for row in reversed(audits) if row["action"] == "invoice.match"), None)
        current = None
        invoice = (
            rows(self.db, "select status, block_reason, due_date from invoice where no = :n", n=self.no)[0]
            if match
            else {}
        )
        for row in audits:
            action = DECISION_ACTIONS[row["action"]]
            reason, checked, team = row["reason"] or row["item_reason"], _checks(row["checks"]), ""
            owner = row["owner"]
            if row["action"] == "invoice.match":
                if row["status"] == "approved":
                    action = "Match passed · approved for payment"
                    if row is match and invoice["due_date"]:
                        action += f" · due {invoice['due_date']:%d %b %Y}"
                elif row["status"] == "blocked":
                    action = "Held the invoice for review"
                    if row is match and invoice["status"] == "blocked":
                        reason = reason or invoice["block_reason"]
            if row["action"] == "po.touchless_check":
                action = {"true": "Eligible for automatic issue", "false": "Needs a person before issue"}.get(
                    row["touchless"], action
                )
                team = "Purchasing" if row["touchless"] == "false" else ""
            if row["action"] == "stock_check.propose":
                team = "Stores"
                reason = reason or {
                    "change": "Demand changed",
                    "event": "Stock changed",
                    "import": "ERP import",
                    "job": "Morning run",
                    "schedule": "Scheduled run",
                }.get(row["trigger"])
                if self.kind == "stock_check" and current_team == team:
                    owner = current_owner
            if row["action"] in {"stock_check.confirm", "material_request.check"}:
                checked = " · ".join(
                    [
                        f"{item} {_quantity(qty)} {label}"
                        for key, label in (("set_aside", "set aside"), ("short", "short"))
                        for item, qty in (row[key] or {}).items()
                    ]
                )
                if row["request_no"]:
                    action += f" · created {row['request_no']}"
            if row["action"] in {"stock_check.reject", "stock_check.send_back"}:
                team = "Planning"
            if row["action"] == "po.supplier_answer":
                action = {
                    "to_buyer": "Sent the supplier’s change to the Buyer",
                    "to_purchase_manager": "Sent the supplier’s change for approval",
                    "declined": "Sent the declined order back to Purchasing",
                    "accepted": "Accepted the supplier’s answer",
                }.get(row["status"], action)
            if row["action"] == "invoice.variance_band":
                action, team = {
                    "buyer": ("Routed the price variance for a decision", "Buyer"),
                    "people": ("Routed the price variance for a decision", "Approver"),
                    "amend": ("Held the invoice for an order amendment or supplier correction", "Purchasing"),
                }.get(row["band"], (action, team))
                if team and match and row["at"] == match["at"] and invoice["status"] == "blocked":
                    current = {"who": team, "action": "Review the invoice price variance"}
            if row["action"] == "invoice.supplier_asked":
                team = "Supplier"
                if invoice.get("status") == "blocked" and reason and reason == invoice["block_reason"]:
                    current = {"who": team, "action": "Send a corrected invoice or credit note"}
            if row["action"] == "request.return":
                team = "Requester"
                owner = current_owner if current_team == team else None
            self.add(
                row["at"],
                action,
                checked=checked,
                reason=reason,
                rule=row["rule"] or "",
                owner=owner,
                team=team,
                version=row["version"],
                source="audit",
            )
        return current

    def stock(self) -> None:
        for row in rows(
            self.db,
            """
            select c.no, c.created_at, c.status, c.rule_version, l.*, coalesce(p.name, l.location_code) as place
            from stock_check c join stock_check_line l on l.check_id = c.id
            left join location p on p.code = l.location_code
            where (:kind = 'stock_check' and c.no = :n) or (:kind = 'material_request' and c.mr_no = :n)
            order by c.id, l.id
        """,
            kind=self.kind,
            n=self.no,
        ):
            unit = row["uom"]
            facts = [f"{row['no']} · {row['item_code']} at {row['place']}"]
            for key, label in (
                ("usable", "usable"),
                ("need_qty", "needed"),
                ("quarantine", "in quarantine"),
                ("blocked", "blocked"),
                ("reserved_qty", "already set aside"),
                ("safety", "safety stock"),
                ("from_incoming", "covered by incoming supply"),
            ):
                facts.append(f"{_quantity(row[key])} {unit} {label}")
            self.add(
                row["created_at"],
                f"Plan {_quantity(row['from_stock'])} {unit} from stock, {_quantity(row['uncovered'])} {unit} to buy",
                checked=" · ".join(facts),
                reason=row["excluded_reason"],
                rule=row["rule_version"] or "Stock check",
                source="stock",
            )

    def sourcing(self) -> None:
        for row in rows(
            self.db,
            """
            select d.* from sourcing_decision d
            where (:kind = 'request' and d.request_no = :n) or (:kind = 'rfq' and d.rfq_no = :n)
               or (:kind = 'po' and d.method <> 'rfq' and exists (
                   select 1 from po_line_source s where s.po_no = :n and s.request_no = d.request_no
                       and s.request_line_no = d.line_no and s.source_ref = case
                           when d.method = 'contract' then coalesce(d.contract_code, :price_list) else d.route end
               ))
            order by d.id
        """,
            kind=self.kind,
            n=self.no,
            price_list=PRICE_LIST,
        ):
            facts = [f"Buying route for line {row['line_no']}"]
            if row["contract_code"]:
                facts.append(f"contract {row['contract_code']}")
            if row["price"] is not None:
                facts.append(f"{format_inr(row['price'])}/{row['uom']}")
            if row["line_value"] is not None:
                facts.append(f"{format_inr(row['line_value'])} line value")
            if row["min_quotes"]:
                facts.append(f"asks for {count(row['min_quotes'], 'quote')}")
            action = {
                "contract": "Buy on contract without an RFQ",
                "rfq": "Request quotations",
                "manual": "Purchasing reviews the line",
                "direct": "Buy directly",
            }.get(row["method"], "Selected the buying route")
            if row["needs_agreement"]:
                action = "Seek agreement to buy directly"
            self.add(
                row["decided_at"],
                action,
                checked=" · ".join(facts),
                reason=row["reason"] or _checks(row["checks"]),
                rule=row["route_rule"] or "Buying route",
                team="Purchasing" if row["method"] == "manual" or row["needs_agreement"] else "",
                source="sourcing",
            )

    def matches(self) -> None:
        for row in rows(
            self.db,
            """
            select m.*, l.qty, l.unit_price, l.uom
            from match_result m left join invoice_line l on l.invoice_no = m.invoice_no and l.line_no = m.invoice_line_no
            where m.invoice_no = :n order by m.id
        """,
            n=self.no,
        ):
            facts = [
                f"Three-way match · line {row['invoice_line_no']}" if row["invoice_line_no"] else "Invoice header check"
            ]
            unit = row["uom"] or "units"
            if row["qty"] is not None:
                facts.append(f"{_quantity(row['qty'])} {unit} invoiced at {format_inr(row['unit_price'])} per unit")
            if row["price_var"]:
                facts.append(f"{format_inr(row['price_var'])} unit price difference")
            if row["qty_var"]:
                facts.append(f"{_quantity(row['qty_var'])} {unit} above the accepted amount")
            if row["variance_value"]:
                facts.append(f"{format_inr(row['variance_value'])} variance")
            codes = row["reasons"] or ([row["reason_codes"]] if row["reason_codes"] else [])
            reason = " · ".join(MATCH_REASONS[r] for r in codes if r in MATCH_REASONS)
            if row["detail"] and (row["invoice_line_no"] or not reason):
                reason = row["detail"]
            self.add(
                row["created_at"],
                {match_rules.BLOCKED: "Held this line", match_rules.WITHIN: "Match passed within tolerance"}.get(
                    row["result"], "Match passed"
                ),
                checked=" · ".join(facts),
                reason=reason,
                rule=_rule("Match rules", row["rules"])
                + (f" · tolerance v{row['tolerance_version']}" if row["tolerance_version"] is not None else ""),
                source="match",
            )

    def proposals(self) -> dict[str, Any] | None:
        if not (link := PROPOSAL_LINKS.get(self.kind)):
            return None
        current = None
        for row in rows(
            self.db,
            f"""
            select p.created_at, p.decided_at, p.summary, p.status, p.decision_note, p.action,
                   coalesce(p.payload->>'decision', p.payload->>'reason') as reason,
                   coalesce(p.payload->>'rule_code', p.payload->>'rule') as rule_code,
                   p.payload->>'rule_version' as rule_version, p.payload->>'version' as version,
                   coalesce(p.payload->>'delegate', p.payload->>'approver') as owner
            from proposal p where {link} order by p.id
        """,  # noqa: S608 - predicates come from PROPOSAL_LINKS
            n=self.no,
        ):
            action = {
                "po.invoice_price": "Sent the order amendment for approval",
                "invoice.release_block": "Sent the invoice block for a decision",
            }.get(row["action"], "Sent for a decision")
            self.add(
                row["created_at"],
                action,
                checked=row["summary"],
                reason=row["reason"],
                rule=_rule(row["rule_code"], row["rule_version"]),
                owner=row["owner"],
                version=row["version"] if self.kind == "po" else None,
                source="proposal",
            )
            if row["decided_at"] and row["status"] != "pending":
                self.add(
                    row["decided_at"],
                    f"Proposal {row['status']}",
                    checked=row["summary"],
                    reason=row["decision_note"],
                    source="proposal",
                )
            if row["status"] == "pending" and (who := self.people.display(self.people(row["owner"]))):
                current = {"who": who, "action": action}
        return current

    def cases(self) -> None:
        for row in rows(
            self.db,
            """
            select e.at, e.event, e.to_state, e.detail->>'reason' as reason,
                   coalesce(e.detail->>'to', e.detail->>'assignee') as owner
            from case_event e join purchase_case c on c.id = e.case_id
            where c.ref = :n and (e.from_state is distinct from e.to_state
                or e.event in ('task_created', 'task_escalated')) and e.event <> 'created'
            order by e.id
        """,
            n=self.no,
        ):
            action = {"task_created": "Assigned work", "task_escalated": "Escalated the decision"}.get(row["event"])
            if action or row["to_state"] in CASE_WORDS:
                self.add(
                    row["at"],
                    action or CASE_WORDS[row["to_state"]],
                    reason=row["reason"],
                    owner=row["owner"],
                    source="case",
                )

    def task_routes(self) -> dict[str, Any] | None:
        current = None
        for row in rows(
            self.db,
            """
            select t.created_at, t.title, t.status, t.assignee, t.payload->>'reason' as reason,
                   t.payload->>'po_version' as version, a.after->>'assignee' as assigned_to, a.at as assigned_at,
                   a.action, a.reason as assignment_reason
            from task t
            left join audit_event a on a.entity = 'task' and a.entity_id = t.id::text
                 and a.action in ('task.create', 'task.escalate', 'case.reassign')
            where ((t.kind = 'exception' and t.payload->>'kind' = any(:kinds)
                    and (t.payload->>'ref' = :n or starts_with(t.payload->>'ref', :n || '/')))
                or (t.kind = any(:kinds) and :n in (t.payload->>'po_no', t.payload->>'mr_no',
                    t.payload->>'invoice_no', t.payload->>'rfq_no', t.payload->>'gr_no', t.payload->>'check_no')))
            order by t.id, a.id
        """,
            n=self.no,
            kinds=list(TASK_LINKS.get(self.kind, ())),
        ):
            action = row["title"]
            assigned = row["assigned_to"] or row["assignee"]
            assignment = {"task.escalate": "Escalated for a decision", "case.reassign": "Sent to another person"}.get(
                row["action"]
            )
            self.add(
                row["assigned_at"] or row["created_at"],
                assignment or action,
                checked=action if assignment else "",
                reason=row["assignment_reason"] or row["reason"],
                owner=assigned,
                version=row["version"],
                source="task",
            )
            if row["status"] in {"open", "overdue"}:
                current = {"who": self.people.display(self.people(row["assignee"])), "action": action}
        return current

    def quotation(self) -> None:
        if self.kind == "rfq":
            for row in rows(
                self.db,
                """
                select r.min_quotes, r.min_quotes_rule, event.at, event.phase,
                       array_agg(coalesce(sp.trade_name, sp.legal_name, s.supplier_code) order by s.supplier_code) as suppliers
                from rfq r join rfq_supplier s on s.rfq_no = r.no
                left join supplier sp on sp.code = s.supplier_code
                left join email_message m on m.message_id = s.message_id and m.linked_type = 'rfq' and m.linked_id = r.no
                cross join lateral (values (s.invited_at, 'queued'), (m.sent_at, 'sent')) event(at, phase)
                where r.no = :n and event.at is not null
                group by r.min_quotes, r.min_quotes_rule, event.at, event.phase
                order by event.at, event.phase
            """,
                n=self.no,
            ):
                action = "Sent invitations to" if row["phase"] == "sent" else "Queued invitations to"
                facts = f"{action} {', '.join(row['suppliers'])}"
                if row["min_quotes"]:
                    facts += f" · asks for {count(row['min_quotes'], 'quote')}"
                self.add(row["at"], facts, rule=row["min_quotes_rule"] or "", source="rfq")
            for row in rows(
                self.db,
                """
                select proposed_at, reason, value_total, rule_code, rule_version, approver, delegate
                from award_decision where rfq_no = :n order by id
            """,
                n=self.no,
            ):
                self.add(
                    row["proposed_at"],
                    "Sent the award for approval",
                    checked=format_inr(row["value_total"]),
                    reason=row["reason"],
                    rule=_rule(row["rule_code"], row["rule_version"]),
                    owner=row["delegate"] or row["approver"],
                    team="Approver",
                    source="award",
                )
        else:
            for row in rows(
                self.db,
                """
                select a.at, a.rfq_line_no, a.qty, a.price, a.reason, a.selection_rule, l.uom
                from award a join rfq_line l on l.rfq_no = a.rfq_no and l.line_no = a.rfq_line_no
                where a.quote_no = :n order by a.id
            """,
                n=self.no,
            ):
                self.add(
                    row["at"],
                    "Selected this quote",
                    checked=f"Line {row['rfq_line_no']} · "
                    f"{_quantity(row['qty'])} {row['uom']} at {format_inr(row['price'])}/{row['uom']}",
                    reason=row["reason"],
                    rule=row["selection_rule"] or "",
                    source="award",
                )
            self.quote_reading()

    def quote_reading(self) -> None:
        for row in rows(
            self.db,
            """
            select d.created_at, d.problems, d.assumptions, d.status, r.buyer
            from quote_draft d join rfq r on r.no = d.rfq_no
            where (:kind = 'quote' and d.quote_no = :n) or (:kind = 'quote_draft' and d.id::text = :n)
            order by d.id
        """,
            kind=self.kind,
            n=self.no,
        ):
            reasons = [
                value for key in ("problems", "assumptions") for value in row[key] or [] if isinstance(value, str)
            ]
            self.add(
                row["created_at"],
                "Sent the supplier reply for review",
                reason=" · ".join(reasons),
                owner=row["buyer"] if row["status"] in {"pending", "needs_person"} else None,
                team="Purchasing",
                source="quote",
            )

    def versions(self) -> None:
        for row in rows(
            self.db,
            """
            select v.version, v.made_at, v.made_by, v.reason, v.snapshot->>'total' as total,
                   v.sent_at, s.approved_at, s.rule_code, s.rule_version, s.band_max
            from po_version v left join lateral (
                select approved_at, rule_code, rule_version, band_max from po_approved_version s
                where s.po_no = v.po_no and s.version = v.version order by s.id desc limit 1
            ) s on true where v.po_no = :n order by v.version
        """,
            n=self.no,
        ):
            facts = format_inr(row["total"]) if row["total"] is not None else ""
            if row["reason"] or str(row["made_by"]).startswith(("service:", "rule:")):
                self.add(
                    row["made_at"],
                    "Created the order version",
                    checked=facts,
                    reason=row["reason"],
                    version=row["version"],
                    source="version",
                )
            if row["approved_at"]:
                self.add(
                    row["approved_at"],
                    "Approved the order version",
                    checked=facts,
                    rule=_rule(row["rule_code"], row["rule_version"]),
                    version=row["version"],
                    source="version",
                )
            if row["sent_at"]:
                self.add(
                    row["sent_at"],
                    "Sent the order version to the supplier",
                    team="Supplier",
                    version=row["version"],
                    source="version",
                )

    def receipt(self, team_now: str, recipient: Any) -> None:
        for row in rows(
            self.db,
            """
            select l.po_line_no, l.qty_received, l.qty_accepted, l.qty_excess, l.qty_rejected, l.reject_reason,
                   p.uom, r.created_at, r.inspection_status, r.inspected_at, r.tolerance_version,
                   exists (
                       select 1 from audit_event a where a.entity = 'goods_receipt' and a.entity_id = r.no
                           and a.action = 'grn.post' and a.after->'pending_inspection' @> jsonb_build_array(l.po_line_no)
                   ) as inspection_at_post
            from gr_line l join goods_receipt r on r.no = l.gr_no
            left join po_line p on p.po_no = l.po_no and p.line_no = l.po_line_no
            where l.gr_no = :n order by l.po_line_no
        """,
            n=self.no,
        ):
            unit = row["uom"] or ""
            facts = f"Line {row['po_line_no']} · {_quantity(row['qty_received'])} {unit} received"
            pending = row["inspection_status"] == "pending" and row["qty_accepted"] is None
            if row["inspection_at_post"] and not pending:
                self.add(row["created_at"], "Held for inspection", checked=facts, team="Quality team", source="receipt")
            outcomes = [
                f"{_quantity(row[key])} {unit} {label}"
                for key, label in (
                    ("qty_accepted", "accepted"),
                    ("qty_excess", "held as excess"),
                    ("qty_rejected", "rejected"),
                )
                if row[key] is not None and (row[key] or key == "qty_accepted")
            ]
            action = "Held for inspection" if pending else " · ".join(outcomes)
            team = "Quality team" if pending else "Buyer" if row["qty_excess"] else ""
            if action:
                self.add(
                    row["inspected_at"] or row["created_at"],
                    action,
                    checked=facts,
                    reason=row["reject_reason"],
                    rule=_rule("Receipt tolerance", row["tolerance_version"])
                    if row["tolerance_version"] is not None
                    else "",
                    owner=recipient if team and team_now == team else None,
                    team=team,
                    source="receipt",
                )


def _price_proposal_trail(db: Session, reader: Reader, no: str) -> dict[str, Any]:
    """The named decision maker may see the reason they received, even without the invoice register."""
    found = rows(
        db,
        """
        select created_at as at, payload->>'decision' as reason, payload->>'rule' as rule,
               payload->>'rule_version' as rule_version, required_permission
        from proposal
        where id::text = :n and action in ('invoice.release_block', 'po.invoice_price')
          and payload->>'decision' is not null and :person in (payload->>'approver', payload->>'delegate')
        """,
        n=no,
        person=reader.person,
    )
    if not found or not permissions.can_anywhere(db, reader.user_id, found[0]["required_permission"]):
        raise permissions.refused("invoice.approve", "po.approve", "po.create")
    row = found[0]
    return {
        "steps": [
            {
                "at": row["at"],
                "action": "Sent for your decision",
                "reason": row["reason"],
                "rule": _rule(row["rule"], row["rule_version"]),
                "mine": True,
                "source": "proposal",
            }
        ],
        "current": None,
    }


@router.get("/decision-trail/{kind}/{no:path}", dependencies=[Depends(ACTIVITY_READ)])
def get_decision_trail(kind: str, no: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    kind = ALIASES.get(kind, kind)
    reader = Reader(db, ctx.user_id)
    if kind == "proposal":
        return _price_proposal_trail(db, reader, no)
    if kind in {"quote", "quote_draft"}:
        query = (
            "select rfq_no from quote where no = :n"
            if kind == "quote"
            else "select rfq_no from quote_draft where id::text = :n"
        )
        quote_rows = rows(db, query, n=no)
        focus = _record(db, "rfq", quote_rows[0]["rfq_no"]) if quote_rows else None
    else:
        focus = _record(db, kind, no) if kind in RECORDS else None
    if focus is None:
        raise HTTPException(404, "Record not found")
    if not _can_read(reader, ctx, focus):
        raise permissions.refused(*RECORDS[focus["kind"]].access)
    trail = DecisionTrail(db, reader, kind, no)
    team, action, owner = _handoff(db, focus)
    audits = _audit_decisions(db, kind, no)
    policy_owner = trail.journal(audits)
    audit_owner = trail.audit(audits, team, owner)
    trail.approvals()
    trail.cases()
    proposal_owner = trail.proposals()
    if kind in {"stock_check", "material_request"}:
        trail.stock()
    if kind in {"request", "rfq", "po"}:
        trail.sourcing()
    if kind == "invoice":
        trail.matches()
    if kind in {"rfq", "quote"}:
        trail.quotation()
    if kind == "quote_draft":
        trail.quote_reading()
    if kind == "po":
        trail.versions()
    if kind == "goods_receipt":
        trail.receipt(team, owner)
    task_owner = trail.task_routes()
    current = proposal_owner or audit_owner or task_owner or policy_owner
    if not current or not current["who"]:
        who = trail.people.display(trail.people(owner)) or team
        current = {"who": who, "action": action} if who else None
    return {
        "steps": sorted(trail.steps, key=lambda step: (step["at"] is not None, step["at"])),
        "current": current,
    }


@router.get("/{kind}/{no:path}", dependencies=[Depends(ACTIVITY_READ)])
def get_activity(kind: str, no: str, db: Db, ctx: Ctx, view: str | None = None) -> dict[str, Any]:
    kind = ALIASES.get(kind, kind)
    if kind not in RECORDS or not (focus := _record(db, kind, no)):
        raise HTTPException(404, "Record not found")
    reader = Reader(db, ctx.user_id)
    if not _can_read(reader, ctx, focus):
        raise permissions.refused(*RECORDS[kind].access)
    work_view, cutoff = _role(db, ctx, view)
    if work_view == "storekeeper" and RECORDS[kind].stage <= 3:
        cutoff = 2
    if work_view == "requester" and kind == "service_entry":
        cutoff = 6
    people = trace.People(db)
    documents = []
    for link in rows(db, LINKS_SQL, kind=kind, ref=no):
        row = focus if (link["kind"], link["ref"]) == (kind, no) else _record(db, link["kind"], link["ref"])
        if row is None:
            continue
        documents.append(
            {
                **row,
                "downstream": link["downstream"],
                "has_next": link["has_next"],
                "readable": row is focus or _can_read(reader, ctx, row),
            }
        )
    visible = [row for row in documents if row["readable"] and RECORDS[row["kind"]].stage <= cutoff]
    events = _steps(db, ctx, visible, work_view, cutoff, people, reader.person)
    if cutoff >= 3:
        _stock_origins(documents, events, people)
    if (
        work_view == "storekeeper"
        and kind == "po"
        and focus["status"] in goods.RECEIVABLE
        and permissions.can(db, ctx.user_id, "grn.create", location=focus["location"])
    ):
        current = [
            {
                "id": no,
                "who": people.display(people(ctx.user_id)) or "Store team",
                "action": handoff.RECEIVE_GOODS,
                "href": _href(focus),
            }
        ]
    else:
        current_docs = _frontier(documents)
        if kind == "goods_receipt" and (step := _handoff(db, focus))[0] in {"Quality team", "Buyer"}:
            current_docs = [{**focus, "readable": True, "handoff": step}]
        current = _current(db, current_docs, people, cutoff)
    return {
        "events": sorted(events, key=lambda event: str(event["at"] or "")),
        "current": current,
    }


# Team and next action for each live state. A later team's label can be shown without its internal activity.
NEXT = {
    "production_order": {"open": ("Planning", "Run MRP for this plan")},
    "mrp_run": {
        "done": ("Planning", "Review and release the plan"),
        "draft": ("Planning", "Review and release the plan"),
        "planned": ("Planning", "Review and release the plan"),
        "released": ("Stores", "Check stock for the released plan"),
    },
    "material_request": {"open": ("Stores", "Check stock and set it aside")},
    "stock_check": {
        "proposed": ("Stores", "Review and confirm the stock check"),
        "confirming": ("Stores", "Wait for the confirmation to finish"),
        "confirmed": ("Stores", "Issue the stock when it is needed"),
        "corrected": ("Stores", "Issue the stock when it is needed"),
        "superseded": ("Planning", "Review the stock check and any replacement"),
    },
    "request": {
        "draft": ("Requester", "Review and submit the draft"),
        "returned": ("Requester", "Update and resubmit the request"),
        "submitted": ("Approver", "Review the purchase request"),
        "pending": ("Approver", "Review the purchase request"),
        "approved": ("Purchasing", "Find a price and supplier"),
        "sourcing": ("Purchasing", "Find a price and supplier"),
    },
    "rfq": {
        "draft": ("Purchasing", "Review and send the quotation request"),
        "sent": ("Purchasing", "Record quotes as they arrive"),
        "open": ("Purchasing", "Record quotes as they arrive"),
        "closed": ("Purchasing", "Compare quotes and choose a supplier"),
        "awarded": ("Purchasing", "Prepare the purchase order"),
    },
    "po": {
        "draft": ("Purchasing", "Prepare and submit the order"),
        "submitted": ("Approver", "Review the purchase order"),
        "pending": ("Approver", "Review the purchase order"),
        "approved": ("Purchasing", "Send the order to the supplier"),
        "sent": ("Supplier", "Confirm the order and delivery date"),
        "acknowledged": ("Stores", "Wait for delivery"),
        "part_received": ("Stores", "Receive the remaining goods"),
        "received": ("Accounts", "Record and match the invoice"),
    },
    "service_entry": {
        "posted": ("Accounts", "Record and match the invoice"),
        "confirmed": ("Accounts", "Record and match the invoice"),
        "accepted": ("Accounts", "Record and match the invoice"),
    },
    "invoice": {
        "received": ("Accounts", "Review and match the invoice"),
        "submitted": ("Accounts", "Review and match the invoice"),
        "matched": ("Accounts", "Review the invoice for approval"),
        "blocked": ("Accounts", "Review the invoice block"),
        "awaiting_authorisation": ("Authoriser", "Review the invoice"),
        "awaiting_approval": ("Approver", "Review the invoice for approval"),
        "approved": ("Finance", "Include the invoice in an eligible payment run"),
    },
    "payment": {
        "planned": ("Finance", "Review the payment run"),
        "recorded": ("Finance", "Match the bank statement"),
        "failed": ("Finance", "Review the failed payment"),
        "reversed": ("Finance", "Review the reversed payment"),
    },
    "payment_run": {
        "proposed": ("Approver", "Review the payment run"),
        "approved": ("Finance", "Prepare the bank file"),
        "file_generated": ("Finance", "Record payments and match the bank statement"),
        "part_paid": ("Finance", "Record the remaining payments"),
    },
}
TERMINAL = {
    "cancelled": "Cancelled",
    "rejected": "Rejected",
    "closed": "Closed",
    "paid": "Paid",
    "settled": "Settled",
    "complete": "Complete",
    "completed": "Complete",
    "reversed": "Reversed",
    "superseded": "Replaced",
}
EARLIER_TEAMS = {4: "Purchasing", 5: "Purchasing", 6: "Stores", 7: "Accounts", 8: "Finance"}


def _automatic_issue_at(db: Session, po_no: str) -> datetime | None:
    """When a draft order in its timed hold is issued by the system, in the business time zone."""
    found = rows(
        db,
        "select r.available_at from autopilot_po_release r join po on po.no = r.po_no and po.version = r.version "
        "where r.po_no = :n and r.state = 'held' and po.status = 'draft'",
        n=po_no,
    )
    return found[0]["available_at"].astimezone(IST) if found else None


def _handoff(db: Session, doc: dict[str, Any]) -> tuple[str, str, str | None]:
    kind, status = doc["kind"], doc["status"]
    if kind == "po" and doc.get("response") in {"declined", "to_buyer", "to_purchase_manager"} and status != "closed":
        if doc["response"] == "declined":
            return "Purchasing", "Choose another supplier", doc.get("owner")
        waiting = rows(
            db,
            "select t.assignee::text as owner from po_change c left join task t on t.id = c.task_id "
            "where c.po_no = :n and c.status in ('proposed', 'waiting_approval') order by c.id limit 1",
            n=doc["id"],
        )
        if waiting:
            return "Purchasing", "Review the supplier's change", waiting[0]["owner"] or doc.get("owner")
    if (
        kind == "stock_check"
        and status == "superseded"
        and doc.get("decision") in {"stock_check.reject", "stock_check.send_back"}
    ):
        return "Planning", "Review the returned stock check", None
    if kind == "goods_receipt":
        if "handoff" in doc:
            step: tuple[str, str, str | None] = doc["handoff"]
            return step
        return handoff.for_receipt(db, doc["id"], status, doc.get("inspection"))
    if kind == "payment" and doc.get("run_status") in NEXT["payment_run"] and status == "planned":
        return _handoff(db, {**doc, "kind": "payment_run", "id": doc["run_no"], "status": doc["run_status"]})
    team, action = NEXT[kind].get(status, ("", TERMINAL.get(status, "Review the record")))
    if kind == "po" and status == "draft" and (issue_at := _automatic_issue_at(db, doc["id"])):
        action = f"Issues automatically at {issue_at:%H:%M} unless the buyer stops it"
    if team == "Approver" and kind in APPROVAL_OWNER:
        found = rows(db, APPROVAL_OWNER[kind], n=doc["id"])
        return team, action, found[0]["owner"] if found else None
    if kind == "stock_check" and status == "proposed":
        found = rows(
            db,
            """
            select distinct ur.user_id
            from user_role ur join role_permission rp on rp.role = ur.role
            where ur.role = 'Store' and rp.action = 'material.manage'
                and (ur.scope_location is null or ur.scope_location = :loc)
                and (ur.scope_department is null or ur.scope_department = :dep)
            limit 2
            """,
            loc=doc["location"],
            dep=doc["department"],
        )
        return team, action, found[0]["user_id"] if len(found) == 1 else None
    if team in {"Requester", "Planning", "Purchasing", "Authoriser"} and kind in {
        "request",
        "mrp_run",
        "rfq",
        "po",
        "invoice",
    }:
        return team, action, doc.get("owner")
    if team == "Supplier":
        return team, action, doc.get("supplier")
    return team, action, None


def _frontier(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    downstream = [d for d in documents if d["downstream"]]
    still_open = {("po", "part_received"), ("payment", "failed")}
    leaves = [d for d in downstream if not d["has_next"] or (d["kind"], d["status"]) in still_open]
    live = [d for d in leaves if d["status"] not in {"cancelled", "rejected", "reversed", "superseded"}]
    return live or leaves or downstream


def _current(
    db: Session,
    documents: list[dict[str, Any]],
    people: trace.People,
    cutoff: int,
) -> list[dict[str, Any]]:
    result = []
    for doc in documents:
        team, action, owner = _handoff(db, doc)
        stage = RECORDS[doc["kind"]].stage
        readable = doc["readable"]
        # A hand-off gets one current status. Keep people and actions within their work view.
        if stage > cutoff:
            team = EARLIER_TEAMS.get(stage, team) if team else ""
            if stage == 4:
                action = "Find a price and supplier"
            if stage == 5:
                action = {
                    "acknowledged": "Wait for delivery",
                    "sent": "Wait for supplier confirmation",
                    "part_received": "Receive the remaining goods",
                    "received": "Goods received",
                    "closed": "Closed",
                    "cancelled": "Cancelled",
                    "rejected": "Rejected",
                }.get(doc["status"], "Prepare the purchase order")
                if doc.get("response") == "declined":
                    action = "Choose another supplier"
            if stage == 7:
                action = "Paid" if doc["status"] == "paid" else "Review the invoice"
            if stage == 8:
                action = "Paid" if doc["status"] in {"paid", "settled"} else "Review the payment"
        label = people.display(people(owner))
        if team == "Supplier" and owner:
            label = str(owner)
        link = _href(doc) if readable and stage <= cutoff + 1 else None
        who = label if stage <= cutoff or stage == cutoff + 1 and doc["kind"] in {"stock_check", "request"} else None
        step = {
            "id": doc["id"] if link or doc["kind"] in {"stock_check", "request", "po"} else None,
            "who": who or team,
            "action": action,
            "href": link,
        }
        if step not in result:
            result.append(step)
    return result
