"""The role home, the control tower, the KPIs and the alerts, for the Procure-OS screens.

The home shows each person only what needs their action, from the roles they hold. Everything here reads existing tables:
nothing is written except by running the alert engine.
"""

from datetime import date
from decimal import Decimal
from io import BytesIO
from typing import Annotated, Any
from urllib.parse import quote, urlencode

import openpyxl
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from openpyxl.cell import WriteOnlyCell
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autonomy
from p2p.approvals import budget
from p2p.approvals.workflow import name_of, org_code_of
from p2p.formulas.calendar import business_today
from p2p.formulas.kpis import BUCKETS, share, working_days_between
from p2p.formulas.money import format_inr, round_money
from p2p.formulas.words import count
from p2p.invoices import price_measures, release, runs
from p2p.invoices.track import Reader
from p2p.masters import documents_and_contracts, supplier_status
from p2p.orders import quotes, selection_rule
from p2p.orders.spend import placed_lines
from p2p.platform import (
    activity_api,
    alerts,
    control_tower,
    decision_followup,
    decisions,
    exception_cases,
    exceptions,
    invoice_api,
    observation,
    payment_api,
    reference,
    reports,
    routing,
)
from p2p.platform.permissions import (
    CONTRACTS,
    INVOICES,
    QUOTATIONS,
    can,
    can_anywhere,
    reads,
    refused,
    require,
    require_any,
)
from p2p.platform.rows import rows as _rows
from p2p.requests import drafts, replenishment, supply_cases
from p2p.suppliers import workspace as supplier_workspace

router = APIRouter(prefix="/api", tags=["workspace"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
SHOWN = 8  # compact workspace previews


def _section(key: str, title: str, link: str, rows: list[dict[str, Any]], total: int | None = None) -> dict[str, Any]:
    return {
        "key": key,
        "title": title,
        "link": link,
        "count": total if total is not None else len(rows),
        "rows": rows,
    }


def _row(id_: str, label: str, link: str, sub: str = "", *, since: Any = None) -> dict[str, Any]:
    return {"id": id_, "label": label, "sub": sub, "link": link, "since": since}


# ---- the sections each role sees --------------------------------------------------------------


def _requester(db: Session, org: str | None) -> list[dict[str, Any]]:
    if org is None:
        return []
    out = []
    for key, title, status in (
        ("drafts", "My drafts", "draft"),
        ("returned", "Returned to me for changes", "returned"),
    ):
        rows = _rows(
            db,
            "select no, total_value, coalesce(decided_at, created_at) as since from request "
            "where requester = :o and status = :s order by created_at desc",
            o=org,
            s=status,
        )
        out.append(
            _section(
                key,
                title,
                "#/requisitions",
                [
                    _row(r["no"], r["no"], f"#/requisitions/{r['no']}", format_inr(r["total_value"]), since=r["since"])
                    for r in rows
                ],
            )
        )
    return out


def _stock_shortfall_drafts(db: Session, user_id: int, org: str) -> dict[str, Any]:
    rows = _rows(
        db,
        "select r.no, r.total_value, r.status, r.owner_code, r.department_code, r.ship_to_location, "  # noqa: S608
        "coalesce(r.decided_at, r.created_at) as since "
        f"from request r where r.owner_code = :o and r.status in ('draft', 'returned') and {drafts.STOCK_SHORTFALL} "
        "order by r.created_at desc",
        o=org,
    )
    return _section(
        "stock_shortfall_drafts",
        "Shortfall requests to submit",
        "#/requisitions",
        [
            _row(
                r["no"],
                f"Submit {r['no']}",
                f"#/requisitions/{r['no']}",
                format_inr(r["total_value"]),
                since=r["since"],
            )
            for r in rows
            if drafts.can_submit(db, user_id, r, is_owner=True)
        ],
    )


def _run_waits_for(db: Session, proposal: dict[str, Any], org: str | None) -> bool:
    """A payment run's card is shown only to the person its current step names (or their deputy)."""
    if org is None:
        return False
    run_no = str((proposal.get("payload") or {}).get("run_no") or "")
    return bool(
        db.execute(
            text(
                "select 1 from payment_run_approval where run_no = :r and approved_by is null "
                "and (approver = :o or delegate = :o) limit 1"
            ),
            {"r": run_no, "o": org},
        ).first()
    )


def _approver(db: Session, user_id: int, org: str | None) -> list[dict[str, Any]]:
    out = []
    if org is not None:
        rows = _rows(
            db,
            "select r.no, r.total_value from approval_step s join request r on r.no = s.request_no where s.status = 'pending' "
            "and s.round = r.approval_round and r.status = 'submitted' and (s.approver = :o or s.delegate = :o) order by r.submitted_at nulls last, r.no",
            o=org,
        )
        out.append(
            _section(
                "requests",
                "Requests waiting for my approval",
                "#/requisitions",
                [_row(r["no"], r["no"], f"#/requisitions/{r['no']}", format_inr(r["total_value"])) for r in rows],
            )
        )
        rows = _rows(
            db,
            "select p.no, p.total from po_approval_step s join po p on p.no = s.po_no where s.status = 'pending' and s.round = p.approval_round "
            "and p.status = 'submitted' and (s.approver = :o or s.delegate = :o) order by p.created_at, p.no",
            o=org,
        )
        out.append(
            _section(
                "orders",
                "Orders waiting for my approval",
                "#/purchase-orders",
                [_row(r["no"], r["no"], f"#/purchase-orders/{r['no']}", format_inr(r["total"])) for r in rows],
            )
        )
    # decisions that need a person with the right permission, but never the person who asked
    waiting = _rows(
        db,
        "select p.id, p.action, p.summary, p.proposed_by_id, p.proposed_by_type, p.payload from proposal p where p.status = 'pending' and exists "
        "(select 1 from user_role ur join role_permission rp on rp.role = ur.role where ur.user_id = :u and rp.action = p.required_permission) "
        "order by p.id",
        u=user_id,
    )
    titles = {
        "payment_run.approve": ("payment_runs", "Payment runs to approve"),
        "invoice.release_block": ("releases", "Price variances to accept"),
        "supplier.set_status": ("suppliers", "Supplier changes to approve"),
        "po.accept_variance": ("variances", "Orders held for a price or ceiling"),
        "rfq.send": ("rfq_sends", "RFQs waiting to be sent"),
    }
    grouped: dict[str, list[dict[str, Any]]] = {}
    for p in waiting:
        if p["proposed_by_type"] == "user" and p["proposed_by_id"] == str(user_id):
            continue
        if p["action"] == "payment_run.approve" and not _run_waits_for(db, p, org):
            continue
        if p["action"] == "invoice.release_block":
            payload = p["payload"] or {}
            if release.decision_refusal(db, payload, user_id):
                continue
        grouped.setdefault(p["action"], []).append(p)
    for action, (key, title) in titles.items():
        if action in grouped:
            where = "#/rfqs" if action == "rfq.send" else "#/decisions"  # RFQs are confirmed from their list (D42)
            if action == "payment_run.approve":
                where = f"#/payments/{(grouped[action][0]['payload'] or {}).get('run_no', '')}"
            rows = [
                _row(str(p["id"]), p["summary"][:90], f"#/decisions?proposal={p['id']}")
                | {"proposal_id": p["id"], "subject": exceptions.proposal_subject(action, p["payload"] or {})}
                for p in grouped[action]
            ]
            out.append(_section(key, title, where, rows))
    return out + _awards_and_contracts(db, user_id, org)


def _awards_and_contracts(db: Session, user_id: int, org: str | None) -> list[dict[str, Any]]:
    """Period awards and draft contracts waiting for this person."""
    out = []
    if org is not None:
        rows = _rows(
            db,
            "select rfq_no, value_total from award_decision where status = 'waiting' and (approver = :o or delegate = :o) "
            "order by proposed_at",
            o=org,
        )
        out.append(
            _section(
                "awards",
                "Awards waiting for you",
                "#/rfqs",
                [_row(r["rfq_no"], r["rfq_no"], f"#/rfqs/{r['rfq_no']}", format_inr(r["value_total"])) for r in rows],
            )
        )
    if not can_anywhere(db, user_id, "contract.activate"):
        return out
    rows = documents_and_contracts.awaiting_activation(db, user_id, business_today())
    out.append(
        _section(
            "contracts_to_activate",
            "Contracts to activate",
            "#/contracts",
            [_row(r["code"], r["code"], f"#/contracts/{r['code']}", format_inr(r["max_value"] or 0)) for r in rows],
        )
    )
    return out


def _buyer(db: Session, user_id: int) -> list[dict[str, Any]]:
    out = []
    rows = _rows(
        db,
        "select r.no, r.total_value, r.decided_at, r.ship_to_location, r.department_code from request r "
        "where r.status = 'approved' and exists (select 1 from request_line l where l.request_no = r.no "
        "and l.status = 'open' and not exists (select 1 from sourcing_decision d where d.request_no = l.request_no and d.line_no = l.line_no)) order by r.decided_at nulls last",
    )
    out.append(
        _section(
            "to_source",
            "Approved requests to source",
            "#/requisitions",
            [
                _row(r["no"], r["no"], f"#/requisitions/{r['no']}", format_inr(r["total_value"]), since=r["decided_at"])
                for r in rows
                if any(
                    can(db, user_id, right, location=r["ship_to_location"], department=r["department_code"])
                    for right in ("rfq.create", "po.create")
                )
            ],
        )
    )
    for key, title, quoted in (
        ("rfq_wait", "RFQs waiting for quotes", False),
        ("rfq_award", "RFQs with quotes to compare and award", True),
    ):
        rows = _rows(
            db,
            "select f.no, f.sent_at from rfq f where f.status = 'sent' and "  # noqa: S608 - fixed fragments only
            + ("exists" if quoted else "not exists")
            + " (select 1 from quote q where q.rfq_no = f.no) order by f.sent_at",
        )
        out.append(_section(key, title, "#/rfqs", [
            _row(r["no"], r["no"], f"#/rfqs/{r['no']}", since=r["sent_at"]) for r in rows
        ]))  # fmt: skip
    rows = _rows(
        db,
        "select no, total, approved_at, ship_to_location from po "
        "where status = 'approved' and hold_reason is null order by approved_at",
    )
    out.append(
        _section(
            "to_send",
            "Approved orders to send to the supplier",
            "#/purchase-orders",
            [
                _row(r["no"], r["no"], f"#/purchase-orders/{r['no']}", format_inr(r["total"]), since=r["approved_at"])
                for r in rows
                if can(db, user_id, "po.send", location=r["ship_to_location"])
            ],
        )
    )
    rows = _rows(db, "select no, total, sent_at from po where status = 'sent' order by sent_at")
    out.append(
        _section(
            "to_acknowledge",
            "Sent orders waiting for the supplier's acknowledgement",
            "#/purchase-orders",
            [
                _row(r["no"], r["no"], f"#/purchase-orders/{r['no']}", format_inr(r["total"]), since=r["sent_at"])
                for r in rows
            ],
        )
    )
    rows = _rows(
        db,
        "select d.id, d.rfq_no, d.status, d.created_at from quote_draft d join rfq r on r.no = d.rfq_no "
        "where d.status in ('pending', 'needs_person') and r.status = 'sent' order by d.id",  # the RFQ page's own count
    )
    out.append(
        _section(
            "drafts",
            "Supplier replies to check",
            "#/rfqs",
            [
                _row(
                    str(r["id"]),
                    f"{r['rfq_no']}: {r['status'].replace('_', ' ')}",
                    f"#/rfqs/{r['rfq_no']}",
                    since=r["created_at"],
                )
                for r in rows
            ],
        )
    )
    # what a supplier wrote about an order or a quotation request that the agent left for a person
    rows = _rows(
        db,
        "select m.id, m.linked_type, m.linked_ref, m.created_at, e.subject from supplier_message m join email_message e on e.id = m.email_id "
        "left join task t on t.id = m.task_id where m.status in ('needs_person', 'task') "
        "and (m.task_id is null or t.status in ('open', 'overdue')) order by m.id desc",
    )
    out.append(
        _section(
            "supplier_messages",
            "Supplier messages to read",
            "#/purchase-orders",
            [
                _row(
                    str(r["id"]),
                    f"{r['linked_ref']}: {r['subject'] or 'no subject'}"[:90],
                    f"#/rfqs/{r['linked_ref']}"
                    if r["linked_type"] == "rfq"
                    else f"#/purchase-orders/{r['linked_ref']}",
                    since=r["created_at"],
                )
                for r in rows
            ],
        )
    )
    # a consolidated order's sources while the order itself waits (held, to submit or to approve); once it is approved
    # and sent the sections above take over
    waiting: dict[str, dict[str, Any]] = {}
    for r in exceptions.waiting_consolidated(db):
        submitted = r["status"] == "submitted"
        slot = waiting.setdefault(
            str(r["po_no"]),
            {"sources": 0, "who": str(r["approver"] if submitted and r["approver"] else r["buyer"] or "")},
        )
        slot["sources"] += 1
    out.append(
        _section(
            "consolidated_waiting",
            "Consolidated orders waiting",
            "#/purchase-orders",
            [
                _row(
                    no,
                    no,
                    f"#/purchase-orders/{no}",
                    count(v["sources"], "source") + (f" · {name_of(db, v['who'])}" if v["who"] else ""),
                )
                for no, v in sorted(waiting.items())
            ],
        )
    )
    return out


def _store(db: Session) -> list[dict[str, Any]]:
    rows = _rows(
        db,
        "select c.no, c.mr_no, m.order_no, "
        "(select count(*) from stock_check_line l where l.check_id = c.id and l.uncovered > 0) as short "
        "from stock_check c join material_request m on m.no = c.mr_no "
        "where c.status = 'proposed' order by c.as_of, c.no",
    )
    out = [
        _section(
            "store_checks",
            "Stock check to confirm",
            "#/store-check",
            [
                _row(
                    r["no"],
                    r["mr_no"],
                    f"#/store-check/{r['no']}",
                    f"{r['order_no']}: {r['short']} short",
                )
                for r in rows
            ],
        )
    ]
    rows = _rows(
        db,
        "select p.no, coalesce(s.trade_name, s.legal_name) as supplier from po p join supplier s on s.code = p.supplier_code "
        "where p.status in ('sent', 'acknowledged', 'part_received') and exists (select 1 from po_line l where l.po_no = p.no and l.status in ('open', 'part_received')) order by p.sent_at nulls last",
    )
    out.append(
        _section(
            "to_receive",
            "Orders with goods to come",
            "#/receiving",
            [_row(r["no"], r["no"], "#/receiving", r["supplier"]) for r in rows],
        )
    )
    rows = _rows(db, "select no, po_no from goods_receipt where inspection_status = 'pending' order by created_at")
    out.append(
        _section(
            "inspections",
            "Receipts waiting for inspection",
            "#/receiving",
            [_row(r["no"], r["no"], f"#/receiving/{r['no']}", r["po_no"]) for r in rows],
        )
    )
    return out


def _ap(db: Session) -> list[dict[str, Any]]:
    rows = _rows(
        db,
        "select l.po_no, count(*) as lines, (select min(g.created_at) from goods_receipt g where g.po_no = l.po_no) as since "
        "from po_line l join po on po.no = l.po_no where l.received_qty > l.invoiced_qty and l.status <> 'cancelled' "
        "and po.status not in ('draft', 'submitted', 'cancelled') "
        "and not exists (select 1 from invoice_line il join invoice i on i.no = il.invoice_no where il.po_no = po.no "
        "and i.type = 'invoice' and i.status = 'blocked' and i.payment_block <> 'duplicate') "
        "group by l.po_no order by l.po_no",
    )
    out = [
        _section(
            "to_invoice",
            "Goods received, waiting for an invoice",
            "#/invoices/new",
            [
                _row(
                    r["po_no"],
                    r["po_no"],
                    f"#/invoices/new?{urlencode({'po': r['po_no']})}",
                    count(r["lines"], "line"),
                    since=r["since"],
                )
                for r in rows
            ],
        )
    ]
    waiting = invoice_api.waiting_numbers(db)  # only waiting for goods: not AP's to work
    rows = [
        r
        for r in _rows(
            db,
            "select no, supplier_invoice_no, block_reason from invoice where status = 'blocked' and payment_block <> 'duplicate' and type = 'invoice' order by received_on",
        )
        if r["no"] not in waiting
    ]
    out.append(
        _section(
            "blocked",
            "Blocked invoices to work",
            "#/invoices",
            [
                _row(r["no"], r["supplier_invoice_no"], f"#/invoices/{r['no']}", (r["block_reason"] or "")[:80])
                for r in rows
            ],
        )
    )
    return out


def _finance(db: Session, today: date) -> list[dict[str, Any]]:
    due = runs.due_invoices(db, today)
    out = [
        _section(
            "due",
            "Invoices due: plan a payment run",
            "#/payments",
            [
                _row(
                    d["no"],
                    d["no"],
                    "#/payments",
                    "due today" if d["due_date"] == today else f"due {d['due_date']:%d %b}",
                )
                for d in due
            ],
        )
    ]
    for key, title, status in (
        ("approve_wait", "Runs waiting for the owner's approval", "proposed"),
        ("to_file", "Approved runs: make the bank file", "approved"),
        ("to_pay", "Runs sent to the bank: record the payment", "file_generated"),
    ):
        rows = _rows(db, "select no, total from payment_run where status = :s order by run_date", s=status)
        out.append(
            _section(
                key,
                title,
                "#/payments",
                [_row(r["no"], r["no"], f"#/payments/{r['no']}", format_inr(r["total"])) for r in rows],
            )
        )
    return out


def _restock(db: Session, today: date) -> dict[str, Any]:
    """Stock at its reorder point with no request or order yet: what "Check stock levels" would raise, shown up front."""
    drafts, skipped = replenishment.plan(db, today)
    rows = [
        _row(
            f"{d.location_code}-{ln.item_code}",
            f"{ln.item_name}",
            "#/requisitions",
            f"{ln.reason} · order {ln.qty:,.0f} {ln.uom}",
        )
        for d in drafts
        for ln in d.lines
    ]
    return _section("restock", "Stock to reorder, nothing requested yet", "#/requisitions", rows)


def _admin(db: Session, today: date, user_id: int) -> list[dict[str, Any]]:
    """Everything in the flow at once, read only: every approval that is waiting and on whom, then each stage in order."""
    out = [_restock(db, today)]
    rows = _rows(
        db,
        "select r.no, r.total_value, s.approver, s.delegate from approval_step s join request r on r.no = s.request_no "
        "where s.status = 'pending' and s.round = r.approval_round and r.status = 'submitted' order by r.submitted_at nulls last, r.no",
    )
    out.append(
        _section(
            "requests",
            "Requests waiting for approval",
            "#/requisitions",
            [
                _row(
                    r["no"],
                    r["no"],
                    f"#/requisitions/{r['no']}",
                    f"{format_inr(r['total_value'])} · waits for {name_of(db, r['delegate'] or r['approver'])}",
                )
                for r in rows
            ],
        )
    )
    rows = _rows(
        db,
        "select p.no, p.total, s.approver, s.delegate from po_approval_step s join po p on p.no = s.po_no where s.status = 'pending' "
        "and s.round = p.approval_round and p.status = 'submitted' order by p.created_at, p.no",
    )
    out.append(
        _section(
            "orders",
            "Orders waiting for approval",
            "#/purchase-orders",
            [
                _row(
                    r["no"],
                    r["no"],
                    f"#/purchase-orders/{r['no']}",
                    f"{format_inr(r['total'])} · waits for {name_of(db, r['delegate'] or r['approver'])}",
                )
                for r in rows
            ],
        )
    )
    titles = {
        "rfq.send": ("rfq_sends", "RFQs waiting to be approved and sent"),
        "po.accept_variance": ("variances", "Orders held for a price or ceiling"),
        "invoice.release_block": ("releases", "Blocked invoices waiting for release"),
        "payment_run.approve": ("payment_runs", "Payment runs waiting for approval"),
        "supplier.set_status": ("suppliers", "Supplier changes waiting for approval"),
    }
    grouped: dict[str, list[dict[str, Any]]] = {}
    for p in _rows(
        db,
        "select id, action, summary, required_permission, payload from proposal where status = 'pending' order by id",
    ):
        grouped.setdefault(p["action"], []).append(p)
    for action, (key, title) in titles.items():
        found = grouped.get(action, [])
        out.append(
            _section(
                key,
                title,
                "#/decisions",
                [
                    _row(
                        str(p["id"]),
                        p["summary"][:90],
                        f"#/payments/{p['payload'].get('run_no')}"
                        if action == "payment_run.approve"
                        else f"#/decisions?proposal={p['id']}",
                        f"for a person who may: {autonomy.label(p['required_permission']).lower()}",
                    )
                    | {"proposal_id": p["id"], "subject": exceptions.proposal_subject(action, p["payload"] or {})}
                    for p in found
                ],
            )
        )
    out += _buyer(db, user_id)
    out += _store(db)
    out += _ap(db)
    out += _finance(db, today)
    return out


def _bill_tasks(db: Session, user_id: int) -> list[dict[str, Any]]:
    """The bills of block 10 whose authorisation or approval is this login's to give (their own tasks)."""
    out = []
    for kind, key, title in (
        ("invoice_authorise", "bills_to_authorise", "Bills to authorise"),
        ("invoice_approve", "bills_to_approve", "Bills to approve"),
    ):
        rows = _rows(
            db,
            "select id, title, payload, created_at from task where kind = :k and assignee = :u and status in ('open', 'overdue') "
            "order by due_at",
            k=kind,
            u=user_id,
        )
        out.append(
            _section(
                key,
                title,
                "#/invoices",
                [
                    _row(
                        str(r["id"]),
                        r["title"][:90],
                        f"#/invoices/{(r['payload'] or {}).get('invoice_no', '')}",
                        since=r["created_at"],
                    )
                    for r in rows
                ],
            )
        )
    return out


def _flow(db: Session, today: date, restock_count: int) -> list[dict[str, Any]]:
    """The steps of the purchase flow in order with how many cases sit in each, for the administrator's strip."""
    stages = control_tower.tower(db, today, reference.company_calendar(db))["stages"]
    closed = db.execute(text("select count(*) from po where status = 'closed'")).scalar() or 0
    steps = [{"key": "restock", "title": "Stock to reorder", "count": restock_count, "link": "#/requisitions"}]
    unsent = (
        db.execute(text("select count(*) from proposal where status = 'pending' and action = 'rfq.send'")).scalar() or 0
    )
    for s in stages:
        steps.append({"key": s["stage"], "title": s["title"], "count": s["count"], "link": "#/control-tower"})
        if s["stage"] == "sourcing":  # the quotation request is made, and waits for approval before it is sent
            steps.append(
                {"key": "rfq_unsent", "title": "RFQ waiting to be sent", "count": int(unsent), "link": "#/rfqs"}
            )
    steps.append({"key": "closed", "title": "Paid and closed", "count": int(closed), "link": "#/payments"})
    return steps


# ---- the endpoints ----------------------------------------------------------------------------


def _roles(db: Session, user_id: int) -> list[str]:
    return [
        r[0]
        for r in db.execute(text("select distinct role from user_role where user_id = :u order by 1"), {"u": user_id})
    ]


def _work_scopes(db: Session, user_id: int) -> dict[str, list[dict[str, Any]]]:
    scopes: dict[str, list[dict[str, Any]]] = {}
    for row in _rows(
        db,
        "select distinct p.action, r.scope_location as location, r.scope_department as department "
        "from user_role r join role_permission p on p.role = r.role where r.user_id = :u and p.action = any(:actions)",
        u=user_id,
        actions=[
            "stock.view",
            "material.manage",
            "grn.create",
            "grn.inspect",
            "rfq.create",
            "rfq.send",
            "po.create",
            "po.send",
        ],
    ):
        scopes.setdefault(row["action"], []).append({"location": row["location"], "department": row["department"]})
    return scopes


@router.get("/workspace")
def workspace(db: Db, ctx: Ctx, full: bool = False) -> dict[str, Any]:
    """What needs this person's action, by role, and the open alerts for their roles. Sections with nothing in them are left out."""
    roles = _roles(db, ctx.user_id)
    org = org_code_of(db, ctx.user_id)
    today = business_today()
    sections: list[dict[str, Any]] = []
    sections += _bill_tasks(db, ctx.user_id)
    if "Requester" in roles:
        sections += _requester(db, org)
    if org:
        sections.append(_stock_shortfall_drafts(db, ctx.user_id, org))
    if "Approver" in roles:
        sections += _approver(db, ctx.user_id, org)
    if "Admin" in roles and not {"Approver", "Buyer", "Finance"} & set(roles):
        sections += _admin(db, today, ctx.user_id)
    if "Buyer" in roles:
        sections.append(_restock(db, today))
        buying = _buyer(db, ctx.user_id)
        if "Requester" in roles:
            for section in buying:
                if section["key"] == "drafts":
                    section["key"] = "supplier_replies"
        sections += buying
        sections += _approver_proposals_only(db, ctx.user_id, "Buyer", roles)
    if "Store" in roles:
        sections += _store(db)
    if "AP" in roles:
        sections += _ap(db)
    if "Finance" in roles:
        sections += _finance(db, today)
        sections += _approver_proposals_only(db, ctx.user_id, "Finance", roles)
    if "Approver" not in roles and can_anywhere(db, ctx.user_id, "contract.activate"):
        sections += _awards_and_contracts(db, ctx.user_id, None)
    supplier_work = supplier_status.onboarding_queue(db, ctx.user_id, today)
    for key, title, rows in (
        ("supplier_checks", "Supplier checks", supplier_work["to_verify"]),
        (
            "supplier_activation",
            "Suppliers to activate",
            [row for row in supplier_work["to_activate"] if row["ready_to_activate"]],
        ),
    ):
        sections.append(
            _section(
                key,
                title,
                "#/supplier-checks",
                [_row(row["id"], row["name"] or row["id"], f"#/supplier-checks?supplier={row['id']}") for row in rows],
            )
        )
    seen: set[str] = set()
    unique = []
    for s in sections:
        if s["key"] in seen:
            continue
        seen.add(s["key"])
        if not full:
            s["rows"] = s["rows"][:SHOWN]
        unique.append(s)
    shown = [s for s in unique if s["count"] > 0]
    mine = alerts.open_alerts(db, roles)
    flow = (
        _flow(db, today, next((x["count"] for x in unique if x["key"] == "restock"), 0)) if "Admin" in roles else None
    )
    return {
        "flow": flow,
        "roles": roles,
        "as_of": today.isoformat(),
        **(
            {"monthly_ppv": _monthly_ppv(db, today)}
            if full and {"Approver", "Finance"}.intersection(roles) and can_anywhere(db, ctx.user_id, "price.view")
            else {}
        ),
        "sections": shown,
        **({"scopes": _work_scopes(db, ctx.user_id)} if full else {}),
        "total": sum(s["count"] for s in shown),
        "alerts": [
            {
                "id": a["id"],
                "severity": a["severity"],
                "title": a["title"],
                "detail": a["detail"],
                "link": a["link"],
                "rule": a["rule"],
                "since": a["opened_at"].isoformat(),
            }
            for a in mine
        ],
    }


@router.get("/workspace/price-variance", dependencies=[Depends(require("price.view"))])
def workspace_price_variance(db: Db, ctx: Ctx) -> dict[str, Any]:
    return _monthly_ppv(db, business_today())


def _monthly_ppv(db: Session, today: date) -> dict[str, Any]:
    figure = price_measures.monthly_ppv(db, today)
    has_data = db.execute(
        text(
            "select exists (select 1 from price_measure where measure = 'ppv' and period = :period and on_date <= :today)"
        ),
        {"period": today.strftime("%Y-%m"), "today": today},
    ).scalar_one()
    return {**figure, "has_data": has_data}


@router.get("/purchase-orders/{no}/price-variance", dependencies=[reads("orders_read")])
def order_price_variance(no: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    if not Reader(db, ctx.user_id).can_read("po", no):
        raise refused("po.create", "po.approve")
    return price_measures.order_preview(db, no)


@router.get("/invoices/{no}/price-variance")
def invoice_price_variance(no: str, db: Db, ctx: Ctx) -> dict[int, price_measures.Variance]:
    # an invoice permission, or the buyer who may decide this invoice's price hold (the page they are sent to)
    if not any(can_anywhere(db, ctx.user_id, a) for a in INVOICES) and not invoice_api.can_decide_price_on(
        db, ctx.user_id, no
    ):
        raise refused(*INVOICES)
    return price_measures.invoice_preview(db, no, business_today())


@router.get("/rfqs/{no}/selection-explanation", dependencies=[reads("quotations")])
def rfq_selection_explanation(no: str, db: Db, ctx: Ctx) -> dict[int, dict[str, Any]]:
    if not Reader(db, ctx.user_id).has("rfq", no, *QUOTATIONS, *CONTRACTS):
        raise refused(*QUOTATIONS)
    try:
        comparison = quotes.comparison_as_shown(db, no, business_today(), explain=True)
    except quotes.QuoteError as exc:
        raise HTTPException(404, str(exc)) from None
    return selection_rule.shown_explanations(db, comparison)


@router.get("/rfqs/{no}/award-orders", dependencies=[reads("quotations"), reads("orders_read")])
def rfq_award_orders(no: str, db: Db, ctx: Ctx, line: Annotated[list[int], Query()]) -> dict[str, Any]:
    reader = Reader(db, ctx.user_id)
    if not reader.has("rfq", no, *QUOTATIONS, *CONTRACTS):
        raise refused(*QUOTATIONS)
    rows = _rows(
        db,
        "select a.id, s.po_no, p.acknowledged_version = p.version as acknowledged "
        "from award a join rfq_line l on l.rfq_no = a.rfq_no and l.line_no = a.rfq_line_no "
        "left join po_line_source s on s.source_ref = a.quote_no and s.request_no = l.request_no "
        "and s.request_line_no = l.request_line_no and s.status <> 'cancelled' "
        "left join po p on p.no = s.po_no "
        "where a.rfq_no = :no and a.rfq_line_no = any(:lines) and a.status = 'final' and a.lapsed_at is null "
        "and not a.conditional "
        "order by a.id, s.po_no",
        no=no, lines=line,
    )  # fmt: skip
    numbers = {row["po_no"]: bool(row["acknowledged"]) for row in rows if row["po_no"]
               and reader.can_read("po", row["po_no"])}  # fmt: skip
    return {
        "ready": bool(rows) and all(row["po_no"] in numbers for row in rows),
        "orders": [
            {**decision_followup.order_next(db, number), "acknowledged": acknowledged}
            for number, acknowledged in numbers.items()
        ],
    }


def _approver_proposals_only(db: Session, user_id: int, role: str, roles: list[str]) -> list[dict[str, Any]]:
    """A role that is not an approver may still hold the right to approve some proposals (for example a buyer sends RFQs)."""
    if "Approver" in roles:
        return []
    return [
        s
        for s in _approver(db, user_id, None)
        if s["key"] in {"rfq_sends", "payment_runs", "releases", "suppliers", "variances"}
    ]


@router.get("/decisions")
def decisions_inbox(db: Db, ctx: Ctx) -> dict[str, Any]:
    """Everything waiting for a decision from this person, oldest first: approvals, proposals, awards, checks, services."""
    today, calendar = business_today(), reference.calendar_for(db)
    data = decisions.inbox(db, ctx.user_id, today, calendar)
    data["items"].extend(_bill_decisions(db, ctx.user_id))
    if can_anywhere(db, ctx.user_id, "payment.approve"):
        data["items"].extend(
            {
                "kind": "payment_run.approve",
                "kind_label": "Payment run",
                "record": r["id"],
                "what": r["id"],
                "link": f"#/payments/{r['id']}",
                "value": r["total"],
                "due": r["run_date"],
                "detail": "Scheduled bank run awaiting approval",
                "age_days": 0,
            }
            for r in payment_api.list_runs(db, ctx, mine=True)
        )
    # These work items need the store's grant at the request's place and department.
    checks = {item["record"] for item in data["items"] if item["kind"] == "store_check"}
    if checks:
        allowed = {
            row["no"]
            for row in _rows(
                db,
                "select c.no, m.location_code, m.department_code from stock_check c "
                "join material_request m on m.no = c.mr_no where c.no = any(:checks)",
                checks=sorted(checks),
            )
            if can(db, ctx.user_id, "material.manage", location=row["location_code"], department=row["department_code"])
        }
        data["items"] = [
            item for item in data["items"] if item["record"] not in checks - allowed or item["kind"] != "store_check"
        ]
    _decision_documents(db, ctx.user_id, data["items"])
    owner = _rows(db, "select display_name from user_profile where user_id = :u", u=ctx.user_id)
    grouped: dict[str, dict[str, Any]] = {}
    for item in data["items"]:
        item["owner"] = owner[0]["display_name"] if owner else None
        group = grouped.setdefault(item["kind"], {"kind": item["kind"], "kind_label": item["kind_label"], "count": 0})
        group["count"] += 1
    data["total"] = len(data["items"])
    data["by_kind"] = sorted(grouped.values(), key=lambda g: (-g["count"], g["kind_label"]))
    data["items"].sort(key=lambda item: (-item["age_days"], item["kind"], item["record"]))
    return data


def _bill_decisions(db: Session, uid: int) -> list[dict[str, Any]]:
    reader = Reader(db, uid)
    return [
        {
            "kind": r["kind"],
            "kind_label": "Bill authorisation" if r["kind"] == "invoice_authorise" else "Bill approval",
            "record": r["no"],
            "what": r["no"],
            "detail": r["title"],
            "value": str(round_money(r["total"])),
            "link": f"#/invoices/{r['no']}",
            "age_days": 0,
            "since": r["created_at"].isoformat(),
        }
        for r in _rows(
            db,
            "select distinct on (i.no, t.kind) i.no, t.kind, t.title, t.created_at, i.total "
            "from task t join invoice i on i.no = t.payload->>'invoice_no' "
            "where t.assignee = :u and t.status in ('open', 'overdue') and "
            "((t.kind = 'invoice_authorise' and i.status = 'awaiting_authorisation') "
            "or (t.kind = 'invoice_approve' and i.status = 'awaiting_approval')) order by i.no, t.kind, t.created_at",
            u=uid,
        )
        if reader.can_read("invoice", r["no"])
    ]


def _decision_documents(db: Session, uid: int, items: list[dict[str, Any]]) -> None:
    proposals = {item["proposal_id"]: item for item in items if item.get("proposal_id") is not None}
    if not proposals:
        return
    reader = Reader(db, uid)
    for row in _rows(
        db,
        """
        select p.id, p.action, p.payload, p.document, i.no as invoice, i.total
        from proposal p left join invoice i on p.action = 'invoice.release_block' and i.no = p.payload->>'invoice'
        where p.id = any(:ids)
        """,
        ids=list(proposals),
    ):
        item = proposals[row["id"]]
        subject = exceptions.proposal_subject(row["action"], row["payload"] or {})
        if not subject and row["document"]:
            document = str(row["document"]).split("?", 1)[0].rsplit("/", 1)[-1]
            subject = document if document and document[0].isalpha() and "-" in document else None
        if subject:
            item["subject"] = subject
        item["record"] = subject or item.get("subject") or item["kind_label"]
        if item["link"] == "#/decisions":
            item["link"] = f"#/decisions?proposal={row['id']}"
        if item["kind"] == "invoice.release_block":
            if row["total"] is not None and reader.can_read("invoice", row["invoice"]):
                item["value"] = str(round_money(row["total"]))
        elif subject and item["kind"] == "rfq.send" and reader.has("rfq", subject, "rfq.send"):
            item["link"] = f"#/rfqs/{quote(subject, safe='')}"
        elif subject and item["kind"] == "po.accept_variance" and reader.can_read("po", subject):
            item["link"] = f"#/purchase-orders/{quote(subject, safe='')}"


@router.get(
    "/workspace/monthly-budget", dependencies=[Depends(require_any("budget.view", "budget.manage", "reports.view"))]
)
def monthly_budget(db: Db, ctx: Ctx) -> dict[str, Any]:
    """Posted actuals against the current month's budget, limited to the places the viewer covers."""
    actions = ("budget.view", "budget.manage")
    if any(can(db, ctx.user_id, action) for action in actions):
        places = None
    elif any(can_anywhere(db, ctx.user_id, action) for action in actions):
        places = sorted(_figure_places(db, ctx.user_id, actions, None))
    else:
        places = observation.manager_locations(db, ctx.user_id, "reports.view")
    rows = _rows(
        db,
        """
        with limits as (
            select b.cost_centre_code, b.gl_code, coalesce(b.location_code, c.location_code) as location,
                   coalesce(sum(b.amount), 0) as budget
            from budget b left join cost_centre c on c.code = b.cost_centre_code
            where b.period = :period and (cast(:places as text[]) is null
                or coalesce(b.location_code, c.location_code) = any(:places))
            group by 1, 2, 3
        ), actual as (
            select gl_code, location_code, cost_centre_code, sum(amount) as spent
            from budget_use where part = 'spent' and period = :period
                and (cast(:places as text[]) is null or location_code = any(:places))
            group by 1, 2, 3
        )
        select b.location, b.cost_centre_code, b.gl_code, b.budget, coalesce(sum(a.spent), 0) as spent
        from limits b left join actual a on a.gl_code = b.gl_code
            and a.location_code is not distinct from b.location
            and (b.cost_centre_code is null or a.cost_centre_code = b.cost_centre_code)
        where b.cost_centre_code is null or not exists (
            select 1 from limits l where l.cost_centre_code is null and l.gl_code = b.gl_code
                and l.location is not distinct from b.location
        )
        group by 1, 2, 3, 4
        union all
        select a.location_code, a.cost_centre_code, a.gl_code, 0, a.spent
        from actual a where not exists (
            select 1 from limits b where b.gl_code = a.gl_code and b.location is not distinct from a.location_code
                and (b.cost_centre_code is null or b.cost_centre_code = a.cost_centre_code)
        )
        order by 1, 2, 3
        """,
        places=places,
        period=business_today().strftime("%Y-%m"),
    )
    return {
        "rows": [{**r, "spent": str(round_money(r["spent"])), "budget": str(round_money(r["budget"]))} for r in rows],
        "warn_pct": str(budget.warn_pct(db)),
    }


@router.get(
    "/workspace/delivery-risks",
    dependencies=[reads("orders_read"), Depends(require_any("reports.view", "po.approve"))],
)
def workspace_delivery_risks(db: Db, ctx: Ctx) -> list[dict[str, Any]]:
    """One entry per visible order with overdue goods or a late-supply case."""
    uid = ctx.user_id
    if can_anywhere(db, uid, "reports.view"):
        places = observation.manager_locations(db, uid, "reports.view")
    else:
        places = None if can(db, uid, "po.approve") else sorted(_figure_places(db, uid, ("po.approve",), None))
    today = business_today()
    overdue = {
        finding.subject_id: finding.title
        for finding in alerts.late_deliveries(alerts.Context(db, today, reference.calendar_for(db)))
    }
    promised_late: dict[str, str] = {}
    for case in supply_cases.listing(db):
        if places is None or case["location_code"] in places:
            promised_late.setdefault(case["po_no"], case["title"])
    risks = overdue | promised_late
    if not risks:
        return []
    return [
        {"no": row["no"], "supplier": row["supplier"], "reason": risks[row["no"]]}
        for row in _rows(
            db,
            """
            select p.no, coalesce(s.trade_name, s.legal_name) as supplier
            from po p join supplier s on s.code = p.supplier_code
            where p.no = any(:numbers) and (cast(:places as text[]) is null or p.ship_to_location = any(:places))
            order by p.no
            """,
            numbers=list(risks),
            places=places,
        )
    ]


@router.get("/workspace/automatic/{kind}/{ref:path}", dependencies=[Depends(activity_api.ACTIVITY_READ)])
def automatic_activity(kind: str, ref: str, db: Db, ctx: Ctx) -> list[dict[str, Any]]:
    """Show stored reasons for automatic actions on this readable record."""
    kind = activity_api.ALIASES.get(kind, kind)
    record = activity_api._record(db, kind, ref) if kind in activity_api.RECORDS else None  # noqa: SLF001
    if record is None:
        raise HTTPException(404, "Record not found")
    if not activity_api._can_read(Reader(db, ctx.user_id), ctx, record):  # noqa: SLF001
        raise refused(*activity_api.RECORDS[kind].access)
    reasons = _rows(
        db,
        """
        select a.at, a.action, a.reason, case when a.action = 'po.touchless_check'
            then a.after->'checks' end as checks from audit_event a
        where nullif(trim(a.reason), '') is not null
          and (
              (a.entity = :kind and a.entity_id = :ref and a.action = any(:actions))
              or (:kind = 'stock_check' and a.entity = 'material_request'
                  and a.action = 'stock_check.confirm' and a.after->>'check' = :ref)
              or (:kind = 'po' and a.entity = 'po' and a.entity_id = :ref and a.action = 'po.touchless_check'
                  and a.after->>'touchless' = 'true' and exists (
                      select 1 from autonomy_outcome o where o.ref = :ref and o.auto and o.decision_type = 'po.issue'
                  ))
          )
          and (a.actor_type in ('rule', 'agent')
              or (a.actor_type = 'service' and a.actor_id in ('autopilot', 'touchless', 'supplier-comms')))
        union all
        select distinct on (l.id, p.phase) p.occurred_at as at, l.action || '.' || p.phase, l.reason_text, l.checks
        from autopilot_log l
        join autopilot_log p on p.case_key = l.case_key and p.action = l.action
          and (p.evidence->>'decision_log_id' = l.id::text or p.attempt_key = 'phase:' || l.id::text || ':' || p.phase)
        where l.subject_type = :kind and l.subject_ref = :ref and l.phase = 'decision' and l.decision = 'allow'
          and p.phase in ('queued', 'committed', 'sent') and nullif(trim(l.reason_text), '') is not null
        """,
        kind=kind,
        ref=ref,
        actions=[*activity_api.EVENTS, "po.promised_date_change", "po.commitment", "po.supplier_amendment"],
    )
    for reason in reasons:
        facts = []
        for check in reason.pop("checks") or []:
            if check.get("passed") and check.get("test") in {
                "touchless.value",
                "touchless.contract",
                "touchless.budget",
            }:
                facts.append(check["detail"])
            if check.get("status") != "pass":
                continue
            evidence = check["evidence"]
            if check["code"] in {"over_limit_po", "over_limit_request"} and evidence.get("limit") is not None:
                facts.append(f"Within the {format_inr(Decimal(evidence['limit']))} limit")
            if check["code"] == "contract_no_room":
                facts.extend(f"contract {row['ref']}" for row in evidence.get("contract", []) if row.get("ref"))
            if check["code"] == "duplicate":
                facts.append("duplicate check clear")
        if facts:
            reason["reason"] = ", ".join(facts)
    return sorted(reasons, key=lambda row: (row["at"], row["action"]))


@router.get("/decisions/mine", dependencies=[Depends(require("track.view"))])
def decided_by_me(
    db: Db, ctx: Ctx, limit: Annotated[int, Query(ge=1, le=50)] = 20, offset: Annotated[int, Query(ge=0)] = 0
) -> dict[str, Any]:
    """Actual decisions made by this login, with their current destination."""
    items = decision_followup.mine(db, ctx.user_id, limit=limit + 1, offset=offset)
    return {"items": items[:limit], "next_offset": offset + limit if len(items) > limit else None}


@router.get("/control-tower", dependencies=[reads("control_tower")])
def control_tower_summary(db: Db, ctx: Ctx, location: str | None = None, min_age: int | None = None) -> dict[str, Any]:
    today, calendar = business_today(), reference.company_calendar(db)
    places = control_tower.places_for(db, ctx.user_id, location)
    if min_age is None:
        return control_tower.tower(db, today, calendar, location, places)
    return {"rows": control_tower.stuck_cases(db, today, calendar, min_age, location, ctx.user_id, places)}


@router.get("/control-tower/{stage}", dependencies=[reads("control_tower")])
def control_tower_stage(
    db: Db,
    ctx: Ctx,
    stage: str,
    bucket: str | None = None,
    location: str | None = None,
    approval_summary: bool = False,
) -> dict[str, Any]:
    if stage not in {k for k, _ in control_tower.STAGES}:
        raise HTTPException(404, "Not found")
    if bucket and bucket not in BUCKETS:
        raise HTTPException(422, f"bucket must be one of {', '.join(BUCKETS)}")
    title = dict(control_tower.STAGES)[stage]
    places = control_tower.places_for(db, ctx.user_id, location)
    rows = control_tower.drill(
        db, stage, business_today(), reference.company_calendar(db), bucket, location, places=places
    )
    if approval_summary:
        summaries = control_tower.approval_summaries(db, stage, ctx.user_id, [row["id"] for row in rows])
        for row in rows:
            row["approval_summary"] = summaries.get(row["id"])
    return {"stage": stage, "title": title, "rows": rows}


@router.get("/exceptions")
def exception_list(db: Db, ctx: Ctx, kind: str | None = None, mine: bool = False) -> dict[str, Any]:
    """Everything stuck that needs a person, as far as this login may see it, oldest first; one kind, or only their own."""
    if kind and kind not in exceptions.KINDS:
        raise HTTPException(422, f"kind must be one of {', '.join(exceptions.KINDS)}")
    today = business_today()
    rows = exceptions.for_user(db, ctx.user_id, today, reference.calendar_for(db), kind=kind, mine=mine)
    return {
        "as_of": today.isoformat(),
        "kinds": [{"key": k, "title": t} for k, t in exceptions.KINDS.items()],
        "areas": [{"key": k, "title": t} for k, t in exceptions.AREAS.items()],
        "rows": rows,
    }


@router.get("/kpis", dependencies=[reads("control_tower")])
def kpis(db: Db, ctx: Ctx) -> dict[str, Any]:
    return control_tower.kpis(db, reference.calendar_for(db))


def _figure_places(db: Session, uid: int, actions: tuple[str, ...], location: str | None) -> set[str]:
    return {
        row["code"]
        for row in _rows(db, "select code from location")
        if (location is None or row["code"] == location)
        and any(can(db, uid, action, location=row["code"]) for action in actions)
    }


@router.get(
    "/workspace/purchasing-figures",
    dependencies=[Depends(require_any("reports.view", "po.create", "po.send", "po.approve"))],
)
def workspace_purchasing_figures(
    db: Db,
    ctx: Ctx,
    start: date,
    end: date,
    location: str | None = None,
    top_suppliers: bool = False,
    automatic_orders: bool = False,
) -> dict[str, Any]:
    if start > end:
        raise HTTPException(422, "Start date must be on or before the end date")
    reporting = can_anywhere(db, ctx.user_id, "reports.view")
    if reporting:
        places = observation.manager_locations(db, ctx.user_id, "reports.view")
        if location is not None:
            places = [location] if places is None or location in places else []
    else:
        actions = ("po.create", "po.send", "po.approve")
        places = (
            None
            if not location and any(can(db, ctx.user_id, action) for action in actions)
            else sorted(_figure_places(db, ctx.user_id, actions, location))
        )
    if automatic_orders:
        numbers = sorted({row["no"] for row in placed_lines(db, places, start, end)})
        rows = _rows(
            db,
            """
            select p.no, s.trade_name, s.legal_name, p.sent_at,
                exists (
                    select 1 from audit_event a where a.entity = 'po' and a.entity_id = p.no
                      and a.action = 'po.send' and (a.actor_type = 'rule'
                          or (a.actor_type = 'service' and a.actor_id = 'autopilot'))
                ) as automatic
            from po p join supplier s on s.code = p.supplier_code where p.no = any(:numbers)
            order by p.sent_at desc nulls last, p.no
            """,
            numbers=numbers,
        )
        ratio = share(sum(row["automatic"] for row in rows), len(rows))
        return {"rows": rows, "share": str(ratio) if ratio is not None else None}
    return control_tower.purchasing_figures(
        db, places, start, end, top_suppliers=top_suppliers and reporting, breakdown=reporting
    )


@router.get("/workspace/report-download", dependencies=[Depends(require("reports.view"))])
def workspace_report_download(db: Db, ctx: Ctx, start: date, end: date) -> Response:
    if start > end:
        raise HTTPException(422, "Start date must be on or before the end date")
    places = observation.manager_locations(db, ctx.user_id, "reports.view")
    figures = control_tower.purchasing_figures(db, places, start, end)
    book = openpyxl.Workbook(write_only=True)
    summary = book.create_sheet("Overview")
    summary.append(["From", start, "To", end])
    summary.append(["Spend before GST", Decimal(figures["spend"]) if figures["spend"] is not None else None])
    summary.append(["Orders placed", figures["orders"]])
    summary.append(["Hands-off orders", figures["touchless"]])
    summary.append(["Hands-off order share (%)", figures["touchless_pct"]])
    summary.append(["On-time delivery (%)", figures["on_time_pct"]])
    summary.append(["Spend on contract (%)", figures["contract_pct"]])
    for name, group, title in (
        ("spend", "category", "Spend by category"),
        ("spend", "supplier", "Top suppliers"),
        ("savings", "category", "Savings"),
        ("supplier-performance", "category", "Supplier performance"),
        ("cycle-times", "category", "Cycle time"),
    ):
        data = reports.report(db, ctx.user_id, name, start, end, group)
        sheet = book.create_sheet(title)
        sheet.append(["From", start, "To", end])
        if data["rows"]:
            columns = list(data["rows"][0])
            sheet.append([key.replace("_", " ").title() for key in columns])
            for row in data["rows"]:
                cells = []
                for key in columns:
                    value = row[key]
                    cell = WriteOnlyCell(sheet, value=value)
                    if isinstance(value, str):
                        cell.data_type = "s"
                    cells.append(cell)
                sheet.append(cells)
        else:
            sheet.append(["No data yet"])
    buffer = BytesIO()
    book.save(buffer)
    return Response(
        buffer.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=procurement-report.xlsx"},
    )


@router.get("/workspace/supplier-figures", dependencies=[reads("suppliers")])
def workspace_supplier_figures(db: Db, ctx: Ctx, supplier: str | None = None) -> dict[str, Any]:
    return supplier_workspace.directory(db, business_today(), supplier)


@router.get("/workspace/stock-cover", dependencies=[reads("stock_read")])
def workspace_stock_cover(
    db: Db, ctx: Ctx, location: str | None = None, item: str | None = None, restock: bool = False
) -> dict[str, Any]:
    actions = ("stock.view", "master.view", "material.manage", "replenishment.run", "grn.create")
    places = _figure_places(db, ctx.user_id, actions, location)
    today = business_today()
    data = control_tower.stock_cover(db, today, places, item)
    if item and places:
        data["movements"] = control_tower.stock_movements(db, today, places, item)
    if item and restock and location is not None and location in places:
        department = drafts.planning_department(db)
        if any(
            can(db, ctx.user_id, action, location=location, department=department)
            for action in ("material.manage", "replenishment.run")
        ):
            plans, _ = replenishment.plan(db, today, location=location, restock=replenishment.Restock({location}))
            data["restock"] = next(
                (
                    {
                        "need_by": line.need_by,
                        "price_basis": line.est_source,
                        "estimate": str(line.value),
                        "route": plan.route,
                    }
                    for plan in plans
                    for line in plan.lines
                    if line.item_code == item
                ),
                None,
            )
    return data


@router.get("/workspace/quality-figures", dependencies=[Depends(require("grn.inspect"))])
def workspace_quality_figures(db: Db, ctx: Ctx, location: str | None = None) -> dict[str, Any]:
    places = _figure_places(db, ctx.user_id, ("grn.inspect",), location)
    return control_tower.quality_figures(db, business_today(), places)


@router.get("/workspace/item-usage", dependencies=[Depends(require("master.view"))])
def workspace_item_usage(item: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    active = _rows(
        db,
        """
        with current_bom as (
            select distinct on (parent_item_code) id, parent_item_code
            from bom
            where status = 'active' and effective_from <= :today and (effective_to is null or effective_to >= :today)
            order by parent_item_code, version desc
        )
        select distinct b.parent_item_code as item_code, i.name as item_name, l.line_no, l.qty_per, l.uom
        from current_bom b join bom_line l on l.bom_id = b.id join item i on i.code = b.parent_item_code
        where l.component_item_code = :item order by i.name, b.parent_item_code, l.line_no
        """,
        today=business_today(),
        item=item,
    )
    return {"parents": [{**row, "qty_per": str(row["qty_per"])} for row in active]}


# ---- cases: the engine re-checks, the person reassigns, the administrator runs a failed job again ------------


def _case_error(exc: Exception) -> HTTPException:
    message = str(exc)
    if "reason is needed" in message or "note is needed" in message or "handled_otherwise" in message:
        return HTTPException(422, message)
    return HTTPException(409, message)


@router.post("/cases/{task_id}/recheck")
def recheck_case(task_id: int, db: Db, ctx: Ctx) -> dict[str, Any]:
    """Run the row's source again: gone means resolved; still stuck is refused with its reason (5.5)."""
    try:
        return {"resolution": exception_cases.recheck(db, ctx.slug, task_id)}
    except exception_cases.CaseError as exc:
        raise _case_error(exc) from None


@router.post("/cases/{task_id}/reassign")
def reassign_case(task_id: int, payload: dict[str, Any], db: Db, ctx: Ctx) -> dict[str, Any]:
    try:
        to = int(str(payload.get("to")))
    except (TypeError, ValueError):
        raise HTTPException(422, "to must be a login id") from None
    try:
        return exception_cases.reassign(db, ctx.slug, task_id, to, str(payload.get("reason") or ""), ctx.user_id)
    except exception_cases.CasePermission as exc:
        raise HTTPException(403, str(exc)) from None
    except exception_cases.CaseError as exc:
        raise _case_error(exc) from None


@router.get("/cases/{task_id}/candidates")
def case_candidates(task_id: int, db: Db, ctx: Ctx) -> list[dict[str, Any]]:
    """The people who may take the case."""
    case = db.execute(text("select assignee, escalation_chain from task where id = :i"), {"i": task_id}).first()
    if case is None:
        raise HTTPException(404, "Not found")
    me = org_code_of(db, ctx.user_id)
    chain = [int(x) for x in (case[1] or [])]
    assignee_id = int(case[0]) if case[0] is not None else None
    if assignee_id != ctx.user_id and ctx.user_id not in chain and me is not None:
        from p2p.platform import permissions  # noqa: PLC0415

        if "audit.view" not in permissions.granted(db, ctx.user_id):
            raise HTTPException(403, "only the assignee or a person above them may see the candidates")
    return exception_cases.candidates(db, task_id)


@router.post("/cases/{task_id}/requeue")
def requeue_case(
    task_id: int, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("admin.settings"))]
) -> dict[str, Any]:
    """Run a failed job again (5.4)."""
    try:
        return exception_cases.requeue(db, task_id, ctx.user_id)
    except exception_cases.CaseError as exc:
        raise _case_error(exc) from None


@router.post("/cases/{task_id}/close")
def close_case(task_id: int, payload: dict[str, Any], db: Db, ctx: Ctx) -> dict[str, Any]:
    """A failed email a person handled otherwise; an exception case is never closed by hand (OP-12)."""
    try:
        return {
            "resolution": exception_cases.close_email_failed(
                db, task_id, str(payload.get("outcome") or ""), str(payload.get("note") or ""), ctx.user_id
            )
        }
    except exception_cases.CaseError as exc:
        raise _case_error(exc) from None


@router.get("/alerts")
def my_alerts(db: Db, ctx: Ctx) -> list[dict[str, Any]]:
    roles = _roles(db, ctx.user_id)
    return [
        {
            "id": a["id"],
            "rule": a["rule"],
            "severity": a["severity"],
            "title": a["title"],
            "detail": a["detail"],
            "link": a["link"],
            "since": a["opened_at"].isoformat(),
            "times_opened": a["times_opened"],
        }
        for a in alerts.open_alerts(db, roles)
    ]


@router.post("/alerts/run")
def run_alerts(db: Db, ctx: Ctx) -> dict[str, Any]:
    """Run the alert rules now (an administrator or a buyer). The worker also runs them every morning."""
    if not (can_anywhere(db, ctx.user_id, "admin.settings") or can_anywhere(db, ctx.user_id, "rfq.send")):
        raise refused("admin.settings", "rfq.send")
    done = alerts.run(db, ctx.slug)
    alerts.schedule(ctx.slug)  # the daily run keeps itself going once it has started
    return {"opened": done.opened, "resolved": done.resolved, "open": done.open_now, "failed_rules": done.failed_rules}


_ = working_days_between
