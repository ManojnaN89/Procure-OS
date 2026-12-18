"""The API behind the Procure-OS interface (ui/).

The interface was built for a single-company demo and expects particular response shapes. This module gives it those
shapes from the platform's own data, behind the platform's login, so the screens keep their look and behaviour while the
data comes from the real services. Pages whose services are not built yet return empty lists.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

import jwt
from fastapi import APIRouter, Depends, HTTPException, Query, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import ai_feed, assistant, assistant_records, assistant_stock, autonomy, autopilot, intake
from p2p.ai_steps.gateway import Gateway
from p2p.approvals import budget, deputies, order_evidence
from p2p.approvals import outcome as request_outcome
from p2p.approvals import rules as approval_rules
from p2p.approvals import workflow as approvals
from p2p.formulas import boards as board_rules
from p2p.formulas import quantities as input_rules
from p2p.formulas import selection, sender_auth
from p2p.formulas.calendar import IST, BusinessCalendar, business_now, business_today
from p2p.formulas.comparison import landed_cost
from p2p.formulas.contracts import ContractUse
from p2p.formulas.deliveries import line_due, next_due, working_days_late
from p2p.formulas.kpis import working_days_between
from p2p.formulas.money import format_qty, round_money
from p2p.formulas.orders import current_gst_rate
from p2p.formulas.scope import label as scope_label
from p2p.formulas.scoring import risk_level
from p2p.formulas.sourcing import cap_reply_due
from p2p.formulas.suppliers import LABELS
from p2p.formulas.words import count
from p2p.invoices import tolerances, track
from p2p.invoices.trace import STAGES, People
from p2p.masters import categories, regions, supplier_status
from p2p.masters import prospects as prospect_rules
from p2p.masters import suppliers as master_suppliers
from p2p.orders import (
    autopilot_release,
    confirmation,
    dispatch,
    dispatch_notes,
    line_view,
    manual_reminders,
    presentation,
    quotes,
    short_award,
    supplier_links,
    versions,
)
from p2p.orders import contracts as contract_usage
from p2p.orders import document as order_document
from p2p.orders import service as _order_service  # noqa: F401 - registers the price-variance proposal executor
from p2p.orders import workflow as po_workflow
from p2p.platform import (
    audit,
    decision_followup,
    input_policy,
    notifications,
    po_delivery,
    quote_api,
    ratelimit,
    reference,
    routing,
    settings,
    sod,
    sod_rules,
    worker,
)
from p2p.platform import files as file_store
from p2p.platform.permissions import (
    CONTRACTS,
    ORDER_PAGE,
    QUOTATIONS,
    SCREENS,
    WORDS,
    PermissionDenied,
    can,
    can_any,
    can_anywhere,
    need,
    need_any,
    need_screen,
    reads,
    refused,
    require,
    require_any,
)
from p2p.platform.read_memo import reading_once
from p2p.platform.request_reads import MINE as _REQUEST_MINE
from p2p.platform.request_reads import RequestReader, decision_reason
from p2p.platform.rows import rows as _rows
from p2p.platform.tokens import decode_access_token
from p2p.receiving import goods, handoff, transfers
from p2p.receiving.kinds import service_lines
from p2p.receiving.stock import (
    SafetyStockError,
    StockError,
    StockLine,
    count_auto_limit,
    post_issue,
    request_count,
    stock_levels,
)
from p2p.requests import (
    buying_list,
    combining,
    demand_list,
    demand_sources,
    drafts,
    duplicates,
    estimates,
    jobs,
    lifecycle,
    progress,
    replenishment,
    request_page,
    reservation,
)
from p2p.requests import structure as request_structure
from p2p.sourcing import autopilot_buying, award_approval, line_scope, price_history, quote_sheet, replies, rfq_document
from p2p.sourcing import documents as supplier_documents
from p2p.sourcing import jobs as sourcing_jobs
from p2p.sourcing import prospects as rfq_prospects
from p2p.sourcing import service as sourcing
from p2p.suppliers import scoring

router = APIRouter(prefix="/api", tags=["ui"])
sockets = APIRouter(tags=["ui"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]

DEFAULT_SETTINGS: dict[str, str] = {
    "exception_flag_threshold_pct": "30",
    "stale_requisition_days": "3",
    "contract_expiring_days": "30",
    "signal_check_interval_minutes": "2",
    "risk_score_medium_cutoff": "25",
    "risk_score_high_cutoff": "55",
    "currency_preset": "INR",
    "launch_in_focus_mode": "false",
    "cutover_not_applicable": "false",
    "auto_replenishment": "false",
    "replenishment_department": "",
    "rfq_supplier_count": "3",
    assistant.SWITCH_SETTING: "true",
    "sourcing_mode": "compare",
    "score_weight_price": "40",
    "score_weight_delivery": "40",
    "score_weight_quality": "20",
    "duplicate_window_days": "14",
}
BOOLEAN_SETTINGS = {"launch_in_focus_mode", "auto_replenishment", assistant.SWITCH_SETTING, "cutover_not_applicable"}
TEXT_SETTINGS = {"replenishment_department", "sourcing_mode"}
CURRENCIES = {"INR", "USD", "EUR", "GBP"}


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value else None


# ---- settings ---------------------------------------------------------------------------------


def all_settings(db: Session) -> dict[str, str]:
    stored = {
        r[0]: r[1]
        for r in db.execute(
            text("select key, value from app_setting where key <> :internal"), {"internal": autonomy.PENDING_STOP}
        )
    }
    return {**DEFAULT_SETTINGS, **stored}


@router.get("/settings")
def get_settings(db: Db, ctx: Ctx) -> dict[str, str]:
    today = business_today()
    policy = input_policy.load(db)
    return {
        **all_settings(db),
        "as_of": today.isoformat(),
        "earliest_invoice_date": policy.earliest_invoice(today).isoformat(),
        "max_input_quantity": format_qty(policy.max_qty),
        "invoice_release_reason_min": str(policy.release_reason_min),
        "payment_window_max": str(input_policy.PAYMENT_WINDOW_MAX),
        "count_auto_value": format_qty(count_auto_limit(db)),
        "supplier_price_buyer_pct": format_qty(confirmation.buyer_price_tolerance(tolerances.in_force(db, today))),
    }


def _setting_problem(db: Session, key: str, value: str) -> str | None:
    """Why a value cannot be saved for this setting, or None."""
    if key == "currency_preset" and value != "INR":
        return "currency_preset: amounts are always shown in rupees (INR)"
    if key in BOOLEAN_SETTINGS and value not in ("true", "false"):
        return f"{key}: choose on or off"
    if key == "sourcing_mode" and value not in ("compare", "best_vendor"):
        return "sourcing_mode: choose Compare quotations or Order from the best-scored vendor"
    if (
        key == "replenishment_department"
        and value
        and not db.execute(text("select 1 from department where code = :c"), {"c": value}).first()
    ):
        return f"replenishment_department: there is no department with the code {value}"
    if (
        key != "currency_preset"
        and key not in BOOLEAN_SETTINGS | TEXT_SETTINGS
        and not value.replace(".", "", 1).isdigit()
    ):
        return f"{key}: must be a number"
    return None


@router.post("/settings", response_model=None)
def update_settings(
    payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("admin.settings"))]
) -> dict[str, Any] | JSONResponse:
    """Save the main app's settings; an unknown setting or a bad value saves nothing (422, with why)."""
    unknown = [k for k in payload if k not in DEFAULT_SETTINGS]
    problem = (
        f"Unknown {'setting' if len(unknown) == 1 else 'settings'}: {', '.join(unknown)}"
        if unknown
        else next((p for k, v in payload.items() if (p := _setting_problem(db, k, str(v)))), None)
    )
    if problem:
        return JSONResponse({"error": problem}, status_code=422)
    current = all_settings(db)
    for key, value in payload.items():
        value = str(value)
        db.execute(
            text(
                "insert into app_setting (key, value) values (:k, :v) "
                "on conflict (key) do update set value = :v, updated_at = now()"
            ),
            {"k": key, "v": value},
        )
        if current.get(key) != value:  # every change says who made it and what it was before
            audit.record(
                db,
                sod.user(ctx.user_id),
                "setting.change",
                "app_setting",
                key,
                before={"value": current.get(key)},
                after={"value": value},
            )
    db.commit()
    if str(payload.get("auto_replenishment")) == "true":
        jobs.schedule(ctx.slug)
    return {"updated": list(payload)}


# ---- notifications (alerts) -------------------------------------------------------------------

_NOTIFICATION_RECIPIENT = "(user_id = :u or user_id is null)"
# A notice about a task is open only while the task is: one already decided is not counted or listed.
_NOTICE_OPEN = (
    "not resolved and not (related_type = 'task' and exists ("
    "select 1 from task t where t.id::text = notification.related_id and t.status in ('done', 'cancelled')))"
)


def _notification(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": r["id"],
        "type": r["kind"],
        "severity": r["severity"],
        "message": r["title"],
        "detail": r["body"],
        "related_type": r["related_type"],
        "related_id": r["related_id"],
        "link": r["link"],
        "read": r["read_at"] is not None,
        "resolved": r["resolved"],
        "created_at": _iso(r["created_at"]),
        "resolved_at": _iso(r["resolved_at"]),
    }


@router.get("/notifications")
def list_notifications(
    db: Db,
    ctx: Ctx,
    unread_only: bool = False,
    unresolved_only: bool = True,
    type: str | None = None,
    severity: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    where = [_NOTIFICATION_RECIPIENT]
    if unread_only:
        where.append("read_at is null")
    if unresolved_only:
        where.append(_NOTICE_OPEN)
    if type:
        where.append("kind = :type")
    if severity:
        where.append("severity = :severity")
    rows = _rows(
        db,
        f"select * from notification where {' and '.join(where)} order by id desc limit :n",  # noqa: S608
        u=ctx.user_id,
        type=type,
        severity=severity,
        n=min(limit, 200),
    )
    return [_notification(r) for r in rows]


@router.get("/notifications/unread-count")
def unread_count(db: Db, ctx: Ctx) -> dict[str, int]:
    n = db.execute(
        text(
            f"select count(*) from notification where {_NOTIFICATION_RECIPIENT} and read_at is null and {_NOTICE_OPEN}"  # noqa: S608
        ),
        {"u": ctx.user_id},
    ).scalar_one()
    return {"count": int(n)}


@router.post("/notifications/{notification_id}/read", response_model=None)
def mark_read(notification_id: int, db: Db, ctx: Ctx) -> dict[str, Any] | JSONResponse:
    if notifications.mark_read(db, ctx.user_id, notification_id):
        return {"id": notification_id, "read": True}
    return JSONResponse({"error": "Notification not found"}, status_code=404)  # the screens read `error`


@router.post("/notifications/{notification_id}/resolve")
def mark_resolved(notification_id: int, db: Db, ctx: Ctx) -> dict[str, Any]:
    if notifications.dismiss(db, ctx.user_id, notification_id):
        return {"id": notification_id, "resolved": True}
    return {"error": "Notification not found"}


@router.get("/briefing")
def briefing(db: Db, ctx: Ctx) -> dict[str, Any]:
    rows = _rows(
        db,
        f"select * from notification where {_NOTIFICATION_RECIPIENT} and not resolved order by id",  # noqa: S608
        u=ctx.user_id,
    )
    rank = {"high": 0, "medium": 1, "low": 2}
    ranked = sorted(rows, key=lambda r: (rank.get(r["severity"], 3), r["id"]))
    counts = {"high": 0, "medium": 0, "low": 0}
    for r in rows:
        counts[r["severity"]] += 1
    return {
        "signals": [_notification(r) for r in ranked[:5]],
        "top_priority_signal": _notification(ranked[0]) if ranked else None,
        "signal_counts": counts,
        "total_unresolved": len(rows),
        "total_spend": _ordered_value(db) if can_any(db, ctx.user_id, *SCREENS["dashboard"]) else None,
    }


# ---- the agent trail --------------------------------------------------------------------------

_TRAIL_KINDS = {"tool": None, "gate": "autonomy_gate", "wait": "awaiting_approval", "resume": "human_decision"}


def _trail_row(r: dict[str, Any]) -> dict[str, Any]:
    detail = r["detail"] or {}
    skill = _TRAIL_KINDS.get(r["kind"]) or r["name"] or r["kind"]
    return {
        "id": r["id"],
        "session_id": r["thread_id"],
        "agent": r["agent"],
        "skill": skill if r["kind"] == "tool" else f"{skill} ({r['name']})" if r["name"] else skill,
        "args": detail.get("args", {k: v for k, v in detail.items() if k not in ("result", "error")}),
        "result": detail.get("result", detail),
        "created_at": _iso(r["at"]),
    }


_TRAIL_SQL = (
    "select s.id, s.at, s.kind, s.name, s.detail, r.agent, r.thread_id from agent_step s join agent_run r on r.id = s.run_id "
    "where s.kind in ('tool', 'gate', 'wait', 'resume')"
)


@router.get("/trail")
def trail(
    db: Db, ctx: Ctx, session_id: str | None = None, agent: str | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    # Everything the company's agents did. The interface sends its chat session, but agents also work on their own: a
    # person reads the steps of their own runs in a session, the whole trail is for those who decide on agent work.
    whole = can_any(db, ctx.user_id, *SCREENS["trail"])
    if not session_id and not whole:
        need_screen(db, ctx.user_id, "trail")
    extra = (" and r.agent = :agent" if agent else "") + (" and r.thread_id = :sid" if session_id else "")
    extra += "" if whole else " and r.user_id = :me"
    params: dict[str, Any] = {k: v for k, v in (("agent", agent), ("sid", session_id)) if v}
    if not whole:
        params["me"] = ctx.user_id
    rows = _rows(db, f"{_TRAIL_SQL}{extra} order by s.id desc limit :n", n=min(limit, 500), **params)  # noqa: S608
    return [_trail_row(r) for r in rows]


# ---- the data pages: empty until their services exist ----------------------------------------


_ORDERED = "po.status not in ('draft', 'cancelled', 'rejected')"  # an order that is really on its way to the supplier


def _ordered_value(db: Session) -> str:
    return str(db.execute(text(f"select coalesce(sum(po.total), 0) from po where {_ORDERED}")).scalar_one())  # noqa: S608


@router.get("/dashboard")
def dashboard(db: Db, ctx: Ctx) -> dict[str, Any]:
    """The figures behind the Dashboard, counted from the real tables. What needs the signed-in person is in /api/workspace;
    where every case stands is in /api/control-tower. This is the company-wide picture: no figure here is invented."""
    by_status = {
        r["status"]: int(r["n"]) for r in _rows(db, "select status, count(*) as n from request group by status")
    }

    def count(sql: str) -> int:
        return int(db.execute(text(sql)).scalar_one())

    requests = {
        "draft_requisitions": by_status.get("draft", 0) + by_status.get("returned", 0),
        "pending_requisitions": by_status.get("submitted", 0),
        "approved_requisitions": by_status.get("approved", 0),
        "rejected_requisitions": by_status.get("rejected", 0),
    }
    if not can_any(db, ctx.user_id, *SCREENS["dashboard"]):
        return {**requests, "company_figures": False}  # orders, spend and invoices are for those who run the flow
    spend = {
        r["name"]: str(r["amount"])
        for r in _rows(
            db,
            "select coalesce(c.name, 'Other') as name, sum(round(l.qty * l.unit_price, 2)) as amount "  # noqa: S608
            "from po_line l join po on po.no = l.po_no left join item i on i.code = l.item_code "
            f"left join item_category c on c.code = i.category_code where {_ORDERED} and l.status <> 'cancelled' "
            "group by 1 order by 2 desc",
        )
    }
    return {
        "open_rfqs": count("select count(*) from rfq where status in ('draft', 'sent')"),
        **requests,
        "company_figures": True,
        "purchase_orders": count(f"select count(*) from po where {_ORDERED}"),  # noqa: S608
        "vendors": count("select count(*) from supplier where status = 'active'"),
        "total_po_value": _ordered_value(db),
        "spend_by_category": spend,
        "blocked_invoices": count("select count(*) from invoice where status = 'blocked'"),
        "invoices_to_pay": count("select count(*) from invoice where status = 'approved'"),
        "paid_total": str(
            db.execute(
                text("select coalesce(sum(total), 0) from invoice where status = 'paid' and type = 'invoice'")
            ).scalar_one()
        ),
    }


_VENDOR = """
    select s.code as id, coalesce(s.trade_name, s.legal_name) as name, s.legal_name, s.gstin, s.pan, s.status,
           s.msme_category, s.payment_terms_code,
           (select email from supplier_contact c where c.supplier_code = s.code order by is_primary desc, id limit 1) as email,
           (select string_agg(distinct ic.name, ', ') from supplier_category sc join item_category ic on ic.code = sc.category_code
             where sc.supplier_code = s.code) as category,
           (select count(*) from supplier_document d where d.supplier_code = s.code and not coalesce(d.verified, false)) as unverified_docs,
           (select coalesce(sum(p.total), 0) from po p where p.supplier_code = s.code
             and p.status not in ('draft', 'cancelled', 'rejected')) as ordered,
           s.identity_checked_at,
           (select count(*) from supplier_flag f where f.supplier_code = s.code and f.cleared_at is null) as open_flags
    from supplier s
"""


_SUPPLIER_NAME_FIELDS = ("id", "name", "status", "active", "prospect")


def _vendor(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": r["id"],
        "name": r["name"],
        "email": r["email"],
        "category": r["category"],
        "rating": None,
        "total_spend": str(r["ordered"]),
        "created_at": None,
        "under_review": r["status"] == "draft",
        "active": r["status"] == "active",
        "verified": r["status"] == "active" and r["unverified_docs"] == 0,
        "status": r["status"],
        "prospect": r["status"] == "prospect",
        "identity_checked": r["identity_checked_at"] is not None,
        "open_flags": int(r["open_flags"]),
    }


@router.get("/vendors", dependencies=[reads("supplier_names")])
def list_vendors(db: Db, ctx: Ctx, status: str | None = None) -> list[dict[str, Any]]:
    """Every supplier, or those of one status (`?status=prospect`). Someone who works from a supplier's name (an invoice,
    a statement, a budget line) but holds no supplier permission gets the name and status, not the spend or contacts."""
    # a draft whose registration Finance rejected is on record only: in no list, "Under review" least of all
    listed = f" where (s.status <> 'draft' or {master_suppliers.not_rejected('s.code')})"
    rows = (
        _rows(db, _VENDOR + listed + " and s.status = :s order by 2", s=status)
        if status
        else _rows(db, _VENDOR + listed + " order by 2")
    )
    found = [_vendor(r) for r in rows]
    if can_any(db, ctx.user_id, *SCREENS["suppliers"]):
        return found
    return [{k: v for k, v in f.items() if k in _SUPPLIER_NAME_FIELDS} for f in found]


@router.get("/vendors/{vendor_id}", dependencies=[reads("suppliers")])
def get_vendor(vendor_id: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    return read_vendor(db, ctx.user_id, vendor_id)


def read_vendor(db: Session, user_id: int, vendor_id: str) -> dict[str, Any]:
    rows = _rows(db, _VENDOR + " where s.code = :c", c=vendor_id)
    if not rows:
        raise HTTPException(404, "Not found")
    r = rows[0]
    note = f"{r['legal_name']} · GSTIN {r['gstin'] or 'none'} · PAN {r['pan'] or 'none'} · MSME {r['msme_category'] or 'no'} · terms {r['payment_terms_code']}"
    today = business_today()
    check = supplier_documents.check_supplier(db, vendor_id, today)
    docs = _rows(
        db,
        "select id, doc_type, number, issued_on, expires_on, verified from supplier_document "
        "where supplier_code = :c order by doc_type, issued_on",
        c=vendor_id,
    )
    score = scoring.score_supplier(db, vendor_id, today)
    score_numbers = score.numbers()
    return {
        **_vendor(r),
        "can_add_documents": can_anywhere(db, user_id, "supplier.documents"),
        "can_verify_documents": can_anywhere(db, user_id, "supplier.verify_docs"),
        "documents": {
            "ok": check.ok,
            "problems": check.blocking,
            "warnings": check.warnings,
            "on_file": [
                {
                    "id": d["id"],
                    "type": LABELS.get(d["doc_type"], d["doc_type"]),
                    "number": d["number"],
                    "expires_on": d["expires_on"].isoformat() if d["expires_on"] else None,
                    "verified": bool(d["verified"]),
                    "expired": bool(d["expires_on"] and d["expires_on"] < today),
                }
                for d in docs
            ],
        },
        "verification_note": note,
        "status": r["status"],
        "identity": prospect_rules.identity(db, vendor_id),
        "can_check_identity": can_anywhere(db, user_id, "supplier.verify_docs"),
        "approved_for": categories.categories_of(db, vendor_id),
        "pending_change": supplier_status.pending_change(db, vendor_id),
        "can_activate": r["status"] in supplier_status.NEW and supplier_status.can_activate(db, user_id),
        "can_propose": can_anywhere(db, user_id, "supplier.propose"),
        "rfq_count": 0,
        "score": score_numbers,
        "risk": {
            "risk_score": str(100 - score.total),
            "risk_level": risk_level(
                score.total,
                Decimal(all_settings(db)["risk_score_medium_cutoff"]),
                Decimal(all_settings(db)["risk_score_high_cutoff"]),
            ),
            "late_delivery_rate_pct": str(Decimal(100) - Decimal(score_numbers["on_time_pct"] or 100)),
            "price_volatility_pct": score_numbers["price_gap_pct"],
            "flagged_incidents": score.history.receipt_lines - int(score.history.accepted_shares)
            if score.history.receipt_lines
            else 0,
            "basis": (
                f"Score {score.total} of 100 from {count(score.history.receipts, 'delivery line')}, "
                f"{count(score.history.receipt_lines, 'receipt line')} and {count(score.price_items, 'item price')} compared."
            ),
        },
        "purchase_orders": [],
    }


@router.post("/vendors/{vendor_id}/status")
def propose_vendor_status(
    vendor_id: str,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require_any("supplier.propose", "supplier.activate"))],
) -> dict[str, Any]:
    """Activate a new supplier directly or propose another status change."""
    to = str(payload.get("to") or "")
    try:
        if supplier_status.is_activation(db, vendor_id, to):
            return supplier_status.activate(
                db, ctx.slug, vendor_id, sod.user(ctx.user_id), str(payload.get("reason") or ""),
                today=business_today(),
            )  # fmt: skip
        need_any(db, ctx.user_id, "supplier.propose")
        pid = supplier_status.request_change(
            db,
            vendor_id,
            to,
            sod.user(ctx.user_id),
            str(payload.get("reason") or ""),
            today=business_today(),
            tenant=ctx.slug,
        )
    except supplier_status.SupplierStatusError as exc:
        db.rollback()
        raise HTTPException(exc.status, str(exc)) from None
    return {"proposal_id": pid, "status": "waiting for approval"}


def _qty(value: Decimal | None) -> str | None:
    """A quantity as text, so it never passes through a float on the way to the screen."""
    return None if value is None else format_qty(value)


@router.get("/inventory", dependencies=[reads("stock_read")])
def inventory(db: Db, ctx: Ctx, location: str | None = None, status: str | None = None) -> dict[str, Any]:
    lines = stock_levels(db, location=location)
    counts: dict[str, int] = {}
    for line in lines:
        counts[line.status] = counts.get(line.status, 0) + 1
    shown = [line for line in lines if not status or line.status == status]
    locations = _rows(db, "select code, name from location where is_stock_location order by code")
    return {
        "summary": {"total": len(lines), "by_status": counts},
        "can_issue": can_anywhere(db, ctx.user_id, "stock.issue"),
        "can_adjust": can_anywhere(db, ctx.user_id, "stock.adjust"),
        "can_hold": can_anywhere(db, ctx.user_id, "stock.quality"),
        "locations": locations,
        "transfer_locations": transfers.allowed_locations(db, ctx.user_id, [place["code"] for place in locations]),
        "lines": [
            {
                "item_code": line.item_code,
                "item_name": line.item_name,
                "uom": line.uom,
                "category": line.category,
                "location_code": line.location_code,
                "location_name": line.location_name,
                "on_hand": _qty(line.on_hand),
                "on_order": _qty(line.on_order),
                "reserved": _qty(line.reserved),
                "quarantine": _qty(line.quarantine),
                "blocked": _qty(line.blocked),
                "available": _qty(line.available),
                "holds": line.holds,
                "reorder_point": _qty(line.reorder_point),
                "safety_stock": _qty(line.safety_stock),
                "max_qty": _qty(line.max_qty),
                "policy": line.policy,
                "last_movement": line.last_movement,
                "status": line.status,
            }
            for line in shown
        ],
    }


def _stock_post(call: Any) -> dict[str, Any]:
    try:
        movement = call()
    except SafetyStockError:
        raise  # the issue route answers it with what the store may ask for
    except StockError as exc:
        raise HTTPException(409, str(exc)) from None
    return {"movement": movement}


def _quantity(payload: dict[str, Any], key: str) -> Decimal:
    try:
        value = Decimal(str(payload[key]))
    except (KeyError, InvalidOperation):
        raise HTTPException(422, f"{key} must be a number") from None
    if not value.is_finite():
        raise HTTPException(422, f"{key} must be a number")
    return value


@router.post("/inventory/issue", response_model=None)
def issue_stock(
    payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("stock.issue"))]
) -> dict[str, Any] | JSONResponse:
    """Take stock out for use. The store person says what, where and how much; the books cannot go below zero, and the
    safety stock is not used without the manager's override (409 with `needs_override`)."""
    qty = _quantity(payload, "qty")
    location = str(payload.get("location") or "")
    need(db, ctx.user_id, "stock.issue", location=location)  # a store role may cover one place (WP3)
    try:
        return _stock_post(
            lambda: post_issue(
                db, ctx.user_id, str(payload.get("item_code") or ""), location, qty,
                reference=str(payload.get("reference") or "") or None,
            )
        )  # fmt: skip
    except SafetyStockError as exc:  # the store may ask the manager to use the safety stock
        return JSONResponse(
            status_code=409,
            content={"detail": str(exc), "needs_override": True, "available": format_qty(exc.available),
                     "safety_stock": format_qty(exc.safety_stock)},
        )  # fmt: skip


@router.post("/inventory/count")
def count_stock(
    payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("stock.adjust"))]
) -> dict[str, Any]:
    """Value a stock count and either post it or send it to a second person."""
    counted = _quantity(payload, "counted_qty")
    item, location = str(payload.get("item_code") or ""), str(payload.get("location") or "")
    need(db, ctx.user_id, "stock.adjust", location=location)  # a store role may cover one place (WP3)

    try:
        result = request_count(db, ctx.user_id, item, location, counted, str(payload.get("reason") or ""))
    except StockError as exc:
        raise HTTPException(409, str(exc)) from None
    if result.movement:
        reservation.stock_rose(db, ctx.slug, [(item, location)], why=f"Stock count of {item} at {location}")
    status = "posted" if result.movement else "pending" if result.proposal_id is not None else "unchanged"
    return {"status": status, "movement": result.movement, "proposal_id": result.proposal_id, "reason": result.reason}


_REQUISITION_STATUS = {"submitted": "pending"}  # the screen calls a request waiting for approval "pending"


def _requisition(
    r: dict[str, Any], order: progress.Progress | None = None, *, being_bought: bool = False
) -> dict[str, Any]:
    n_lines = int(r.get("n_lines") or 0)
    first = r.get("first_item")
    if first and n_lines > 1:
        title = f"{first} and {n_lines - 1} more item{'s' if n_lines > 2 else ''}"
    else:
        title = first or r["justification"] or f"Request for {r['ship_to_location']}"
    check = r.get("stock_check_no")
    status = _REQUISITION_STATUS.get(r["status"], r["status"])
    if status not in ("approved", "closed"):
        order = None
    shown_status = progress.shown_status(status, order, ordered_line=r.get("stage") == "order")
    return {
        "id": r["no"],
        "title": title,
        "reason": r["justification"],
        "items": n_lines,
        "amount": str(r["total_value"]),
        "requested_by": request_page.requested_by(r),
        "owner_name": r.get("owner_name"),
        "stock_check_no": check,
        "status": shown_status,
        "status_word": progress.status_word(shown_status, being_bought=being_bought),
        "workflow_status": status,
        "order_due": order.due.isoformat() if order and order.due else None,
        "priority": r["priority"],
        "created_at": _iso(r["created_at"]),
        "need_by": r["need_by"].isoformat() if r.get("need_by") else None,
        "stage": "order" if order else r.get("stage"),
        "waiting_for": r.get("waiting_for"),
        "mine": bool(r.get("mine")),
        "needs_me": bool(r.get("needs_me")),
        "first_quantity": _qty(r.get("first_quantity")),
        "first_uom": r.get("first_uom"),
        "item_names": r.get("item_names") or [],
        "earliest_need_by": r["earliest_need_by"].isoformat() if r.get("earliest_need_by") else None,
        # the total of each unit, the unit most lines use first; the screen shows the first and marks the rest
        "unit_totals": input_rules.unit_totals((u["uom"], Decimal(u["qty"])) for u in r.get("line_quantities") or []),
        "buying_routes": r.get("buying_routes") or [],
    }


_WAITING = (
    "(select a.name from approval_step s join org_user a on a.code = coalesce(s.delegate, s.approver) "
    "where s.request_no = r.no and s.round = r.approval_round and s.status = 'pending' limit 1)"
)

_REQUEST_STAGE = """
    case
        when r.status in ('draft', 'returned') then 'request'
        when r.status = 'submitted' then 'approval'
        when r.status in ('cancelled', 'rejected') then 'ended'
        when exists (
            select 1 from request_line l where l.request_no = r.no and l.status = 'ordered'
        ) then 'order'
        when r.status = 'closed' then 'ended'
        when exists (
            select 1 from sourcing_decision d join rfq q on q.no = d.rfq_no
            where d.request_no = r.no and q.status <> 'cancelled'
        ) then 'quotation'
        else 'sourcing'
    end
"""


@router.get("/requisitions", dependencies=[reads("requests")])
def list_requisitions(db: Db, ctx: Ctx, mine: bool = False, buying: bool = False) -> list[dict[str, Any]]:
    reader = RequestReader(db, ctx.user_id, mine=mine)
    me, only_mine = reader.me, reader.only_mine
    if only_mine and me is None:
        return []
    sql = (
        f"select r.*, {_WAITING} as waiting_for, u.name as requester_name, o.name as owner_name, "  # noqa: S608
        f"({drafts.STOCK_SHORTFALL}) as stock_shortfall, "
        f"({combining.PERSONAL_SHORTFALL}) as personal_shortfall, "
        f"{drafts.STOCK_CHECK_ORIGIN} as stock_check_no, "
        "(select d.name from department d where d.code = r.department_code) as requester_label, "
        "(select count(*) from request_line l where l.request_no = r.no) as n_lines, "
        "(select coalesce(i.name, l.free_text) from request_line l left join item i on i.code = l.item_code "
        " where l.request_no = r.no order by l.line_no limit 1) as first_item, "
        "(select qty from request_line where request_no = r.no order by line_no limit 1) as first_quantity, "
        "(select uom from request_line where request_no = r.no order by line_no limit 1) as first_uom, "
        "(select coalesce(jsonb_agg(jsonb_build_object('uom', uom, 'qty', qty::text) order by line_no), '[]'::jsonb) "
        " from request_line where request_no = r.no) as line_quantities, "
        "(select min(coalesce(l.need_by, r.need_by)) from request_line l where l.request_no = r.no) as earliest_need_by, "
        "(select coalesce(jsonb_agg(coalesce(i.name, l.free_text, l.item_code) order by l.line_no), '[]'::jsonb) "
        " from request_line l left join item i on i.code = l.item_code where l.request_no = r.no) as item_names, "
        "(select jsonb_agg(distinct jsonb_build_object('route', coalesce(d.route, d.method), "
        "'quotes', coalesce(q.min_quotes, d.min_quotes), 'supplier', coalesce(s.trade_name, s.legal_name), "
        "'supplier_code', d.supplier_code, 'rfq', d.rfq_no, "
        "'waiting_to_send', q.status = 'draft' and p.status = 'pending')) "
        "from sourcing_decision d left join supplier s on s.code = d.supplier_code "
        "left join rfq q on q.no = d.rfq_no left join proposal p on p.id = q.proposal_id "
        "where d.request_no = r.no and (q.no is null or q.status <> 'cancelled')) as buying_routes, "
        f"{_REQUEST_MINE} as mine, ({_REQUEST_STAGE}) as stage, "
        "exists (select 1 from approval_step s where s.request_no = r.no and s.round = r.approval_round "
        " and s.status = 'pending' and coalesce(s.delegate, s.approver) = :me) as needs_me "
        "from request r left join org_user u on u.code = r.requester left join org_user o on o.code = r.owner_code "
        f"where (not :only_mine or {_REQUEST_MINE}) "
        "and (not :buying or r.status not in ('draft', 'returned')) "
        "order by r.created_at desc, r.no desc"
    )
    if not only_mine:
        sql += " limit 500"
    rows = [r for r in _rows(db, sql, me=me, only_mine=only_mine, buying=buying) if reader.allows(r)]
    live = [r["no"] for r in rows if r["status"] in ("approved", "closed")]
    order_lines, bought = progress.by_request(db, live), progress.being_bought(db, live)
    today = business_today()
    words = buying_list.summaries(db, rows, today, routes=buying)
    calendars: dict[str, BusinessCalendar] = {}
    shown = []
    for r in rows:
        needs_me = bool(r["needs_me"]) or bool(
            r["stock_shortfall"] and r["mine"] and drafts.can_submit(db, ctx.user_id, r, is_owner=True)
        )
        order = progress.summarize(part for parts in order_lines.get(r["no"], {}).values() for part in parts)
        requisition = _requisition(r, order, being_bought=r["no"] in bought)
        submitted = r["submitted_at"]
        waited = None
        if (
            submitted
            and r["status"] in {"submitted", "approved", "closed"}
            and requisition["status"] not in progress.TERMINAL
        ):
            location = r["ship_to_location"]
            if location not in calendars:
                calendars[location] = reference.calendar_for_location(db, location)
            waited = working_days_between(submitted.astimezone(IST).date(), today, calendars[location])
        shown.append(
            requisition
            | {
                "personal_shortfall": r["personal_shortfall"],
                "needs_me": needs_me,
                "submitted_at": _iso(submitted),
                "waiting_working_days": waited,
                # the buyer's list: the person who asked (none for a request the system made) and each line's
                # quantity, in line order beside item_names, for the hover of a basket in mixed units
                "requester_name": r["requester_name"],
                "line_quantities": [
                    {"qty": _qty(Decimal(q["qty"])), "uom": q["uom"]} for q in r["line_quantities"] or []
                ],
                **words.get(r["no"], {}),
            }
        )
    return shown


@router.get("/requisition-form")
def requisition_form(
    db: Db, ctx: Annotated[routing.TenantContext, Depends(require("request.create"))]
) -> dict[str, Any]:
    """What the New request screen needs: the catalogue, the places goods can be delivered to, the cost centres the person
    may charge to, and sensible defaults."""
    me = approvals.org_code_of(db, ctx.user_id)
    own = db.execute(text("select location_code from org_user where code = :c"), {"c": me}).scalar() if me else None
    department = (
        db.execute(text("select department_code from org_user where code = :c"), {"c": me}).scalar() if me else None
    )
    places = _rows(db, "select code, name from location where is_stock_location order by code")
    items = _rows(
        db,
        "select code, name, coalesce(purchase_uom, base_uom) as uom, base_uom, attributes, category_code as category from item "
        "where coalesce(active, true) order by name",
    )
    made = demand_sources.purchase_refusals(db, [item["code"] for item in items])
    items = [item for item in items if item["code"] not in made]
    policy = input_policy.load(db)
    kinds = demand_sources.item_kinds(db, [item["code"] for item in items])
    return {
        "items": [
            {
                "code": item["code"],
                "name": item["name"],
                "uom": item["uom"],
                "category": item["category"],
                "whole_quantity": policy.whole(
                    item["uom"], item["attributes"] if item["uom"] == item["base_uom"] else None
                ),
                "direct_purchase": kinds.get(item["code"], "stock") != "stock",
            }
            for item in items
        ],
        "max_quantity": _qty(policy.max_qty),
        "latest_need_by": policy.latest_need(business_today()).isoformat(),
        "locations": places,
        "cost_centres": request_structure.form_cost_centres(db, ctx.user_id, department),
        "department": department,
        "location": own if any(p["code"] == own for p in places) else (places[0]["code"] if len(places) == 1 else None),
        "need_by": (business_today() + timedelta(days=7)).isoformat(),
    }


@router.get("/requisition-form/estimate")
def requisition_estimate(
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("request.create"))],
    location: str,
    lines: Annotated[list[str], Query(max_length=50)],
    cost_centre: str | None = None,
    split_allocations: bool = False,
) -> dict[str, Any]:
    """What buying the entered quantities would cost, before the stock check allocates anything."""
    form = requisition_form(db, ctx)
    if location not in {place["code"] for place in form["locations"]}:
        raise HTTPException(422, "Choose a delivery location.")
    need(db, ctx.user_id, "request.create", location=location, department=form["department"])
    catalog = {item["code"]: item for item in form["items"]}
    selected: list[tuple[str, Decimal]] = []
    try:
        for line in lines:
            code, _, quantity = line.rpartition(":")
            qty = input_rules.number(quantity, "Quantity")
            if code not in catalog:
                reasons = demand_sources.purchase_refusals(db, [code])
                raise ValueError(reasons.get(code, "Choose an active item from the list."))
            if qty <= 0:
                raise ValueError("Enter a quantity above zero.")
            selected.append((code, qty))
        cost_centre = (
            None
            if split_allocations
            else request_structure.form_cost_centre(form["cost_centres"], location, cost_centre)
        )
    except (ValueError, request_structure.StructureError) as exc:
        raise HTTPException(422, str(exc)) from None
    return _estimate_request(db, ctx, location, cost_centre, selected)


def _estimate_request(
    db: Db, ctx: routing.TenantContext, location: str, cost_centre: str | None, selected: list[tuple[str, Decimal]]
) -> dict[str, Any]:
    today = business_today()
    codes = [code for code, _ in selected]
    records = {
        row["code"]: row
        for row in _rows(
            db,
            "select i.*, coalesce(i.default_gl, c.default_gl) as gl, "
            "(select u.factor from uom_conversion u where u.item_code = i.code and u.from_uom = i.purchase_uom "
            "and u.to_uom = i.base_uom) as factor from item i "
            "left join item_category c on c.code = i.category_code where i.code = any(:codes)",
            codes=codes,
        )
    }
    stock = {row.item_code: row for row in stock_levels(db, location=location) if row.item_code in records}
    policy = input_policy.load(db)
    results = []
    charges: dict[str, Decimal] = {}
    taxable = gst = Decimal(0)
    complete = bool(selected)
    for code, quantity in selected:
        item = records.get(code)
        if item is None:
            raise HTTPException(422, "An item in the estimate has been removed from the catalogue.")
        unit, factor = drafts.purchase_unit(item)
        warning = None
        estimate = None
        value = None
        try:
            attrs = item["attributes"] if unit == item["base_uom"] else None
            policy.quantity(quantity, unit, "Quantity", attributes=attrs)
            policy.stock_quantity(quantity * factor, item["base_uom"], "Stock quantity", item["attributes"])
            estimate = estimates.for_item(db, code, unit, quantity, today, item["standard_price"], location)
            value = round_money(quantity * estimate.price) if estimate else None
            if value is not None:
                policy.line_value(value, "Estimated line value")
        except ValueError as exc:
            warning = str(exc)
        rate = current_gst_rate(item["gst_rate_before"], item["gst_rate_after"], item["gst_rate_change_date"], today)
        line_gst = landed_cost(value, Decimal(0), rate).tax if value is not None and rate is not None else None
        complete = complete and value is not None and line_gst is not None
        level = stock.get(code)
        supplier = None
        if estimate and estimate.basis == "contract":
            supplier = db.execute(
                text(
                    "select coalesce(s.trade_name, s.legal_name) from contract c "
                    "join supplier s on s.code = c.supplier_code where c.code = :code"
                ),
                {"code": estimate.ref},
            ).scalar()
        results.append(
            {
                "item": item["name"],
                "code": code,
                "qty": _qty(quantity),
                "uom": unit,
                "rate": _money(estimate.price) if estimate else None,
                "basis": estimate.source if estimate else None,
                "warning": warning,
                "value": _money(value),
                "gst": _money(line_gst),
                "gst_rate": _qty(rate),
                "free_stock": _qty(level.free) if level else None,
                "stock_uom": level.uom if level else None,
                "supplier": supplier,
            }
        )
        if value is not None:
            taxable += value
            if item["gl"]:
                charges[item["gl"]] = charges.get(item["gl"], Decimal(0)) + value
        if line_gst is not None:
            gst += line_gst
    budget_rows = []
    if complete and cost_centre and can(db, ctx.user_id, "budget.view", location=location):
        for row in budget.variance(db, today)["rows"]:
            if row["cost_centre"] != cost_centre or row["gl_code"] not in charges:
                continue
            limit = Decimal(row["budget"])
            if limit <= 0:
                continue
            used = limit - Decimal(row["left"])
            projected = used + charges[row["gl_code"]]
            budget_rows.append(
                {
                    "name": row["cost_centre_name"],
                    "account": row["gl_code"],
                    "used_pct": _money(100 * used / limit),
                    "after_pct": _money(100 * projected / limit),
                }
            )
    return {
        "lines": results,
        "gst": _money(gst) if complete else None,
        "total": _money(taxable + gst) if complete else None,
        "budget": budget_rows,
    }


def _form_allocations(raw: Any) -> list[request_structure.Split]:
    if not isinstance(raw, list):
        raise ValueError("Allocations must be a list of cost centres and shares.")
    parts = []
    for part in raw:
        if not isinstance(part, dict) or set(part) not in (
            {"cost_centre_code", "qty"},
            {"cost_centre_code", "pct"},
        ):
            raise ValueError("Each allocation needs a cost centre and either a quantity or a percentage.")
        centre = part["cost_centre_code"]
        if not isinstance(centre, str) or not centre.strip():
            raise ValueError("Each allocation needs a cost centre.")
        mode = "qty" if "qty" in part else "pct"
        share = input_rules.number(part[mode], "Allocation share")
        parts.append(
            request_structure.Split(
                cost_centre_code=centre, qty=share if mode == "qty" else None, pct=share if mode == "pct" else None
            )
        )
    return parts


@router.post("/requisitions")
def create_requisition(
    payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("request.create"))]
) -> dict[str, Any]:
    """A demand entry typed on the screen. It is saved as a draft; the person submits it when it is right. A stocked item
    is asked of the store (a material request and its check), a service or non-stock line a purchase request; a mixed
    entry makes both, and both numbers come back."""
    raw = payload.get("lines")
    if not isinstance(raw, list):
        raise HTTPException(422, "lines must be a list of items and quantities")
    lines: list[tuple[str, Decimal]] = []
    policy = input_policy.load(db)
    projects: list[str | None] = []
    allocations_by_line: dict[int, list[request_structure.Split]] = {}
    try:
        for n, entry in enumerate(raw):
            if not isinstance(entry, dict):
                raise ValueError("Each line must be an object.")
            code = entry.get("item_code")
            if not isinstance(code, str) or not code.strip():
                raise ValueError("Each line needs an item_code.")
            lines.append((code, input_rules.number(entry.get("qty"), f"Line {n + 1} quantity", maximum=policy.max_qty)))
            project = entry.get("project_code")
            if project is not None and not isinstance(project, str):
                raise ValueError("project_code must be text.")
            projects.append(project)
            if parts := _form_allocations(entry.get("allocations", [])):
                allocations_by_line[n] = parts
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    try:
        need_by = input_rules.day(payload.get("need_by"), "Needed by")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    if allocations_by_line and not can_anywhere(db, ctx.user_id, "request.allocate"):
        raise HTTPException(403, "Your role may not split request lines between cost centres.")
    documents = payload.get("attachment_ids") or []
    if not isinstance(documents, list):
        raise HTTPException(422, "attachment_ids must be a list of file ids")
    try:
        result = intake.create_from_form(
            db,
            ctx.user_id,
            lines,
            need_by,
            payload.get("location") or None,
            payload.get("reason") or None,
            tenant=ctx.slug,
            cost_centre=payload.get("cost_centre") or None,
            gl_code=payload.get("gl_code") or None,
            attachment_ids=[int(i) for i in documents],
            project_codes=projects,
            allocations_by_line=allocations_by_line,
            priority=payload.get("priority") or None,
        )
    except (intake.FormError, ValueError, request_structure.StructureError, demand_sources.DemandSourceError) as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from None
    return {
        "id": result.request_nos[0] if result.request_nos else None,
        "request_nos": result.request_nos,
        "material_request_nos": result.material_request_nos,
        "warnings": result.warnings,
    }


def _forward_buy_of(db: Session, no: str, source_ref: str | None, user_id: int) -> dict[str, Any]:
    """The forward-buy recommendation anchored on the request (the live one, else the latest), with what the caller may
    do with it; and for a request a forward buy made, which one and on which request."""
    from p2p.requests import forward_buy  # noqa: PLC0415 - forward buying reads budgets and sourcing

    rec = (
        db.execute(
            text(
                "select * from forward_buy where request_no = :n or new_request_no = :n "
                "order by (status in ('open', 'accepted')) desc, id desc limit 1"
            ),
            {"n": no},
        )
        .mappings()
        .first()
    )
    shown = None
    if rec is not None and rec["request_no"] == no:
        shown = forward_buy.as_json(db, dict(rec), user_id=user_id)
    made_by = None
    if source_ref and source_ref.startswith("FB-"):
        made = db.execute(
            text("select id, request_no, approved_by from forward_buy where id = :i"), {"i": int(source_ref[3:] or 0)}
        ).first()
        if made is not None:
            made_by = {"id": made[0], "anchor_request_no": made[1], "approved_by": approvals.name_of(db, made[2])}
    return {"forward_buy": shown, "forward_buy_of": made_by}


def _line_stock(stock: StockLine | None, sources: list[dict[str, Any]]) -> dict[str, Any] | None:
    if stock is None:
        return None
    held = sum((Decimal(s["reserved"]) for s in sources if "reserved" in s and not s["cancelled"]), Decimal(0))
    return {
        "on_hand": _qty(stock.on_hand),
        "available": _qty(stock.available),
        "reserved_elsewhere": _qty(max(stock.reserved - held, Decimal(0))),
        "uom": stock.uom,
    }


def _request_activity(db: Session, no: str) -> list[dict[str, Any]]:
    """Decisions from every approval round, with the person who actually decided."""
    return [
        {**event, "at": _iso(event["at"])}
        for event in _rows(
            db,
            "select s.status, s.acted_at as at, u.name as actor, s.comment "
            "from approval_step s left join org_user u on u.code = coalesce(s.acted_by, s.delegate, s.approver) "
            "where s.request_no = :no and s.acted_at is not null "
            "and s.status in ('approved', 'rejected', 'returned') order by s.acted_at, s.id",
            no=no,
        )
    ]


def _request_documents(db: Session, no: str) -> list[dict[str, Any]]:
    return [
        {**doc, "created_at": _iso(doc["created_at"])}
        for doc in _rows(
            db,
            """
            select 'rfq' as kind, q.no, q.status, q.created_at from rfq q where q.request_no = :no
                or exists (select 1 from rfq_line l where l.rfq_no = q.no and l.request_no = :no)
            union all
            select 'po', p.no, p.status, p.created_at from po p where p.request_no = :no
                or exists (select 1 from po_request l where l.po_no = p.no and l.request_no = :no)
                or exists (select 1 from po_line l where l.po_no = p.no and l.request_no = :no)
            order by created_at, no
            """,
            no=no,
        )
    ]


@router.get("/requests/{no}", dependencies=[reads("requests")])  # the same page by the name the block 6 interface uses
@router.get("/requisitions/{no}", dependencies=[reads("requests")])
def get_requisition(no: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    reader = RequestReader(db, ctx.user_id)
    rows = _rows(
        db,
        f"select r.*, u.name as requester_name, o.name as owner_name, {_WAITING} as waiting_for, "  # noqa: S608
        f"{drafts.STOCK_CHECK_ORIGIN} as stock_check_no, "
        "(select d.name from department d where d.code = r.department_code) as requester_label, "
        f"({drafts.STOCK_SHORTFALL}) as stock_shortfall, ({_REQUEST_STAGE}) as stage, {_REQUEST_MINE} as mine, "
        "(select count(*) from request_line l where l.request_no = r.no) as n_lines, "
        "(select coalesce(i.name, l.free_text) from request_line l left join item i on i.code = l.item_code "
        " where l.request_no = r.no order by l.line_no limit 1) as first_item "
        "from request r left join org_user u on u.code = r.requester "
        "left join org_user o on o.code = r.owner_code where r.no = :n",
        n=no,
        me=reader.me,
    )
    if not rows or not reader.allows(rows[0]):
        raise HTTPException(404, "Not found")
    lines = _rows(
        db,
        "select rl.line_no, rl.item_code, coalesce(i.name, rl.free_text) as name, rl.qty, rl.uom, rl.est_price, rl.need_by, "
        "i.base_uom, i.attributes, "
        "rl.est_source, rl.reason, rl.status, rl.delivery_location, rl.cost_centre_code, rl.project_code, rl.order_by, "
        "d.method as source_method, d.reason as source_reason, "
        "d.rfq_no as source_rfq, d.contract_code as source_contract, d.route, d.route_rule, d.checks as route_checks, "
        "coalesce(f.min_quotes, d.min_quotes) as min_quotes, d.window_value, "
        "(select status from proposal where id = d.proposal_id) as agreement, "
        "d.path_case, d.path_recommendation_id, "
        "(select p.po_no from po_line p "
        "where p.request_no = rl.request_no and p.request_line_no = rl.line_no and p.status <> 'cancelled' limit 1) as po_no "
        "from request_line rl "
        "left join item i on i.code = rl.item_code left join sourcing_decision d "
        "on d.request_no = rl.request_no and d.line_no = rl.line_no left join rfq f on f.no = d.rfq_no "
        "where rl.request_no = :n order by rl.line_no",
        n=no,
    )
    bought_for = combining.sources(db, no)
    policy = input_policy.load(db)
    need_checks = demand_list.request_need_checks(db, no, ctx.user_id)
    allocations_by_line: dict[int, list[dict[str, str | None]]] = {}
    budget_check, budget_preview = budget.request_display(
        db, no, rows[0]["status"], rows[0]["budget_check"], business_today()
    )
    places = {place["code"]: place for place in _rows(db, "select code, name, address from location")}
    locations = {code: place["name"] for code, place in places.items()}
    codes = [b["gl_code"] for b in budget_check if b.get("gl_code")]
    account_rows = _rows(db, "select code, name from gl_account where code = any(:codes)", codes=codes) if codes else []
    accounts = {account["code"]: account["name"] for account in account_rows}
    budget_check = [
        {**b, "gl_name": accounts.get(b.get("gl_code")), "location_name": locations.get(b.get("location"))}
        for b in budget_check
    ]
    budget_known = budget_preview or rows[0]["budget_check"] is not None
    budget_empty = budget_known and not any(check["status"] != "unchecked" for check in budget_check)
    budget_outside = budget.outside_request(db, no, budget_check) if budget_known else None
    show_allocations = reader.may_view_allocations(rows[0])
    decision = decision_reason(rows[0], show_allocations)
    if show_allocations:
        for allocation in _rows(
            db,
            "select line_no, cost_centre_code, amount from pr_line_allocation where request_no = :n order by line_no, seq",
            n=no,
        ):
            allocations_by_line.setdefault(allocation["line_no"], []).append(
                {"cost_centre_code": allocation["cost_centre_code"], "amount": str(allocation["amount"])}
            )
    else:
        budget_check = [check for check in budget_check if not check.get("allocations")]
        if budget_outside is not None:
            budget_outside = [line for line in budget_outside if line["part"] is None]
    centres = sorted({code for check in budget_check for code in check.get("cost_centres", [])})
    centre_names = (
        {
            centre["code"]: centre["name"]
            for centre in _rows(db, "select code, name from cost_centre where code = any(:codes)", codes=centres)
        }
        if centres
        else {}
    )
    request_rule = rows[0]["rule_code"]
    request_version = rows[0]["rule_version"]
    approval_steps = approvals.steps_of(db, no)
    documents = _request_documents(db, no)
    stock = {(s.item_code, s.location_code): s for s in stock_levels(db)}
    order_lines = progress.by_request(db, [no]).get(no, {})
    order = progress.summarize(part for parts in order_lines.values() for part in parts)
    line_progress = {n: p.status for n, parts in order_lines.items() if (p := progress.summarize(parts))}
    duplicate_rows = [_duplicate_json(d) for d in duplicates.with_overrides(db, no, duplicates.find_duplicates(db, no))]
    can_act = approvals.can_act(db, no, ctx.user_id)
    approved_by = approvals.approval_actors(db, [no]).get(no)
    page = request_page.page(
        db,
        rows[0],
        place=locations.get(rows[0]["ship_to_location"]) or rows[0]["ship_to_location"],
        steps=approval_steps,
        budget_checks=[
            {
                **check,
                "centre_names": [
                    f"{code} · {centre_names[code]}" if code in centre_names else code
                    for code in check.get("cost_centres", [])
                ],
            }
            for check in budget_check
        ],
        documents=documents,
        sources=bought_for,
        duplicates=duplicate_rows,
        can_act=can_act,
        approved_by=approved_by,
        can_read_orders=can_any(db, ctx.user_id, *SCREENS["orders_read"]),
        today=business_today(),
        budget_is_now=budget_preview,
    )
    return {
        **_requisition(rows[0], order, being_bought=no in progress.being_bought(db, [no])),
        "approved_by": approved_by,
        "owner": rows[0]["owner_code"],
        "owner_name": rows[0]["owner_name"],
        "checks": {
            "lines": [
                {
                    "line_no": c.line_no,
                    "item_code": c.item_code,
                    "name": c.name,
                    "uom": c.uom,
                    "on_hand": _qty(c.on_hand),
                    "open_requests": _qty(c.open_requests),
                    "open_po_balance": _qty(c.open_po_balance),
                    "inbound": _qty(c.inbound),
                    "suggested_net_qty": _qty(c.suggested_net_qty),
                    "free_stock": _qty(c.free_stock),
                    "counted": c.counted,
                    "warning": c.warning,
                }
                for c in duplicates.line_checks(db, no)
            ],
            "duplicates": duplicate_rows,
        },
        "description": rows[0]["justification"],
        "ship_to": rows[0]["ship_to_location"],
        "ship_to_name": locations.get(rows[0]["ship_to_location"]),
        "ship_to_address": places.get(rows[0]["ship_to_location"], {}).get("address"),
        "need_by": rows[0]["need_by"].isoformat() if rows[0]["need_by"] else None,
        "channel": rows[0]["channel"],
        "activity": _request_activity(db, no),
        "held_reason": demand_list.request_hold(db, no) if rows[0]["status"] in ("draft", "returned") else None,
        "submitted_at": _iso(rows[0]["submitted_at"]),
        "decided_at": _iso(rows[0]["decided_at"]),
        "related_documents": documents,
        "quotation_groups": sourcing.quotation_groups_for_request(db, no)
        if can_any(db, ctx.user_id, *SCREENS["quotations"])
        else [],
        "lines": [
            {
                "line_no": line["line_no"],
                "item_code": line["item_code"],
                "name": line["name"],
                "qty": _qty(line["qty"]),
                "uom": line["uom"],
                "est_price": str(line["est_price"]) if line["est_price"] is not None else None,
                "est_source": line["est_source"],
                "whole_quantity": policy.whole(
                    line["uom"], line["attributes"] if line["uom"] == line["base_uom"] else None
                ),
                "delivery_location": line["delivery_location"],
                "stock": _line_stock(
                    stock.get((line["item_code"], line["delivery_location"] or rows[0]["ship_to_location"])),
                    bought_for.get(line["line_no"], []),
                ),
                "cost_centre_code": line["cost_centre_code"],
                "project_code": line["project_code"],
                "allocations": allocations_by_line.get(int(line["line_no"]), []),
                "value": str(round_money(line["qty"] * line["est_price"])) if line["est_price"] is not None else None,
                "need_by": line["need_by"].isoformat() if line["need_by"] else None,
                "order_by": line["order_by"].isoformat() if line["order_by"] else None,
                "reason": rows[0]["justification"]
                if rows[0]["channel"] == "form" and (line["reason"] or "").startswith("Asked for in the message as ")
                else line["reason"],
                "status": line["status"],
                "order_status": line_progress.get(line["line_no"]),
                "bought_for": bought_for.get(line["line_no"], []),
                "need_why": need_checks.get(str(line["line_no"]), []),
                "path_case": line["path_case"],
                "path_recommendation": quote_api.path_json(db, line["path_recommendation_id"]),
                "source": {
                    "method": line["source_method"],
                    "reason": sourcing.quotation_reason(line["source_reason"], line["min_quotes"]),
                    "rfq_no": line["source_rfq"],
                    "contract": line["source_contract"],
                    "po_no": line["po_no"],
                    "route": line["route"],
                    "rule": line["route_rule"],
                    "checks": [
                        {**check, "detail": sourcing.quotation_reason(check["detail"], line["min_quotes"])}
                        if check["test"] == "rfq"
                        else check
                        for check in (line["route_checks"] or [])
                    ],
                    "min_quotes": line["min_quotes"],
                    "window_value": str(line["window_value"]) if line["window_value"] is not None else None,
                    "agreement": line["agreement"],  # the purchase manager's answer on a direct buy, if one was needed
                }
                if line["source_method"]
                else None,
            }
            for line in lines
        ],
        "purchase_order": next(
            (
                {"id": po["no"], "status": _PO_STATUS.get(po["status"], po["status"])}
                for po in documents
                if po["kind"] == "po"
            ),
            None,
        ),
        "approval": {
            "rule_code": request_rule,
            "rule_version": request_version,
            "band": approval_rules.band_label(db, "request", request_rule, request_version),
            **approval_rules.rule_words(db, "request", request_rule, request_version),
            "decision": decision,
            "routing": approvals.current_route(db, approval_steps, request_rule, request_version),
            "budget": budget_check,
            "budget_preview": budget_preview,
            "held_reason": autopilot.held_reason(db, no) if rows[0]["status"] in ("draft", "returned") else None,
            "budget_empty": (budget.NOT_BUDGETED if budget.unbudgeted(db, no) else budget.NO_BUDGET)
            if budget_empty
            else None,
            "budget_outside": budget_outside,
            "steps": [
                {
                    "step": s["step"],
                    "role": s["role"],
                    "name": s["approver_name"],
                    "designation": s["designation"],
                    "stand_in": s["delegate_name"],
                    "status": s["status"],
                    "acted_at": _iso(s["acted_at"]),
                    "comment": s["comment"],
                    "why": s["route_reason"],
                    "rule_code": s["rule_code"],
                    "rule_version": s["rule_version"],
                    "band": approval_rules.band_label(db, "request", s["rule_code"], s["rule_version"]),
                    **approval_rules.rule_words(db, "request", s["rule_code"], s["rule_version"]),
                    "reminded_at": _iso(s["reminded_at"]),
                }
                for s in approval_steps
            ],
            "can_act": can_act,
            "can_remind": rows[0]["status"] == "submitted"
            and not can_act
            and (
                approvals.org_code_of(db, ctx.user_id) == rows[0]["requester"]
                or can_anywhere(db, ctx.user_id, "request.view")
            ),
            **{f"can_{k}": v for k, v in lifecycle.allowed(db, no, ctx.user_id, ctx.slug).items()},
            "can_submit": drafts.can_submit(db, ctx.user_id, rows[0], is_owner=bool(rows[0]["mine"])),
            "can_source": rows[0]["status"] == "approved"
            and (
                any(line["status"] == "open" and not line["source_method"] for line in lines)
                or bool(sourcing.declined_lines(db, no))  # a supplier declined its order: ask for quotations again
            )
            and can_anywhere(db, ctx.user_id, "rfq.create"),
        },
        **_forward_buy_of(db, no, rows[0]["source_ref"], ctx.user_id),
        "page": page,
        "invoicing": _request_invoicing(db, [po["no"] for po in page["trail"]["pos"]], track.Reader(db, ctx.user_id)),
        "attachments": [
            {"id": f["id"], "name": f["filename"], "size": f["size"], "uploaded_at": _iso(f["created_at"])}
            for f in request_structure.attachments(db, no)
        ],
    }


def _request_invoicing(db: Session, po_nos: list[str], reader: track.Reader) -> dict[str, int]:
    """How many of the request's orders have an invoice entered, and how many are paid, for the trail."""
    states = [_po_invoice_status(db, no, reader) for no in po_nos]
    return {
        "pos": len(states),
        "entered": sum(bool(s["entered"]) for s in states),
        "paid": sum(bool(s["paid"]) for s in states),
    }


def _approval_action(call: Any) -> dict[str, str]:
    """Run an approval action and turn what can go wrong into a clear answer for the screen."""
    try:
        return {"status": call()}
    except (approval_rules.ApprovalRuleError, approvals.ApprovalInputError) as exc:
        raise HTTPException(422, str(exc)) from None
    except approvals.ApprovalError as exc:
        raise HTTPException(409, str(exc)) from None
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from None


def _duplicate_json(d: duplicates.Duplicate) -> dict[str, Any]:
    return {
        "other_request": d.other_request,
        "other_status": d.other_status,
        "similarity": str(d.similarity),
        "kind": d.kind,
        "likely": d.likely,
        "lines": d.lines,
        "overridden": d.overridden,
        "override_reason": d.override_reason,
    }


@router.post("/requisitions/{no}/submit")
def submit_requisition(
    no: str,
    db: Db,
    ctx: Ctx,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Submit a person's demand group or use the original workflow for an independent request."""
    need_any(db, ctx.user_id, "request.submit", *SCREENS["requests"])
    rows = _rows(
        db,
        f"select r.*, ({drafts.STOCK_SHORTFALL}) as stock_shortfall, {_REQUEST_MINE} as mine "  # noqa: S608
        "from request r where r.no = :n",
        n=no,
        me=approvals.org_code_of(db, ctx.user_id),
    )
    if not rows:
        raise HTTPException(404, "Not found")
    req = rows[0]
    if not drafts.can_submit(db, ctx.user_id, req, is_owner=bool(req["mine"])):
        if req["status"] not in ("draft", "returned"):
            raise HTTPException(409, "Only a draft or returned request can be submitted")
        raise refused("request.submit", what="submit as the request owner or a buyer")

    demand_id = None if req["stock_shortfall"] else demand_list.group_for_request(db, no)
    if demand_id is not None and demand_list.manages_intake(db, demand_id, business_today()):
        try:
            return demand_list.submit_group(db, ctx.slug, demand_id, ctx.user_id, None, now=business_now())
        except demand_list.NeedError as exc:
            raise HTTPException(exc.status, str(exc)) from None
    try:
        duplicates.gate(db, no, (payload or {}).get("override_reason"), ctx.user_id)
    except duplicates.DuplicateError as exc:
        db.rollback()
        if "does not exist" in str(exc):
            raise HTTPException(404, "Not found") from None
        raise HTTPException(409, str(exc)) from None
    actor = sod.user(ctx.user_id)
    if req["stock_shortfall"]:
        return _approval_action(lambda: drafts.submit_shortfall(db, ctx.slug, no, actor, now=business_now()))
    return _approval_action(lambda: approvals.submit(db, ctx.slug, no, actor).status)


def _lifecycle_action(call: Any) -> dict[str, Any]:
    try:
        result: dict[str, Any] = call()
        return result
    except lifecycle.LifecycleError as exc:
        raise HTTPException(404 if "does not exist" in str(exc) else 409, str(exc)) from None
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from None


@router.post("/requisitions/{no}/withdraw")
def withdraw_requisition(no: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    """The requester takes a request back from approval; it is a draft again."""
    from p2p.requests import demand_list, material  # noqa: PLC0415 - a need-check hold covers the whole intake

    demand_id = demand_list.group_for_request(db, no)
    if demand_id is not None:
        try:
            if demand_list.withdraw_held(db, ctx.slug, demand_id, ctx.user_id, now=business_now()):
                return {"status": "withdrawn"}
        except demand_list.NeedError as exc:
            raise HTTPException(exc.status, str(exc)) from None
        except (lifecycle.LifecycleError, material.MaterialError) as exc:
            raise HTTPException(409, str(exc)) from None
    return _lifecycle_action(lambda: {"status": lifecycle.withdraw(db, ctx.slug, no, ctx.user_id)})


@router.post("/requisitions/{no}/cancel")
def cancel_requisition(no: str, payload: dict[str, Any], db: Db, ctx: Ctx) -> dict[str, Any]:
    """Stop a request for good (a reason is needed)."""
    return _lifecycle_action(
        lambda: {"status": lifecycle.cancel(db, ctx.slug, no, ctx.user_id, str(payload.get("reason") or ""))}
    )


@router.post("/requisitions/{no}/copy")
def copy_requisition(no: str, db: Db, ctx: Ctx, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """A new draft with the same lines, in the caller's name."""
    raw = (payload or {}).get("need_by")
    try:
        need_by = date.fromisoformat(str(raw)) if raw else None
    except ValueError:
        raise HTTPException(422, "need_by must be a date like 2026-11-20") from None
    return _lifecycle_action(lambda: {"id": lifecycle.copy(db, ctx.user_id, no, need_by)})


@router.post("/requisitions/{no}/duplicate-override")
def override_duplicate(
    no: str,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("request.submit"))],
) -> dict[str, Any]:
    from p2p.requests import demand_list  # noqa: PLC0415 - the demand API also uses this workflow

    demand_id = demand_list.group_for_request(db, no)
    if demand_id is not None and demand_list.manages_intake(db, demand_id, business_today()):
        raise HTTPException(403, "The assigned reviewer decides whether this demand can proceed.")
    try:
        done = duplicates.override(db, no, str(payload.get("reason") or ""), ctx.user_id)
    except duplicates.DuplicateError as exc:
        db.rollback()
        raise HTTPException(404 if "does not exist" in str(exc) else 409, str(exc)) from None
    return {"overridden": [d.other_request for d in done]}


@router.post("/requisitions/{no}/approve")
def approve_requisition(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("request.approve"))]
) -> dict[str, Any]:
    raw = payload.get("quantities")
    if raw is not None and not isinstance(raw, dict):
        raise HTTPException(422, "Give quantities by line number.")
    try:
        quantities = {
            input_rules.integer(line, "Line number", minimum=1): input_rules.number(qty, f"Line {line} quantity")
            for line, qty in (raw or {}).items()
        }
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    result = _approval_action(
        lambda: approvals.approve(db, ctx.slug, no, ctx.user_id, payload.get("comment"), quantities=quantities or None)
    )
    return {**result, "next": decision_followup.request_for_user(db, no, ctx.user_id)}


@router.post("/requisitions/bulk-approve")
def bulk_approve_requisitions(
    payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("request.approve"))]
) -> dict[str, Any]:
    """Approve several requests from the inbox. Each is decided on its own; the ones that are not this person's turn are
    reported with the reason and left alone."""
    nos = [str(n) for n in (payload.get("requests") or [])]
    if not nos or len(nos) > 50:
        raise HTTPException(422, "choose between 1 and 50 requests")
    results = approvals.bulk_approve(db, ctx.slug, nos, ctx.user_id, payload.get("comment"))
    approved = [n for n, r in results.items() if "status" in r]
    return {
        "approved": approved,
        "refused": {n: r["error"] for n, r in results.items() if "error" in r},
        "next": {n: decision_followup.request_for_user(db, n, ctx.user_id) for n in approved},
    }


@router.post("/requisitions/{no}/remind-approver")
def remind_approver(no: str, db: Db, ctx: Ctx) -> dict[str, str]:
    """The requester nudges the approver whose turn it is."""
    try:
        return {"reminded": approvals.remind_approver(db, ctx.slug, no, ctx.user_id)}
    except approvals.ApprovalError as exc:
        raise HTTPException(409, str(exc)) from None
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from None


# anyone who can approve, run the store check or raise requests may name a deputy for that work (WP3)
DELEGABLE = ("request.approve", "material.manage", "request.create")


def _deputy_namer(ctx: Ctx, db: Db) -> routing.TenantContext:
    need_any(db, ctx.user_id, *DELEGABLE)
    return ctx


Delegable = Annotated[routing.TenantContext, Depends(_deputy_namer)]


@router.get("/me/deputies")
def my_deputies(db: Db, ctx: Delegable) -> dict[str, Any]:
    """The deputies this person has named for when they are away, and what each stands in for."""
    try:
        return {"deputies": deputies.mine(db, ctx.user_id), "people": deputies.candidates(db, ctx.user_id)}
    except deputies.DeputyError as exc:
        raise HTTPException(409, str(exc)) from None


@router.post("/me/deputies", status_code=201)
def name_deputy(payload: dict[str, Any], db: Db, ctx: Delegable) -> dict[str, int]:
    """Name a deputy for a date range: approvals, the store check, a draft request - whatever the row names."""
    try:
        start, end = date.fromisoformat(str(payload.get("start"))), date.fromisoformat(str(payload.get("end")))
    except ValueError:
        raise HTTPException(422, "start and end must be dates (YYYY-MM-DD)") from None
    try:
        new_id = deputies.name_deputy(
            db,
            ctx.slug,
            ctx.user_id,
            str(payload.get("deputy") or ""),
            start,
            end,
            payload.get("reason"),
            covers=payload.get("covers"),
        )
    except deputies.DeputyError as exc:
        raise HTTPException(409, str(exc)) from None
    return {"id": new_id}


@router.delete("/me/deputies/{delegation_id}")
def remove_deputy(delegation_id: int, db: Db, ctx: Delegable) -> dict[str, str]:
    try:
        deputies.remove(db, ctx.user_id, delegation_id)
    except deputies.DeputyError as exc:
        raise HTTPException(404, str(exc)) from None
    return {"status": "removed"}


@router.post("/requisitions/{no}/reject")
def reject_requisition(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("request.approve"))]
) -> dict[str, Any]:
    result = _approval_action(lambda: approvals.reject(db, no, ctx.user_id, payload.get("reason"), tenant=ctx.slug))
    return {**result, "next": decision_followup.request_for_user(db, no, ctx.user_id)}


@router.post("/requisitions/{no}/return")
def return_requisition(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("request.approve"))]
) -> dict[str, Any]:
    result = _approval_action(
        lambda: approvals.return_for_changes(db, no, ctx.user_id, payload.get("reason"), tenant=ctx.slug)
    )
    return {**result, "next": decision_followup.request_for_user(db, no, ctx.user_id)}


@router.post("/requisitions/{no}/source")
def source_requisition(
    no: str, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("rfq.create"))]
) -> dict[str, Any]:
    """Decide how an approved request is bought and ask suppliers for quotes (the same thing the worker does on approval)."""
    actor, today = sod.user(ctx.user_id), business_today()
    try:
        result = sourcing.source_request(db, ctx.slug, no, actor, as_of=today)
        again = sourcing.source_again(db, ctx.slug, no, actor, as_of=today)
    except sourcing.SourcingError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    sourcing_jobs.start_daily_jobs(ctx.slug)  # a company where the buyer chooses starts its daily jobs here
    summary = sourcing.summary(result)
    if again:  # lines a supplier declined went to quotation again
        summary["rfqs"] = [*summary["rfqs"], *again]
        summary["rfq"] += len(again)
        summary["next"] = summary.get("next") or {
            "message": f"{count(len(again), 'quotation request')} created for what the supplier declined. Review and send.",
            "documents": [{"no": no, "href": f"#/rfqs/{no}"} for no in again],
            "href": f"#/rfqs/{again[0]}",
        }
    return summary


@router.post("/requisitions/{no}/order", status_code=202)
def order_requisition(
    no: str, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("po.create"))]
) -> dict[str, str]:
    """Ask for purchase orders now for the request's lines that are ready (the job the worker runs by itself)."""
    row = db.execute(text("select status from request where no = :n"), {"n": no}).first()
    if row is None:
        raise HTTPException(404, "Not found")
    if row[0] != "approved":
        raise HTTPException(409, "Only an approved request can be ordered")
    worker.enqueue(ctx.slug, "order_request", {"request_no": no})
    return {"status": "queued"}


@router.post("/requisitions/{no}/lines/{line_no}/route")
def change_route(
    no: str,
    line_no: int,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("rfq.create"))],
) -> dict[str, Any]:
    """A buyer tightens a line's buying route ('rfq', at once) or asks to loosen it ('direct' with a supplier and a
    price, which the purchase manager agrees to)."""
    try:
        price = Decimal(str(payload["price"])) if payload.get("price") not in (None, "") else None
    except InvalidOperation:
        raise HTTPException(422, "price is not a number") from None
    try:
        return sourcing.change_route(
            db,
            ctx.slug,
            no,
            line_no,
            str(payload.get("route") or ""),
            sod.user(ctx.user_id),
            reason=str(payload.get("reason") or ""),
            as_of=business_today(),
            supplier_code=payload.get("supplier_code"),
            price=price,
        )
    except sourcing.SourcingError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None


def _rfq_for(r: dict[str, Any], requests: int | None = None) -> str:
    """What an RFQ asks prices for: its request, its period (a period RFQ), or its several requests (a combined one)."""
    if r.get("kind") == "period" and r.get("period_from") and r.get("period_to"):
        return f"{r['period_from']:%d %b %Y} to {r['period_to']:%d %b %Y}"
    if r.get("type") == "combined":
        how_many = requests if requests is not None else int(r.get("requests") or 0)
        return count(how_many, "request")
    return str(r["request_no"])


def _awarded_quotes(db: Session, numbers: list[str]) -> dict[str, dict[str, str]]:
    """What each awarded RFQ was awarded for: everything awarded across its suppliers, as the award stored it (an
    awarded RFQ's comparison is not worked out again for a list). The supplier shown is the one with the most value,
    with "and N more" when the award is split."""
    found: dict[str, dict[str, Any]] = {}
    for row in _rows(
        db,
        f"select a.rfq_no, coalesce(s.trade_name, s.legal_name) as supplier, sum(a.qty * a.price) as total "  # noqa: S608 - a fixed fragment
        f"from award a join supplier s on s.code = a.supplier_code where a.rfq_no = any(:n) and a.{quotes.LIVE} "
        "group by a.rfq_no, a.supplier_code, s.trade_name, s.legal_name order by a.rfq_no, total, a.supplier_code",
        n=numbers,
    ):  # the supplier with the most awarded comes last and stays
        seen = found.get(row["rfq_no"], {"suppliers": 0, "total": Decimal(0)})
        found[row["rfq_no"]] = {
            "supplier": row["supplier"], "suppliers": seen["suppliers"] + 1, "total": seen["total"] + row["total"],
        }  # fmt: skip
    return {
        no: {
            "supplier": f"{f['supplier']} and {f['suppliers'] - 1} more" if f["suppliers"] > 1 else f["supplier"],
            "total": str(round_money(f["total"])),
        }
        for no, f in found.items()
    }


def _best_quotes(db: Session, rows: list[dict[str, Any]], today: date) -> dict[str, dict[str, str]]:
    """The lowest total compared among the quotes of each RFQ that has some, counting only suppliers whose offers all
    meet the must-haves (the most recent hundred RFQs are looked at). An awarded RFQ shows what it was awarded for."""
    found = _awarded_quotes(db, [r["no"] for r in rows if r["status"] == "awarded"])
    with reading_once(db):  # the comparisons share the supplier scores
        for r in [r for r in rows if r["no"] not in found][:100]:
            if best := _best_of(quotes.comparison_as_shown(db, r["no"], today, plan=False)):
                found[r["no"]] = best
    return found


def _best_of(comp: quotes.Comparison) -> dict[str, str] | None:
    """The lowest total compared of one comparison, among suppliers whose offers all meet the must-haves."""
    failing = {o.supplier_code for line in comp.lines for o in line.offers if not o.compliant}
    names = {s["supplier_code"]: s["supplier_name"] for s in comp.suppliers}
    best = selection.best_total(
        [
            (s["supplier_code"], s["total_compared"], s["lines_quoted"])
            for s in comp.suppliers
            if s["supplier_code"] not in failing
        ],
        len(comp.lines),
    )
    return {"supplier": names[best[0]], "total": str(best[1])} if best else None


def _award_waits_for(db: Session, rfq_no: str, user_id: int) -> str:
    """Who an award proposal waits for: the band's approver of a period award, else the Manager."""
    decision = award_approval.as_json(db, rfq_no, user_id)
    if decision and decision["status"] == "waiting":
        return str(decision["delegate_name"] or decision["approver_name"] or short_award.WAITING_FOR)
    return short_award.WAITING_FOR


@router.get("/rfqs", dependencies=[reads("quotations")])
def list_rfqs(db: Db, ctx: Ctx, kind: str | None = None, tab: str | None = None) -> list[dict[str, Any]]:
    today = business_today()
    recent = " order by r.created_at desc, r.no desc limit 500"
    sent = " and r.status = 'sent' order by r.created_at desc, r.no desc"
    rows = _rows(
        db,
        "select r.no, r.status, r.due_date, r.autopilot_cutoff, r.request_no, r.created_at, r.proposal_id, r.kind, r.type, "  # noqa: S608 - fixed suffixes
        "r.delivery_location, "
        "r.period_from, r.period_to, r.confirmed_by, r.confirmed_at, r.review_task_id, c.name as category, "
        "r.sent_at, "
        "(select p.status from proposal p where p.id = r.proposal_id) as proposal_status, "
        "(select count(*) from rfq_line l where l.rfq_no = r.no) as items, "
        "(select jsonb_agg(jsonb_build_object('name', l.description, 'qty', l.qty, 'uom', l.uom) order by l.line_no) "
        "from rfq_line l where l.rfq_no = r.no) as lines, "
        "(select min(l.need_by) from rfq_line l where l.rfq_no = r.no and l.request_no is not null) as need_by, "
        "(select count(distinct l.request_no) from rfq_line l where l.rfq_no = r.no) as requests, "
        "(select count(*) from rfq_supplier s where s.rfq_no = r.no) as vendors, "
        "(select count(*) from rfq_supplier s where s.rfq_no = r.no "
        "and (s.responded_at is not null or s.declined)) as answered, "
        "(select count(distinct q.supplier_code) from quote q where q.rfq_no = r.no) as quoted, "
        "exists (select 1 from award a where a.rfq_no = r.no and a.lapsed_at is null) as has_award, "
        "(select sum(l.qty * rl.est_price) from rfq_line l left join request_line rl on rl.request_no = l.request_no "
        "and rl.line_no = l.request_line_no where l.rfq_no = r.no "
        "having count(*) = count(rl.est_price)) as estimate, "
        "(select jsonb_agg(jsonb_build_object('supplier', coalesce(v.trade_name, v.legal_name), 'state', "
        "case when s.declined then 'Declined' when exists (select 1 from quote q "
        "where q.rfq_no = s.rfq_no and q.supplier_code = s.supplier_code) then 'Quoted' "
        "when s.viewed_at is not null then 'Viewed' when s.invited_at is not null then 'Sent' else 'To send' end) "
        "order by s.supplier_code) from rfq_supplier s join supplier v on v.code = s.supplier_code "
        "where s.rfq_no = r.no) as replies, "
        "exists (select 1 from rfq_counter_offer o where o.rfq_no = r.no and o.response is null "
        "and o.reply_by >= :today) as counter_offer_pending, "
        "coalesce((select array_agg(p.no order by p.no) from po p where p.rfq_no = r.no "
        "and p.status <> 'cancelled'), '{}') as order_nos "
        "from rfq r left join item_category c on c.code = r.category_code "
        "where (cast(:k as text) is null or r.kind = :k)" + (sent if tab == "compare" else recent),
        k=kind or None,
        today=today,
    )
    for row in rows:
        need_by = row["need_by"]
        if row["status"] == "draft" and need_by is not None and row["due_date"] >= need_by:
            calendar = reference.calendar_for_location(db, row["delivery_location"])
            row["due_date"] = cap_reply_due(row["due_date"], need_by, calendar)
    places = regions.names(db)
    best = _best_quotes(
        db, [r for r in rows if r["quoted"] and r["status"] in ("sent", "award_proposed", "awarded")], today
    )
    return [
        {
            "id": r["no"],
            "title": f"{r['category'] or 'Quotation request'}: {count(r['items'], 'item')} for {_rfq_for(r)}",
            "lines": [
                {"name": line["name"], "qty": _qty(Decimal(str(line["qty"]))), "uom": line["uom"]}
                for line in r["lines"] or []
            ],
            "best_quote": best.get(r["no"]),
            "waiting_for": _award_waits_for(db, r["no"], ctx.user_id) if r["status"] == "award_proposed" else None,
            "kind": r["kind"],
            "type": r["type"],
            "period_from": r["period_from"].isoformat() if r["period_from"] else None,
            "period_to": r["period_to"].isoformat() if r["period_to"] else None,
            "confirmed_by": r["confirmed_by"],
            "confirmed_at": _iso(r["confirmed_at"]),
            "review_task_id": r["review_task_id"],
            "status": r["status"],
            "vendor_count": r["vendors"],
            "quote_count": r["quoted"],
            "ready_to_award": r["status"] == "sent"
            and not r["has_award"]
            and board_rules.ready_to_award(r["quoted"], r["answered"], r["vendors"], r["due_date"], today),
            "silent_suppliers": max(r["vendors"] - r["answered"], 0) if r["due_date"] < today else 0,
            "replies": r["replies"] or [],
            "estimate": _money(r["estimate"]),
            "counter_offer_pending": r["counter_offer_pending"],
            "order_nos": list(r["order_nos"]),
            "mine": r["confirmed_by"] == ctx.user_id,
            "sent_at": _iso(r["sent_at"]),
            "can_remind": r["status"] == "sent"
            and r["due_date"] >= business_today()
            and can(db, ctx.user_id, "rfq.send", location=r["delivery_location"]),
            "can_edit_invitees": r["status"] == "draft"
            and r["confirmed_at"] is None
            and can(db, ctx.user_id, "rfq.send", location=r["delivery_location"]),
            "due_date": r["due_date"].isoformat(),
            "quote_cutoff_at": _iso(autopilot_buying.cutoff_of(r)),
            "request_no": r["request_no"],
            "category": r["category"],
            "location": places.get(r["delivery_location"], r["delivery_location"]),
            "created_at": _iso(r["created_at"]),
            "waiting_to_send": r["status"] == "draft" and r["proposal_status"] == "pending",
        }
        for r in rows
    ]


@router.get("/rfqs/activity-summary", dependencies=[reads("quotations")])
def rfq_activity_summary(db: Db, ctx: Ctx, mine: bool = False) -> dict[str, Any]:
    """Month-to-date RFQ activity, using sent dates, supplier replies and awarded savings."""
    today = business_today()
    row = _rows(
        db,
        """
        with sent as (
            select no, (sent_at at time zone 'Asia/Kolkata')::date as sent_on from rfq
            where (sent_at at time zone 'Asia/Kolkata')::date between :start and :today
              and (not :mine or confirmed_by = :user)
        ), replies as (
            select count(*) as invited,
                   count(*) filter (
                       where s.declined or s.responded_at is not null
                          or exists (select 1 from quote q where q.rfq_no = s.rfq_no and q.supplier_code = s.supplier_code)
                   ) as answered
            from rfq_supplier s join sent r on r.no = s.rfq_no
            where s.invited_at is not null
        ), first_awards as (
            select r.no, min(a.awarded_on) - r.sent_on as days
            from sent r join award a on a.rfq_no = r.no
            where a.awarded_on between r.sent_on and :today
            group by r.no, r.sent_on
        )
        select (select count(*) from sent) as sent, replies.*,
               (select avg(days) from first_awards) as days_to_award,
               (select sum(a.negotiation_saving) from award a join rfq r on r.no = a.rfq_no
                where a.awarded_on between :start and :today and (not :mine or r.confirmed_by = :user)) as saving
        from replies
        """,
        start=today.replace(day=1),
        today=today,
        mine=mine,
        user=ctx.user_id,
    )[0]
    return {
        "sent": row["sent"],
        "invited": row["invited"],
        "answered": row["answered"],
        "reply_pct": round(Decimal(100) * row["answered"] / row["invited"]) if row["invited"] else None,
        "days_to_award": _qty(round(row["days_to_award"], 1)) if row["days_to_award"] is not None else None,
        "negotiation_saving": _money(row["saving"]),
    }


def _latest_award(db: Session, rfq_no: str) -> dict[str, Any]:
    """When the live award was made and by whom (the buyer, or the proposer once the Manager has approved)."""
    row = db.execute(
        text(
            "select a.awarded_on, coalesce(up.display_name, ou.name, a.by_user) from award a "  # noqa: S608
            "left join user_profile up on cast(up.user_id as text) = a.by_user "
            "left join org_user ou on ou.code = a.by_user "
            f"where a.rfq_no = :n and a.lapsed_at is null and {quotes.LIVE} order by a.at desc limit 1"
        ),
        {"n": rfq_no},
    ).first()
    return {"awarded_on": row[0].isoformat() if row and row[0] else None, "awarded_by": row[1] if row else None}


# whoever may decide a late quote below the Manager (Operations) reads the quotation request on the decision page
RFQ_READERS = Depends(require_any(*SCREENS["quotations"], short_award.LATE_PERMISSION, what=WORDS["quotations"]))


@router.get("/rfqs/{no}", dependencies=[RFQ_READERS])
def get_rfq(no: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    rows = _rows(
        db,
        "select r.*, c.name as category from rfq r left join item_category c on c.code = r.category_code where r.no = :n",
        n=no,
    )
    if not rows:
        raise HTTPException(404, "Not found")
    r = rows[0]
    due = sourcing.reply_due(db, r, pending=r["status"] == "draft")
    lines = _rows(
        db,
        "select l.*, d.suggested_qty, d.suggestion, sd.route, sd.route_rule, sd.reason, i.base_uom, i.attributes, "
        "rl.est_price, rl.est_source, "
        "(select c.proposal_id from consolidation_line c where c.request_no = l.request_no "
        "and c.request_line_no = l.request_line_no order by c.proposal_id desc limit 1) as consolidation_proposal_id "
        "from rfq_line l left join period_demand_line d on d.id = l.period_line_id left join item i on i.code = l.item_code "
        "left join request_line rl on rl.request_no = l.request_no and rl.line_no = l.request_line_no "
        "left join sourcing_decision sd on sd.request_no = l.request_no and sd.line_no = l.request_line_no "
        "where l.rfq_no = :n order by l.line_no",
        n=no,
    )
    # the material request (and the order or document behind it) whose shortage a request line buys, where there is one
    buys = _rows(
        db,
        "select b.request_no, b.request_line_no, mr.no as mr_no, mr.source_kind, mr.order_no as source_doc "
        "from material_request_buy b join material_request_line ml on ml.id = b.mr_line_id "
        "join material_request mr on mr.no = ml.mr_no "
        "where (b.request_no, b.request_line_no) in (select request_no, request_line_no from rfq_line "
        "where rfq_no = :n and request_no is not null) order by b.request_no, b.request_line_no, mr.no, ml.line_no",
        n=no,
    )
    sources: dict[tuple[Any, Any], list[dict[str, Any]]] = {}
    for b in buys:
        sources.setdefault((b["request_no"], b["request_line_no"]), []).append(
            {"mr_no": b["mr_no"], "source_kind": b["source_kind"], "source_doc": b["source_doc"]}
        )
    suppliers = _rows(
        db,
        "select s.supplier_code, coalesce(v.trade_name, v.legal_name) as name, s.email, s.invited_at, s.send_error, "
        "s.responded_at, s.viewed_at, s.declined, s.reminders_sent, s.last_reminded_at, s.line_nos, "
        "exists (select 1 from quote q where q.rfq_no = s.rfq_no and q.supplier_code = s.supplier_code) as quoted "
        "from rfq_supplier s join supplier v on v.code = s.supplier_code "
        "where s.rfq_no = :n order by s.supplier_code",
        n=no,
    )

    def state(s: dict[str, Any]) -> str:
        if s["declined"]:
            return "declined"
        if s["responded_at"]:
            return "replied"
        if s["invited_at"]:
            return "invited"
        return "failed" if s["send_error"] else "not yet sent"

    comparison_scope = {"type": "rfq", "ref": no}
    show_why = any(ai_feed.can_act_on(db, ctx.user_id, comparison_scope, a) for a in (*QUOTATIONS, *CONTRACTS))
    today = business_today()
    comparison = quotes.comparison_as_shown(db, no, today, explain=show_why)
    policy = input_policy.load(db)
    award_waiting = short_award.as_json(db, no, ctx.user_id, today)
    if award_waiting and award_waiting["can_decide"] and (request_no := r["request_no"]):
        reader = track.Reader(db, ctx.user_id)
        if reader.can_read("request", request_no):
            request = (
                db.execute(
                    text(
                        "select total_value, budget_check from request where no = :no and status in ('approved', 'closed')"
                    ),
                    {"no": request_no},
                )
                .mappings()
                .first()
            )
            if request:
                award_waiting["approved_request_value"] = _money(request["total_value"])
                if reader.has("request", request_no, "budget.view"):
                    statuses = {check.get("status") for check in request["budget_check"] or []}
                    award_waiting["request_budget_status"] = next(
                        (status for status in ("over", "warn") if status in statuses),
                        "ok" if statuses == {"ok"} else None,
                    )
    return {
        "id": r["no"],
        "title": f"{r['category'] or 'Quotation request'}: {count(len(lines), 'item')} for "
        f"{_rfq_for(r, len({line['request_no'] for line in lines if line['request_no']}))}",
        "kind": r["kind"],
        "type": r["type"],
        "period_from": r["period_from"].isoformat() if r["period_from"] else None,
        "period_to": r["period_to"].isoformat() if r["period_to"] else None,
        "review_task_id": r["review_task_id"],
        "confirmed_by": r["confirmed_by"],
        "confirmed_at": _iso(r["confirmed_at"]),
        "confirmed_via": r["confirmed_via"],
        "award_decision": award_approval.as_json(db, no, ctx.user_id, supplier_why_allowed=show_why),
        "award_waiting": award_waiting,
        **_latest_award(db, no),
        "short_award_approved": any(line.awarded for line in comparison.lines) and short_award.was_approved(db, no),
        "status": r["status"],
        "category_code": r["category_code"],
        "category_name": r["category"],
        "delivery_location": r["delivery_location"],
        "delivery_location_name": regions.names(db).get(r["delivery_location"]) if r["delivery_location"] else None,
        "min_quotes": r["min_quotes"],
        "min_quotes_rule": r["min_quotes_rule"],
        "prospects_to_invite": rfq_prospects.prospects_for(db, no) if r["status"] in ("draft", "sent") else [],
        "request_no": r["request_no"],
        "due_date": due.isoformat(),
        "quote_cutoff_at": _iso(autopilot_buying.cutoff_of({**r, "due_date": due})),
        "created_at": _iso(r["created_at"]),
        "sent_at": _iso(r["sent_at"]),
        "note": r["note"],
        "proposal_id": r["proposal_id"],
        "items": [line["description"] for line in lines],
        "lines": [
            {
                "line_no": line["line_no"],
                "item_code": line["item_code"],
                "name": line["description"],
                "qty": _qty(line["qty"]),
                "uom": line["uom"],
                "need_by": line["need_by"].isoformat() if line["need_by"] else None,
                "estimate": _money(round_money(line["qty"] * line["est_price"]))
                if line["est_price"] is not None
                else None,
                "estimate_source": line["est_source"],
                "whole_quantity": policy.whole(
                    line["uom"], line["attributes"] if line["uom"] == line["base_uom"] else None
                ),
                "suggested_qty": _qty(line["suggested_qty"]) if line["suggested_qty"] is not None else None,
                "suggestion": line["suggestion"],
                "request_no": line["request_no"],
                "request_line_no": line["request_line_no"],
                "consolidation_proposal_id": line["consolidation_proposal_id"],
                "route": line["route"],
                "route_rule": line["route_rule"],
                "reason": sourcing.quotation_reason(line["reason"], r["min_quotes"]),
                "sources": sources.get((line["request_no"], line["request_line_no"])),
            }
            for line in lines
        ],
        "suppliers": [
            {
                "code": s["supplier_code"],
                "name": s["name"],
                "email": s["email"],
                "invited_at": _iso(s["invited_at"]),
                "responded_at": _iso(s["responded_at"]),
                "error": s["send_error"],
                "reminders": s["reminders_sent"],
                "last_reminded_at": _iso(s["last_reminded_at"]),
                "viewed_at": _iso(s["viewed_at"]),
                "state": state(s),
                "asked_lines": sorted(s["line_nos"]) if s["line_nos"] else None,
                "asked": line_scope.words(s["line_nos"], lines),
                "display_state": (
                    "Declined"
                    if s["declined"]
                    else "Quoted"
                    if s["quoted"]
                    else "Viewed"
                    if s["viewed_at"]
                    else "Sent"
                    if s["invited_at"]
                    else "Send failed"
                    if s["send_error"]
                    else "To send"
                ),
            }
            for s in suppliers
        ],
        "best_quote": _awarded_quotes(db, [no]).get(no)
        if r["status"] == "awarded"
        else _best_of(comparison)
        if r["status"] in ("sent", "award_proposed")
        else None,  # the list's Value column, so list and page agree
        "estimate": _money(sum(line["qty"] * line["est_price"] for line in lines))
        if lines and all(line["est_price"] is not None for line in lines)
        else None,
        "gst_rates": [_qty(rate) for rate in input_policy.gst_rates(db, today)],
        "max_quantity": _qty(policy.max_qty),
        "comparison": _comparison_json(db, comparison, r["status"], ctx.user_id),
        "drafts": [_draft_json(d) for d in replies.drafts_of(db, no)],
        **quote_api.rfq_extras(db, dict(r), ctx, comparison),
    }


@router.get("/rfqs/{no}/quote-form", dependencies=[reads("quotations")])
def rfq_quote_form(no: str, db: Db, ctx: Ctx) -> Response:
    """The Excel quote form: the same sheet the invitation mail carries, for a buyer to download and hand out."""
    found = _rows(db, "select * from rfq where no = :n", n=no)
    if not found:
        raise HTTPException(404, "Not found")
    found[0]["due_date"] = sourcing.reply_due(db, found[0], pending=found[0]["status"] == "draft")
    sheet = quote_sheet.build(found[0], sourcing.rfq_lines(db, no), sourcing.company_name(db))
    return Response(
        sheet,
        media_type=quote_sheet.CONTENT_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{no}-quotation-form.xlsx"'},
    )


@router.post("/replenishment/run")
def run_replenishment(
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("replenishment.run"))],
) -> dict[str, Any]:
    """Preview (dry_run) or create the requests for stock at its reorder point, and send them through approval."""
    result = replenishment.run(
        db,
        as_of=business_today(),
        actor=sod.user(ctx.user_id),
        dry_run=bool(payload.get("dry_run", True)),
        tenant=ctx.slug,
        submit=bool(payload.get("submit", True)),
    )
    return replenishment.summary(result)


_PO_STATUS = {"submitted": "pending"}


def _money(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _comparison_json(db: Session, comp: quotes.Comparison, status: str, user_id: int) -> dict[str, Any]:
    return {
        "min_quotes": comp.min_quotes,
        "min_quotes_rule": comp.min_quotes_rule,
        "counting": comp.counting,
        "quotes_received": comp.quotes_received,
        "invited": comp.invited,
        "waiting_for": comp.waiting_for,
        "rule": comp.rule,
        "rule_version": comp.rule_version,
        "rule_from": comp.rule_from.isoformat() if comp.rule_from else None,
        "method": comp.method,
        "weights": {name: _qty(value) for name, value in comp.weights.items()},
        "basis": comp.basis,
        "cost_of_money_pct": _qty(comp.cost_of_money_pct),
        "shortest_credit_days": comp.shortest_credit_days,
        "neutral_mark": str(comp.neutral_mark),
        "recommended_supplier": comp.recommended_supplier,
        "why_recommended": comp.why_recommended,
        "award_plan": comp.award_plan,
        "award_reasons": [{"code": code, "label": label} for code, label in selection.AWARD_REASONS.items()],
        "can_quote": status == "sent" and can_anywhere(db, user_id, "rfq.create"),
        "can_award": status == "sent" and comp.quotes_received > 0 and can_anywhere(db, user_id, "rfq.create"),
        "suppliers": [
            {
                "code": s["supplier_code"],
                "name": s["supplier_name"],
                "quote_no": s["quote_no"],
                "revision": s["revision"],
                "valid_until": s["valid_until"].isoformat() if s["valid_until"] else None,
                "freight": _money(s["freight"]),
                "packing_forwarding": _money(s["packing_forwarding"]),
                "total_before_gst": _money(s["total_before_gst"]),
                "total_gst": _money(s["total_gst"]),
                "total_with_gst": _money(s["total_with_gst"]),
                "total_compared": _money(s["total_compared"]),
                "payment_days": s["quoted_payment_days"],
                "warranty_months": s["warranty_months"],
                "lines_quoted": s["lines_quoted"],
                "asked_lines": s.get("asked_lines"),
                "channel": s["channel"],
                "deviations": s["deviations"],
                "msme": s["msme_category"] in ("micro", "small", "medium"),
                "history": s["history"],
                "history_receipts": s["history_receipts"],
                "new_supplier": s["new_supplier"],
                "risks": s["risks"],
                "insurance": _money(s["insurance"]),
                "one_off_charge": _money(s["one_off_charge"]),
                "one_off_label": s["one_off_label"],
                "one_off_per_unit": _money(s["one_off_per_unit"]),
                "one_off_qty": _qty(s["one_off_qty"]) if s["one_off_qty"] is not None else None,
                "one_off_uom": s["one_off_uom"],
                "freight_included": s["freight_included"],
                "min_order_value": _money(s["min_order_value"]),
                "all_or_none": s["all_or_none"],
                "price_basis": s["price_basis"],
                "price_metal": s["price_metal"],
                "price_base_rate": _money(s["price_base_rate"]),
                "price_base_uom": s["price_base_uom"],
                "goods_value": _money(s["goods_value"]),
                "must_met": s["must_met"],
                "must_total": s["must_total"],
                "delivery_date": s["delivery_date"].isoformat() if s["delivery_date"] else None,
                "terms_worth": _money(s["terms_worth"]),
                "score_table": s["score_table"],
            }
            for s in comp.suppliers
        ],
        "asked": comp.asked,
        "supplier_limit_note": comp.supplier_limit_note,
        "lines": [
            {
                "rfq_line_no": line.rfq_line_no,
                "name": line.name,
                "qty": _qty(line.qty),
                "uom": line.uom,
                "need_by": line.need_by.isoformat() if line.need_by else None,
                "recommended": line.recommended,
                "walk_away": _money(line.walk_away),
                "why": line.why,
                "explanation": line.explanation,
                "awarded": line.awarded,
                "award_reason": line.award_reason,
                "award_reason_code": line.award_reason_code,
                "award_overridden": line.award_overridden,
                **(
                    {"supplier_allocation": jsonable_encoder(line.supplier_allocation, custom_encoder={Decimal: str})}
                    if line.supplier_allocation
                    else {}
                ),
                "awarded_parts": [{"supplier_code": s, "qty": _qty(q)} for s, q in line.awarded_parts],
                "needs_question": line.needs_question,
                "cheapest": line.cheapest,
                "qualifying": line.qualifying,
                "split": {
                    "worthwhile": line.split.worthwhile,
                    "reason": line.split.reason({o.supplier_code: o.supplier_name for o in line.offers}, line.uom),
                    "saving": _money(line.split.saving),
                    "saving_pct": str(line.split.saving_pct),
                    "min_saving_pct": str(line.split.min_saving_pct),
                    "parts": [{"supplier_code": p.supplier_code, "qty": _qty(p.qty)} for p in line.split.parts],
                }
                if line.split
                else None,
                "offers": [
                    {
                        "supplier_code": o.supplier_code,
                        "supplier_name": o.supplier_name,
                        "quote_no": o.quote_no,
                        "unit_price": _money(o.unit_price),
                        "discount_pct": _qty(o.discount_pct),
                        "net_price": _money(o.net_price),
                        "value": _money(o.value),
                        "gst_rate": _qty(o.gst_rate),
                        "delivery_days": o.delivery_days,
                        "delivery_date": o.delivery_date.isoformat() if o.delivery_date else None,
                        "flags": o.flags,
                        "checks": [{"name": c.name, "pass": c.passed, "detail": c.detail} for c in o.checks],
                        "compliant": o.compliant,
                        "charges": _money(o.charges),
                        "tax": _money(o.tax),
                        "landed": _money(o.landed),
                        "cost": _money(o.cost),
                        "rank": o.rank,
                        "qty_offered": _qty(o.qty_offered) if o.qty_offered is not None else None,
                        "payment_days": o.payment_days,
                        "last_price": _money(o.last_price),
                        "questions": o.questions,
                        "score": _money(o.score),
                        "counts": o.counts,
                        "why_not": o.why_not,
                        "supplier_status": o.supplier_status,
                    }
                    for o in line.offers
                ],
            }
            for line in comp.lines
        ],
    }


def _decimal(value: Any, field: str, default: Decimal | None = None) -> Decimal:
    if value in (None, "") and default is not None:
        return default
    try:
        return input_rules.number(value, field.replace("_", " ").capitalize())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


def _shown(value: Any) -> str | None:
    """A value of a draft line as text; one left empty (not confirmed in the document) stays empty."""
    return None if value is None else str(value)


def _draft_json(d: dict[str, Any]) -> dict[str, Any]:
    reading = d["reading"] or {}
    proposal = d["proposal"] or {}
    return {
        "id": d["id"],
        "rfq_no": d["rfq_no"],
        "supplier_code": d["supplier_code"],
        "supplier_name": d["supplier_name"],
        "from": d["from_addr"],
        "subject": d["subject"],
        "intent": d["intent"],
        "status": d["status"],
        "confidence": str(d["confidence"]) if d["confidence"] is not None else None,
        "problems": d["problems"],
        "assumptions": d["assumptions"],
        "check_notes": [note for note in d["assumptions"] or [] if note != replies.UNAUTHENTICATED],
        "sender_auth": d.get("sender_auth"),
        "sender_warning": sender_auth.warning(d.get("sender_auth")),
        "decline_reason": reading.get("decline_reason"),
        "question": reading.get("question"),
        "valid_until": proposal.get("valid_until"),
        "freight": proposal.get("freight"),
        "packing_forwarding": proposal.get("packing_forwarding"),
        "lines": [
            {
                "rfq_line_no": ln["rfq_line_no"],
                "name": ln["name"],
                "unit_price": _shown(ln["unit_price"]),
                "gst_rate": _shown(ln["gst_rate"]),
                "discount_pct": _shown(ln["discount_pct"]),
                "to_enter": ln.get("to_enter") or [],
                "delivery_days": ln["delivery_days"],
                "delivery_on": ln.get("delivery_on"),
                "notes": ln["notes"],
            }
            for ln in proposal.get("lines", [])
        ],
        "quote_no": d["quote_no"],
        "created_at": _iso(d["created_at"]),
    }


@router.post("/quote-drafts/{draft_id}/confirm")
def confirm_quote_draft(
    draft_id: int,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("rfq.create"))],
) -> dict[str, Any]:
    """A buyer confirms what was read from a supplier's email (optionally correcting line values first)."""
    try:
        edits = {int(k): dict(v) for k, v in dict(payload.get("edits", {})).items()}
        return replies.confirm_draft(db, ctx.slug, draft_id, sod.user(ctx.user_id), as_of=business_today(), edits=edits)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, f"the correction could not be read: {exc}") from None
    except replies.ReplyError as exc:
        raise HTTPException(409, str(exc)) from None


@router.post("/quote-drafts/{draft_id}/dismiss")
def dismiss_quote_draft(
    draft_id: int,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("rfq.create"))],
) -> dict[str, str]:
    try:
        replies.dismiss_draft(db, draft_id, sod.user(ctx.user_id), payload.get("note"))
    except replies.ReplyError as exc:
        raise HTTPException(409, str(exc)) from None
    return {"status": "dismissed"}


@router.post("/quote-drafts/{draft_id}/read-again", dependencies=[ratelimit.limited("model")])
def read_quote_draft_again(
    draft_id: int, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("rfq.create"))]
) -> dict[str, Any]:
    """A buyer has a supplier's reply read again: the old draft is closed and the mail becomes one new draft."""
    try:
        new = replies.read_again(
            db, ctx.slug, draft_id, sod.user(ctx.user_id), assistant_gateway(), as_of=business_today()
        )
    except replies.ReplyError as exc:
        raise HTTPException(409, str(exc)) from None
    return {"draft_id": new}


@router.post("/rfqs/{no}/quotes")
def enter_rfq_quote(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("rfq.create"))]
) -> dict[str, Any]:
    """A buyer enters what a supplier offered (it arrived by email or phone, or on paper)."""
    today = business_today()
    try:
        data = quotes.QuoteInput(
            supplier_code=str(payload.get("supplier_code", "")),
            valid_until=input_rules.day(payload["valid_until"], "Valid until") if payload.get("valid_until") else None,
            payment_terms_code=payload.get("payment_terms_code") or None,
            delivery_terms=payload.get("delivery_terms") or None,
            packing_forwarding=_decimal(payload.get("packing_forwarding"), "packing_forwarding", Decimal(0)),
            freight=_decimal(payload.get("freight"), "freight", Decimal(0)),
            insurance=_decimal(payload.get("insurance"), "insurance", Decimal(0)),
            one_off_charge=_decimal(payload.get("one_off_charge"), "one_off_charge", Decimal(0)),
            one_off_label=payload.get("one_off_label") or None,
            freight_included={"supplier": True, "us": False}.get(str(payload.get("freight_paid_by") or "")),
            min_order_value=_decimal(payload["min_order_value"], "min_order_value")
            if payload.get("min_order_value") not in (None, "")
            else None,
            all_or_none=payload["all_or_none"] is True if "all_or_none" in payload else None,
            price_basis=payload.get("price_basis") or "firm",
            price_metal=payload.get("price_metal") or None,
            price_base_rate=_decimal(payload["price_base_rate"], "price_base_rate")
            if payload.get("price_base_rate") not in (None, "")
            else None,
            price_base_uom=payload.get("price_base_uom") or None,
            warranty_months=input_rules.integer(payload["warranty_months"], "Warranty months")
            if payload.get("warranty_months") not in (None, "")
            else None,
            deviations=payload.get("deviations") or None,
            lines=[
                quotes.QuoteLineInput(
                    rfq_line_no=input_rules.integer(line.get("rfq_line_no"), "Quote line number", minimum=1),
                    unit_price=_decimal(line.get("unit_price"), "unit_price"),
                    gst_rate=_decimal(line.get("gst_rate"), "gst_rate"),
                    discount_pct=_decimal(line.get("discount_pct"), "discount_pct", Decimal(0)),
                    delivery_days=input_rules.integer(line["delivery_days"], "Delivery days")
                    if line.get("delivery_days") not in (None, "")
                    else None,
                    offered_brand=line.get("offered_brand") or None,
                    moq=_decimal(line["moq"], "moq") if line.get("moq") not in (None, "") else None,
                    deviation=line.get("deviation") or None,
                    qty=_decimal(line["qty"], "qty") if line.get("qty") not in (None, "") else None,
                )
                for line in payload.get("lines", [])
            ],
        )
        quote_no = quotes.enter_quote(db, no, data, sod.user(ctx.user_id))
    except (ValueError, quotes.QuoteInputError) as exc:
        raise HTTPException(422, str(exc)) from None
    except (AttributeError, KeyError, TypeError):
        raise HTTPException(422, "Give the item lines and prices for this quote.") from None
    except quotes.QuoteError as exc:
        raise HTTPException(409, str(exc)) from None
    auto = quotes.auto_award(
        db, ctx.slug, no, as_of=today
    )  # only when the autonomy gate allows it and nothing is in doubt
    return {"quote_no": quote_no, "auto_awarded": auto is not None}


@router.post("/rfqs/{no}/award", response_model=None)
def award_rfq(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("rfq.create"))]
) -> dict[str, Any] | JSONResponse:
    """A buyer selects the supplier of each line (choices: line to supplier), or shares a line between suppliers
    (splits: line to a list of [supplier, quantity])."""
    try:
        choices = {int(k): str(v) for k, v in dict(payload.get("choices", {})).items()}
        splits = {
            int(k): [(str(s), _decimal(q, "qty")) for s, q in parts]
            for k, parts in dict(payload.get("splits", {})).items()
        }
        done = quotes.award(
            db,
            no,
            choices,
            sod.user(ctx.user_id),
            reason=payload.get("reason"),
            reason_code=payload.get("reason_code") or None,
            as_of=business_today(),
            tenant=ctx.slug,
            splits=splits,
            regret_notes=payload.get("regret_notes", True) is not False,
            tell_others=payload.get("tell_others", True) is not False,  # the tick box is on by default
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, f"the selection could not be read: {exc}") from None
    except quotes.QuoteError as exc:
        message, period = (
            str(exc),
            db.execute(text("select kind from rfq where no = :n"), {"n": no}).scalar() == "period",
        )
        # a missing reason is an input error on a period RFQ (block 5); operational RFQs keep their 409
        raise HTTPException(422 if period and message.startswith("a reason is required") else 409, message) from None
    if done.decision is not None:  # a period RFQ: the band's approver decides (task 12.2)
        return JSONResponse(
            {
                "status": "award_proposed", "decision_id": done.decision.decision_id,
                "proposal_id": done.decision.proposal_id, "approver": done.decision.approver,
                "approver_name": done.decision.approver_name, "value_total": str(done.decision.value_total),
                "awarded": {str(k): v for k, v in done.awarded.items()},
            },
            status_code=202,
        )  # fmt: skip
    if done.proposal_id is not None:
        return {
            "status": "waiting",
            "proposal_id": done.proposal_id,
            "message": done.why,
            "awarded": {},
            "overridden": done.overridden,
            "complete": False,
            "conditional": [],
        }
    conditional = [
        f"{line}: {s}"
        for line, s in db.execute(
            text(
                "select rfq_line_no, supplier_code from award where rfq_no = :n and conditional and lapsed_at is null "
                "and status = 'final'"
            ),
            {"n": no},
        )
    ]
    return {
        "awarded": {str(k): v for k, v in done.awarded.items()},
        "overridden": done.overridden,
        "complete": done.complete,
        **({"conditional": conditional} if conditional else {}),
    }


@router.post("/rfqs/{no}/award/preview")
def preview_award(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("rfq.create"))]
) -> dict[str, Any]:
    """What the small-decision limits say about this selection, before it is made (the award panel)."""
    try:
        choices = {int(k): str(v) for k, v in dict(payload.get("choices", {})).items()}
        splits = {
            int(k): [(str(s), _decimal(q, "qty")) for s, q in parts]
            for k, parts in dict(payload.get("splits", {})).items()
        }
        return quotes.award_preview(db, no, choices, splits, ctx.user_id, business_today())
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, f"the selection could not be read: {exc}") from None
    except quotes.QuoteError as exc:
        raise HTTPException(409, str(exc)) from None


@router.get("/rfqs/{no}/suppliers/{supplier_code}/pdf", dependencies=[reads("quotations")])
def rfq_pdf(no: str, supplier_code: str, db: Db, ctx: Ctx) -> Response:
    """The quotation request as a printable PDF for one supplier that was asked."""
    try:
        pdf = rfq_document.rfq_document(db, no, supplier_code)
    except rfq_document.RfqDocumentError:
        raise HTTPException(404, "Not found") from None
    return Response(
        pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{no}-{supplier_code}.pdf"'},
    )


def _po(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": r["no"],
        "supplier": r["supplier_name"],
        "supplier_code": r["supplier_code"],
        "amount": str(r["total"]),
        "taxable": str(r["taxable"]),  # before GST: what the approval limits compare (owner, 11 Dec)
        "status": _PO_STATUS.get(r["status"], r["status"]),
        "request_no": r["request_no"],
        "created_at": _iso(r["created_at"]),
        "held": bool(r["hold_reason"]),
        "po_type": r["po_type"],
        "tier": r["approval_tier"],
        "approver": "the system (touchless)" if r["touchless"] else r["approvers"],  # never the buyer who made it
        "ship_to": r["ship_to_location"],
        "ship_to_name": r["ship_to_name"],
        "touchless": bool(r["touchless"]),
        "touchless_note": r["touchless_note"],
        "automatic_issue": presentation.automatic_issue(r),
        "human_approval_role": r["human_approval_role"],
    }


_PO_SELECT = (
    "select p.*, coalesce(s.trade_name, s.legal_name) as supplier_name, loc.name as ship_to_name, b.name as buyer_name, "
    "(select a.name from po_approval_step st join org_user a on a.code = coalesce(st.delegate, st.approver) "
    "where st.po_no = p.no and st.round = p.approval_round and st.status = 'pending' limit 1) as waiting_for, "
    "(select string_agg(a.name, ' then ' order by st.step) from po_approval_step st "
    "join org_user a on a.code = coalesce(st.acted_by, st.delegate, st.approver) "
    "where st.po_no = p.no and st.round = p.approval_round and st.status <> 'cancelled') as approvers, "
    "(select st.role from po_approval_step st where st.po_no = p.no and st.round = p.approval_round "
    "and st.status = 'approved' and st.acted_by is not null order by st.step desc limit 1) as human_approval_role, "
    "av.approved_by "
    "from po p join supplier s on s.code = p.supplier_code left join location loc on loc.code = p.ship_to_location "
    "left join org_user b on b.code = p.buyer "
    "left join po_approved_version av on av.po_no = p.no and av.version = p.approved_version"
)


@router.get("/purchase-orders", dependencies=[reads("orders_read")])
def list_purchase_orders(db: Db, ctx: Ctx, tab: str | None = None) -> list[dict[str, Any]]:
    where = ""
    args: dict[str, Any] = {}
    if tab == "late":
        where = " where p.status = any(:states)"
        args["states"] = list(board_rules.DELIVERY_ORDER_STATES)
    elif tab == "answer":
        where = " where p.status = 'sent' or exists (select 1 from po_change c where c.po_no = p.no and c.status = 'proposed')"
    limit = "" if where else " limit 500"
    rows = _rows(db, _PO_SELECT + where + " order by p.created_at desc, p.no desc" + limit, **args)
    if not rows:
        return []
    now = business_now()
    numbers = [row["no"] for row in rows]
    titles = presentation.line_titles(db, numbers)
    lines: dict[str, list[dict[str, Any]]] = {}
    for line in _rows(
        db,
        "select po_no, line_no, description as name, item_code, qty, uom, received_qty, promised_date, need_by, "
        "short_closed_qty, status "
        "from po_line where po_no = any(:orders) order by po_no, line_no",
        orders=numbers,
    ):
        lines.setdefault(line["po_no"], []).append(line)
    changes = {
        r["po_no"]: {"kind": r["kind"], "new_value": r["new_value"]}
        for r in _rows(
            db,
            "select distinct on (c.po_no) c.po_no, c.kind, c.new_value from po_change c join po p on p.no = c.po_no "
            "where c.po_no = any(:orders) and (c.po_version is null or c.po_version = p.version) "
            "and c.status in ('proposed', 'waiting_approval') order by c.po_no, c.id desc",
            orders=numbers,
        )
    }
    proposed = {
        row["po_no"]
        for row in _rows(
            db,
            "select distinct po_no from po_change where po_no = any(:orders) and status = 'proposed'",
            orders=numbers,
        )
    }
    dispatched = {
        r["po_no"]
        for r in _rows(
            db,
            "select distinct d.po_no from dispatch_note d join po p on p.no = d.po_no and p.version = d.po_version "
            "where d.po_no = any(:orders)",
            orders=numbers,
        )
    }
    release_rows = {
        row["po_no"]: row
        for row in _rows(
            db,
            "select a.* from autopilot_po_release a join po p on p.no = a.po_no and p.version = a.version "
            "where a.po_no = any(:orders)",
            orders=numbers,
        )
    }
    sending = dispatch.pending_sends(
        ctx.slug, [(r["no"], r["version"]) for r in rows if r["status"] == "approved" and not r["hold_reason"]]
    )
    person = approvals.org_code_of(db, ctx.user_id)
    assigned = set()
    if person and rows:
        assigned = {
            step["po_no"]
            for step in _rows(
                db,
                "select st.po_no from po_approval_step st join po p on p.no = st.po_no "
                "where st.round = p.approval_round and st.status = 'pending' "
                "and :code in (st.approver, st.delegate) and st.po_no = any(:orders)",
                code=person,
                orders=[row["no"] for row in rows],
            )
        }
    reminded = manual_reminders.last_sent(db, numbers)
    # the same check the approve route applies (it locks each order: take them in one order so two lists never deadlock)
    approvable = {no for no in sorted(assigned) if po_workflow.can_act(db, no, ctx.user_id)}
    # lateness in working days of the place the goods go to
    calendars = {place: reference.calendar_for_location(db, place) for place in {r["ship_to_location"] for r in rows}}
    return [
        {
            **_po(r),
            "can_approve": r["no"] in approvable,
            "reminded_at": _iso(reminded.get(r["no"])),
            "sending": r["no"] in sending,
            "sent_at": _iso(r["sent_at"]),
            "title": titles.get(r["no"]),
            **_po_register_facts(
                r,
                now,
                lines.get(r["no"], []),
                changes.get(r["no"]),
                r["no"] in dispatched,
                calendars[r["ship_to_location"]],
            ),
            "autopilot_release": _po_undo(db, ctx, r, now, release_rows.get(r["no"])),
            "waiting_for": r["waiting_for"],
            "mine": bool(person and (r["buyer"] == person or r["no"] in assigned)),
            "buyer_name": r["buyer_name"],
            "supplier_answer_pending": r["status"] == "sent" or r["no"] in proposed,
            "supplier_change_pending": r["no"] in proposed,
        }
        for r in rows
    ]


@router.get("/buyer-menu-counts")
def buyer_menu_counts(db: Db, ctx: Annotated[routing.TenantContext, Depends(require("po.create"))]) -> dict[str, int]:
    """The buyer's side-menu badges, from the same lists the tabs read: requests to source, quotations ready to award, orders with goods late."""
    from p2p.platform.boards import buying as buying_board  # noqa: PLC0415 - the board package imports this module's peers
    from p2p.platform.boards.common import Env  # noqa: PLC0415

    # the same approved lines the dashboard card and the "to buy" tab count
    env = Env(db, ctx, business_today(), reference.company_calendar(db))
    to_source = buying_board.lines_to_buy(env)
    orders = list_purchase_orders(db, ctx, tab="late")  # only the orders that can be late: no list of every order
    # the sent quotation requests with no award: the "Ready to award" tab, with no best quote worked out for each
    ready = [r for r in buying_board.open_rfqs(env) if buying_board.ready_to_award(env, r)]
    return {
        "ready_to_award": len(ready),
        "to_source": buying_board.request_count(to_source),
        "late": sum(  # the Overdue and Delayed delivery tabs together
            o["status"] in goods.RECEIVABLE
            and not o["held"]
            and bool(o["delivery"]["overdue"] or o["delivery"]["delayed"])
            for o in orders
        ),
    }


def _po_undo(
    db: Session, ctx: routing.TenantContext, head: dict[str, Any], now: datetime, stored: dict[str, Any] | None
) -> dict[str, Any] | None:
    if not stored:
        return None
    release = autopilot_release.present(db, stored, now)
    allowed = any(
        can(db, ctx.user_id, right, location=head["ship_to_location"]) for right in autopilot_release.UNDO_RIGHTS
    )
    return {
        "drafted_at": _iso(release.drafted_at),
        "until": _iso(release.available_at),
        "version": release.version,
        "state": release.state,
        "can_undo": release.can_undo and allowed,
    }


def _po_delivery(
    head: dict[str, Any], now: datetime, lines: list[dict[str, Any]], dispatched: bool, calendar: BusinessCalendar
) -> dict[str, Any]:
    """Where the goods stand: what is late (in working days of the place they go to), what is at risk, how much is in.
    The list and the order's own header both read their delivery status from this one reading of the lines."""
    active = [line for line in lines if line["status"] != "cancelled"]
    due = next_due(active)
    today = now.date()
    expected = bool(due and head["sent_at"] and head["status"] in goods.RECEIVABLE)
    past_due = expected and due is not None and due < today
    days_late = working_days_late(due, today, calendar) if expected else 0
    risk = []
    if head["status"] in board_rules.DELIVERY_ORDER_STATES:
        for line in lines:
            promised, needed = line["promised_date"], line["need_by"]
            expected = promised or needed
            if (
                line["status"] in board_rules.DELIVERY_LINE_STATES
                and line["received_qty"] < line["qty"]
                and board_rules.delivery_at_risk(expected, promised, needed, today)
            ):
                risk.append(
                    {
                        "line_no": line["line_no"],
                        "name": line["name"],
                        "due": _day_iso(expected),
                        "need_by": _day_iso(needed),
                        "reason": "Overdue" if expected and expected < today else "Delayed delivery",
                    }
                )
    # the dashboard's words: overdue is past its date; delayed is promised after the date it is needed, not yet past
    overdue = past_due or any(r["reason"] == "Overdue" for r in risk)
    return {
        "risk": risk,
        "overdue": overdue,
        "delayed": bool(risk) and not overdue,
        "due": _day_iso(due),
        "days_late": days_late,
        "dispatched": dispatched,
        "received_lines": sum(line["received_qty"] >= line["qty"] for line in active),
        "part_received": any(line["received_qty"] > 0 for line in active),
        "active_lines": len(active),
        "received": _qty(active[0]["received_qty"]) if len(active) == 1 else None,
        "ordered": _qty(active[0]["qty"]) if len(active) == 1 else None,
        "uom": active[0]["uom"] if len(active) == 1 else None,
        "short": _qty(max(active[0]["qty"] - active[0]["received_qty"], Decimal(0))) if len(active) == 1 else None,
        "short_lines": len(active) - sum(line["received_qty"] >= line["qty"] for line in active),
    }


def _po_register_facts(
    head: dict[str, Any],
    now: datetime,
    lines: list[dict[str, Any]],
    change: dict[str, Any] | None,
    dispatched: bool,
    calendar: BusinessCalendar,
) -> dict[str, Any]:
    today = now.date()
    return {
        "first_item": {
            "name": lines[0]["name"],
            "code": lines[0]["item_code"],
            "qty": _qty(lines[0]["qty"]),
            "uom": lines[0]["uom"],
        }
        if lines
        else None,
        "line_count": len(lines),
        "answer": {
            "sent": _iso(head["sent_at"]),
            "days_waiting": (
                max(0, (today - head["sent_at"].astimezone(now.tzinfo).date()).days)
                if dispatch.waiting_ack(head) and head["sent_at"]
                else None
            ),
            "accepted": head["acknowledged_version"] == head["version"],
            "change": change,
        },
        "delivery": _po_delivery(head, now, lines, dispatched, calendar),
    }


def _po_record_context(db: Session, po: dict[str, Any], people: People) -> dict[str, Any]:
    params = {"n": po["no"], "request": po["request_no"], "rfq": po["rfq_no"], "supplier": po["supplier_code"]}
    request = _rows(
        db,
        "select r.created_at as at, coalesce(o.name, u.name) as name, d.name as department "
        "from request r left join org_user o on o.code = r.owner_code "
        "left join org_user u on u.code = r.requester left join department d on d.code = r.department_code "
        "where r.no = :request",
        **params,
    )
    rfq = _rows(
        db, "select coalesce(sent_at, created_at) as at, confirmed_by, buyer from rfq where no = :rfq", **params
    )
    award = _rows(
        db,
        "select a.at, a.by_user from award a where a.rfq_no = :rfq and a.supplier_code = :supplier "
        "and exists (select 1 from po_line l where l.po_no = :n and l.source = 'award' and l.source_ref = a.quote_no) "
        "order by a.at desc limit 1",
        **params,
    )
    version = _rows(
        db,
        "select v.sent_at, v.made_by, a.approved_at from po p "
        "left join po_version v on v.po_no = p.no and v.version = p.version "
        "left join po_approved_version a on a.po_no = p.no and a.version = p.approved_version where p.no = :n",
        n=po["no"],
    )[0]
    sender = _rows(
        db,
        "select case when a.actor_type = 'user' then a.actor_id else a.actor_type || ':' || a.actor_id end as actor "
        "from audit_event a where a.entity = 'po' and a.entity_id = :n "
        "and a.action in ('po.send', 'po.supplier_answer_reopened') "
        "and (a.at = :sent_at or a.after->>'version' = :version) "
        "order by (a.after->>'version' = :version) desc nulls last, a.id desc limit 1",
        n=po["no"],
        sent_at=po["sent_at"],
        version=str(po["version"]),
    )
    approvers = str(po["approved_by"] or "").split(",")
    return {
        "request_approval": request_outcome.of_request(db, po["request_no"]),
        "request": request[0] if request else None,
        "rfq": {"at": rfq[0]["at"], "name": _po_person(people, rfq[0]["confirmed_by"] or rfq[0]["buyer"])}
        if rfq
        else None,
        "award": {"at": award[0]["at"], "name": _po_person(people, award[0]["by_user"])} if award else None,
        "approved": {
            "at": version["approved_at"] or po["approved_at"],
            "name": ", ".join(filter(None, (_po_person(people, code) for code in approvers))) or None,
        },
        "sent_at": version["sent_at"] or po["sent_at"],
        "sender": _po_person(people, sender[0]["actor"] if sender else version["made_by"])
        if sender or version["sent_at"]
        else None,
    }


def _po_person(people: People, actor: str | int | None) -> str | None:
    """A person's name; "Autopilot" only for what Autopilot or the touchless rule did; any other service reads "System"
    (the dispatch that sends an order a person approved is not Autopilot)."""
    kind, _, name = str(actor or "").partition(":")
    if (kind in {"service", "system"} and name.startswith("autopilot")) or (
        kind == "rule" and name.startswith(("autopilot", "touchless"))
    ):
        return "Autopilot"
    if kind == "buyer":  # the approval of a catalog order is the buyer's own issue (orders/workflow.py)
        return f"{people.display(people(name)) or name} (buyer's issue)"
    return people.display(people(actor)) or ("System" if kind in {"rule", "agent"} else None)


def _po_contact(db: Session, supplier: str, address: str | None) -> dict[str, Any] | None:
    rows = _rows(
        db,
        "select name, role as designation, email, phone from supplier_contact where supplier_code = :s "
        "and email is not null and (cast(:a as text) is null or lower(email) = lower(:a)) "
        "order by is_primary desc nulls last, id limit 1",
        s=supplier,
        a=address,
    )
    return rows[0] if rows else None


@router.get(
    "/purchase-orders/{no}",
    dependencies=[Depends(require_any(*ORDER_PAGE, what="see purchase orders"))],
)
def get_purchase_order(no: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    rows = _rows(db, _PO_SELECT + " where p.no = :n", n=no)
    if not rows:
        raise HTTPException(404, "Not found")
    r = rows[0]
    send_state = _po_send_state(db, r)
    ready = r["status"] == "approved" and not r["hold_reason"]
    # queued by the send retry, or waiting in the automatic send after approval
    sending = bool(send_state["send_queued"] and not send_state["send_error"]) or (
        ready and no in dispatch.pending_sends(ctx.slug, [(no, r["version"])])
    )
    if not can_anywhere(db, ctx.user_id, "price.view"):
        delivery = po_delivery.detail(db, r, ctx.user_id, _PO_STATUS.get(r["status"], r["status"]))
        delivery["sending"] = sending
        delivery["can_send"] = ready and not sending and can_anywhere(db, ctx.user_id, "po.send")
        if can_anywhere(db, ctx.user_id, "invoice.view"):
            delivery["invoice_progress"] = _po_invoice_status(db, no, track.Reader(db, ctx.user_id))
            delivery["confirmed_service"] = _po_confirmed_service(db, no)
        delivery["can_send"] = delivery["can_send"] and (
            send_state["send_retryable"] or not (send_state["send_queued"] or send_state["send_error"])
        )
        return {**delivery, **send_state}
    lines = _rows(
        db,
        "select l.*, pr.contract_code as price_contract, pr.version as price_version, pr.valid_from as price_from, "
        "pr.valid_to as price_to, pr.price as listed_price, i.hsn_sac, "
        "(coalesce(i.inspection_required, false) or coalesce(c.inspection_required, false)) as inspection_required, "
        "coalesce((select sum(gl.qty_received) from gr_line gl join goods_receipt g on g.no = gl.gr_no "
        "where gl.po_no = l.po_no and gl.po_line_no = l.line_no and g.status = 'posted' "
        "and g.inspection_status = 'pending' and gl.qty_accepted is null), 0) as pending_qty "
        "from po_line l left join price_record pr on pr.id = l.price_record_id "
        "left join item i on i.code = l.item_code "
        "left join item_category c on c.code = i.category_code "
        "where l.po_no = :n order by l.line_no",
        n=no,
    )
    charges = _rows(db, "select * from po_charge where po_no = :n order by id", n=no)
    promised = [line["promised_date"] for line in lines if line["promised_date"] and line["status"] != "cancelled"]
    can_dispatch = can_anywhere(db, ctx.user_id, "po.send")
    can_act = po_workflow.can_act(db, no, ctx.user_id)
    from p2p.orders import closure as order_closure  # noqa: PLC0415 - the closure check is block 13's

    closure = order_closure.state(db, no)
    person = approvals.org_code_of(db, ctx.user_id) if closure["short_closes"] else None
    for row in closure["short_closes"]:
        row["can_withdraw"] = bool(person and person == row["asked_by"] and row["status"] == "waiting")

    step_version = db.execute(
        text("select max(version) from po_approval_step where po_no = :n and round = :r"),
        {"n": no, "r": r["approval_round"]},
    ).scalar()
    can_read_award = any(
        ai_feed.can_act_on(db, ctx.user_id, {"type": "po", "ref": no}, action) for action in ("po.approve", "po.create")
    )
    awards = quotes.award_explanations(db, no) if can_read_award else []
    today = business_today()
    calendar = reference.calendar_for_location(db, r["ship_to_location"])  # lateness in its working days
    people = People(db)
    ack = _ack_of(db, no, r["acknowledged_version"], people)
    accepted_contact = (
        _po_contact(db, r["supplier_code"], ack["address"])
        if ack and ack["via"] in ("email", "link") and ack["address"]
        else None
    )
    contact = (
        _po_contact(db, r["supplier_code"], None)
        if can_dispatch or can_any(db, ctx.user_id, *SCREENS["suppliers"])
        else None
    )
    services = service_lines(db, no)
    delivery_lines = [
        {**line, "received_qty": line["received_qty"] + line["pending_qty"]}
        for line in lines
        if line["status"] != "cancelled" and line["line_no"] not in services
    ]
    overdue_on = (
        next_due(delivery_lines) if r["status"] in ("sent", "acknowledged", "part_received", "received") else None
    )
    reminder = db.execute(
        text(
            "select max(r.sent_at) from delivery_reminder r left join email_message e on e.message_id = r.message_id "
            "where r.po_no = :n and r.po_version = :v "
            "and (r.message_id is null or e.status = 'sent')"
        ),
        {"n": no, "v": r["version"]},
    ).scalar()
    service_confirmation = (
        _rows(
            db,
            "select accepted_on as at, accepted_by from service_entry where po_no = :n and status = 'confirmed' "
            "order by accepted_on desc, created_at desc limit 1",
            n=no,
        )
        if services
        else []
    )
    ack_due = dispatch.ack_due_on(db, r) if dispatch.waiting_ack(r) else None
    offer = order_document.payment_offer(db, no, r["version"])
    steps = po_workflow.steps_of(db, no)
    can_read_budget = can_act or can(db, ctx.user_id, "budget.view", location=r["ship_to_location"])
    if not can_read_budget and can_anywhere(db, ctx.user_id, "po.approve"):
        approver = approvals.org_code_of(db, ctx.user_id)
        can_read_budget = bool(
            approver and any(approver in (step["approver"], step["delegate"], step["acted_by"]) for step in steps)
        )
    commitment = (
        db.execute(
            text("select sum(amount) from budget_use where po_no = :n and part = 'order'"), {"n": no}
        ).scalar_one()
        if can_read_budget
        else None
    )
    last_prices = {
        (item, uom): price_history.last_paid_at(db, item, r["ship_to_location"], uom, today, excluding=no)
        for item, uom in {(line["item_code"], line["uom"]) for line in lines if line["item_code"]}
    }
    view = line_view.details(db, r, lines, today)
    requests = [
        str(n)
        for n in db.execute(
            text(
                "select request_no from po_line_source where po_no = :n union select request_no from po_line "
                "where po_no = :n and request_no is not null order by 1"
            ),
            {"n": no},
        ).scalars()
    ]
    reader = track.Reader(db, ctx.user_id)
    can_read_evidence = reader.can_read("po", no)
    own_invoices = _rows(
        db,
        "select i.no as id, i.status, i.total, i.created_at, i.entered_by "
        "from invoice i where i.type = 'invoice' and i.status <> 'cancelled' "
        "and exists (select 1 from invoice_line l where l.invoice_no = i.no and l.po_no = :n) "
        "order by i.invoice_date, i.no",
        n=no,
    )
    visible_invoices = [
        {
            "id": row["id"],
            "status": row["status"],
            "href": reader.link("invoice", row["id"]),
            "total": _money(row["total"]) if reader.can_read_amount("invoice", row["id"]) else None,
            "at": _iso(row["created_at"]),
            "name": _po_person(people, row["entered_by"]),
        }
        for row in own_invoices
        if reader.can_read("invoice", row["id"])
    ]
    paid = bool(own_invoices) and all(row["status"] == "paid" for row in own_invoices)
    settlement = (
        _rows(
            db,
            "select coalesce(p.settled_at, p.recorded_at) as at, p.paid_on, p.recorded_by, p.run_no, "
            "(select case when a.actor_type = 'user' then a.actor_id else a.actor_type end from audit_event a "
            "where a.entity = 'payment' and a.entity_id = p.no and a.action = 'payment.settle' "
            "order by a.id desc limit 1) as settled_by "
            "from payment p where p.status = 'settled' and exists (select 1 from payment_allocation pa "
            "where pa.payment_no = p.no and pa.invoice_no = any(:invoices)) "
            "order by coalesce(p.settled_at, p.recorded_at) desc nulls last, p.no desc limit 1",
            invoices=[row["id"] for row in own_invoices],
        )
        if paid and len(own_invoices) == len(visible_invoices)
        else []
    )
    return {
        **_po(r),
        "record": _po_record_context(db, r, people),
        "supplier_contact": contact,
        "accepted_contact": (
            {"name": accepted_contact["name"], "designation": accepted_contact["designation"]}
            if accepted_contact
            else None
        ),
        "delivery_due": _day_iso(overdue_on),
        "delivery": _po_delivery(
            r,
            business_now(),
            [{**line, "name": line["description"]} for line in lines],
            bool(
                db.execute(
                    text("select 1 from dispatch_note where po_no = :n and po_version = :v limit 1"),
                    {"n": no, "v": r["version"]},
                ).first()
            ),
            calendar,
        ),
        "delivery_progress": {
            "lines": len(delivery_lines),
            "covered": sum(line["received_qty"] + line["short_closed_qty"] >= line["qty"] for line in delivery_lines),
            "inspection_required": any(line["inspection_required"] for line in delivery_lines),
        },
        "delivery_days_late": working_days_late(overdue_on, today, calendar),
        "delivery_reminded_at": _iso(reminder),
        "reminders": [
            {
                "at": _iso(row["at"]),
                "by": _po_person(people, row["actor_id"]),
                "to": row["sent_to"],
                "kind": row["kind"],
            }
            for row in manual_reminders.history(db, no)
        ],
        "can_remind_delivery": bool(
            contact
            and overdue_on
            and overdue_on < today
            and r["sent_at"]
            and can(db, ctx.user_id, "po.send", location=r["ship_to_location"])
        ),
        "title": presentation.line_titles(db, [no]).get(no),
        "autopilot_release": _po_undo(db, ctx, r, business_now(), autopilot_release.find(db, no, r["version"])),
        "can_track": can_read_evidence and can_any(db, ctx.user_id, "track.view"),
        "can_read_evidence": can_read_evidence,
        "confirmed_service": bool(service_confirmation),
        "service_confirmation": {
            "at": service_confirmation[0]["at"],
            "name": _po_person(people, service_confirmation[0]["accepted_by"]),
        }
        if service_confirmation
        else None,
        "invoice_progress": {
            "entered": bool(own_invoices),
            "paid": paid,
            "settlement": {
                "at": settlement[0]["at"] or settlement[0]["paid_on"],
                "name": _po_person(people, settlement[0]["settled_by"] or settlement[0]["recorded_by"]),
                "href": reader.link("payment_run", settlement[0]["run_no"])
                if reader.can_read("payment_run", settlement[0]["run_no"])
                else None,
            }
            if settlement
            else None,
            "records": visible_invoices,
            "restricted": len(visible_invoices) != len(own_invoices),
        },
        "version": r["version"],
        "approved_version": r["approved_version"],
        "sent_at": _iso(r["sent_at"]),
        "sent_to": r["sent_to"],
        "acknowledged_at": _iso(r["acknowledged_at"]),
        "acknowledged_version": r["acknowledged_version"],
        "ack_note": r["ack_note"],
        "promised_date": max(promised).isoformat() if promised else None,
        "ack_overdue": dispatch.ack_overdue(db, r, business_today()),
        "ack_due_on": _day_iso(ack_due),
        "ack_days_late": max(0, (today - ack_due).days) if ack_due else 0,
        "chasers": [
            {"version": c["po_version"], "number": n, "at": _iso(c["sent_at"]), "how": c["how"]}
            for n, c in _numbered(
                _rows(
                    db,
                    "select po_version, sent_at, how from supplier_chase where po_no = :n and kind = 'ack' "
                    "order by po_version, sent_at",
                    n=no,
                )
            )
        ],  # fmt: skip
        "ack": ack,
        **send_state,
        "can_send": (
            can_dispatch
            and r["status"] == "approved"
            and not r["hold_reason"]
            and not sending
            and (send_state["send_retryable"] or not send_state["send_error"])
        ),
        "sending": sending,
        "can_acknowledge": can_dispatch and dispatch.waiting_ack(r),
        "can_resend_link": can_dispatch and r["status"] == "sent",
        "can_receive": r["status"] in goods.RECEIVABLE and can_anywhere(db, ctx.user_id, "grn.create"),
        "receipts": [
            {
                "id": g["no"],
                "inspection": g["inspection_status"],
                "at": _iso(g["created_at"]),
                "name": _po_person(people, g["received_by"]),
                "inspected_at": _iso(g["inspected_at"]),
                "inspector": _po_person(people, g["inspected_by"]),
                "status": g["status"],
                "source": g["source"],
                "stock_recorded": g["stock_recorded"],
            }
            for g in _rows(
                db,
                "select g.no, g.inspection_status, g.created_at, g.status, g.source, "
                "g.received_by, g.inspected_at, g.inspected_by, "
                "exists (select 1 from stock_movement m where m.ref_doc = g.no and m.qty > 0 "
                "and m.type in ('receipt', 'requalify') and m.quality = 'usable') as stock_recorded "
                "from goods_receipt g where g.po_no = :n order by g.no",
                n=no,
            )
        ],
        "excess": [
            {
                "id": e["id"],
                "gr_no": e["gr_no"],
                "line": e["po_line_no"],
                "qty": _qty(e["qty"]),
                "uom": e["uom"],
                "status": e["status"],
            }
            for e in _rows(db, "select * from receipt_excess where po_no = :n order by id", n=no)
        ],
        "returns": [
            {
                "no": r["no"],
                "status": r["status"],
                "source": r["source"],
                "on": r["dispatched_on"].isoformat() if r["dispatched_on"] else None,
            }
            for r in _rows(
                db,
                "select distinct r.no, r.status, r.source, r.dispatched_on from supplier_return r "
                "join supplier_return_line l on l.return_no = r.no where l.po_no = :n order by r.no",
                n=no,
            )
        ],
        "claims": [
            {"no": c["no"], "qty": _qty(c["qty"]), "total": str(c["total"]), "status": c["status"]}
            for c in _rows(db, "select * from recovery_claim where po_no = :n order by no", n=no)
        ],
        "waiting_for": r["waiting_for"],
        "request_nos": requests,
        "variance_total": view["total"],
        "delivery_glance": view["glance"],
        "closure": closure,
        "buyer_gstin": r["buyer_gstin"],
        "supplier_gstin": r["supplier_gstin"],
        "touchless_checks": r["touchless_checks"] or [],
        "touchless_rule": r["touchless_rule"],
        "contract_code": r["contract_code"],
        "rfq_no": r["rfq_no"],
        "buyer_name": r["buyer_name"],
        "supplier_recommendations": order_evidence.award_risks(db, awards, r),
        "payment_terms": r["payment_terms_code"],
        "delivery_terms": r["delivery_terms"],
        "terms": {
            "payment": offer["payment_terms"],
            "msme_agreement": offer["msme_agreement"],
            "delivery_address": order_document.delivery_place(db, r["ship_to_location"])[1],
            "standard": order_document.terms_text(db, r, payment=offer["payment_terms"]),
        },
        "hold_reason": r["hold_reason"],
        "cancel_reason": r["cancel_reason"],
        "taxable": _money(r["taxable"]),
        "cgst": _money(r["cgst"]),
        "sgst": _money(r["sgst"]),
        "igst": _money(r["igst"]),
        "total": _money(r["total"]),
        "lines": [
            {
                "line_no": line["line_no"],
                "item_code": line["item_code"],
                "hsn_sac": line["hsn_sac"],
                "name": line["description"],
                "qty": _qty(line["qty"]),
                "uom": line["uom"],
                "unit_price": _money(line["unit_price"]),
                "est_price": _money(line["est_price"]),
                "listed_price": _money(line["listed_price"]),
                **view["lines"].get(line["line_no"], {}),
                "last_price": {"amount": _money(price.price), "order": price.po_no, "date": price.on.isoformat()}
                if (price := last_prices.get((line["item_code"], line["uom"]))) is not None
                else None,
                "gst_rate": _qty(line["gst_rate"]),
                "taxable": _money(line["taxable"]),
                "cgst": _money(line["cgst"]),
                "sgst": _money(line["sgst"]),
                "igst": _money(line["igst"]),
                "need_by": line["need_by"].isoformat() if line["need_by"] else None,
                "promised_date": line["promised_date"].isoformat() if line["promised_date"] else None,
                **_due(line),
                "received_qty": _qty(line["received_qty"]),
                "short_closed_qty": _qty(line["short_closed_qty"]),
                "source": line["source"],
                "source_ref": line["source_ref"],
                "status": line["status"],
                # the contract price version the line was bought at (D48); none once the price is no longer the contract's
                "contract": {
                    "code": line["price_contract"],
                    "version": line["price_version"],
                    "price_record_id": line["price_record_id"],
                    "valid_from": line["price_from"].isoformat() if line["price_from"] else None,
                    "valid_to": line["price_to"].isoformat() if line["price_to"] else None,
                }
                if line["price_record_id"]
                else None,
            }
            for line in lines
        ],
        "charges": [
            {
                "type": c["type"],
                "amount": _money(c["amount"]),
                "gst_rate": _qty(c["gst_rate"]),
                "cgst": _money(c["cgst"]),
                "sgst": _money(c["sgst"]),
                "igst": _money(c["igst"]),
            }
            for c in charges
        ],
        "approval": {
            "rule_code": r["rule_code"],
            "rule_version": r["rule_version"],
            "band": approval_rules.band_label(db, "po", r["rule_code"], r["rule_version"]),
            **approval_rules.rule_words(db, "po", r["rule_code"], r["rule_version"]),
            "decision": r["decision_reason"],
            "steps": [
                {
                    "step": s["step"],
                    "role": s["role"],
                    "name": s["approver_name"],
                    "designation": s["designation"],
                    "stand_in": s["delegate_name"],
                    "status": s["status"],
                    "acted_at": _iso(s["acted_at"]),
                    "comment": s["comment"],
                }
                for s in steps
            ],
            "can_act": can_act,
            "version": step_version,  # the version the open round approves
            "needs_code": can_act and po_workflow.needs_code(db, r),
            "code_above": str(po_workflow.code_limit(db)),
            "delivery_risks": order_evidence.delivery_risks(lines) if can_read_award else [],
            "budget": [check.as_json() for check in budget.check_order(db, no, today)] if can_read_budget else None,
            "order_commitment": _money(commitment),
        },
    }


def _po_confirmed_service(db: Session, no: str) -> bool:
    return bool(
        db.scalar(
            text("select exists (select 1 from service_entry where po_no = :n and status = 'confirmed')"), {"n": no}
        )
    )


def _po_invoice_status(db: Session, no: str, reader: track.Reader) -> dict[str, Any]:
    own_invoices = _rows(
        db,
        "select i.no as id, i.status from invoice i where i.type = 'invoice' and i.status <> 'cancelled' "
        "and exists (select 1 from invoice_line l where l.invoice_no = i.no and l.po_no = :n) "
        "order by i.invoice_date, i.no",
        n=no,
    )
    records = [
        {
            "id": row["id"],
            "status": row["status"],
            "href": reader.link("invoice", row["id"]),
        }
        for row in own_invoices
        if reader.can_read("invoice", row["id"])
    ]
    return {
        "entered": bool(own_invoices),
        "paid": bool(own_invoices) and all(row["status"] == "paid" for row in own_invoices),
        "records": records,
        "restricted": len(records) != len(own_invoices),
    }


def _ack_of(db: Session, po_no: str, version: int | None, people: People) -> dict[str, Any] | None:
    """How the acknowledged version was acknowledged: by whom, how, with a code or not."""
    if version is None:
        return None
    row = db.execute(
        text(
            "select ack_via, ack_address, ack_code_id is not null, acknowledged_by from po_version "
            "where po_no = :p and version = :v"
        ),
        {"p": po_no, "v": version},
    ).first()
    if row is None or row[0] is None:
        return None
    return {
        "via": row[0],
        "address": row[1],
        "with_code": bool(row[2]),
        "by": versions.maker_name(db, str(row[3] or "")),
        "by_name": _po_person(people, row[3]) if row[0] == "app" else None,
    }


def _day_iso(day: date | None) -> str | None:
    return day.isoformat() if day else None


def _numbered(rows: list[dict[str, Any]]) -> list[tuple[int, dict[str, Any]]]:
    """Chasers numbered from 1 within each version."""
    out: list[tuple[int, dict[str, Any]]] = []
    seen: dict[Any, int] = {}
    for r in rows:
        seen[r["po_version"]] = seen.get(r["po_version"], 0) + 1
        out.append((seen[r["po_version"]], r))
    return out


def _due(line: dict[str, Any]) -> dict[str, Any]:
    """A line's due date (promised, else needed) and where it comes from (formulas/deliveries.line_due)."""
    due, source = line_due(line["promised_date"], line["need_by"])
    return {"due": due.isoformat() if due else None, "due_source": source}


def _po_action(call: Any) -> dict[str, str]:
    try:
        return {"status": call()}
    except approvals.ApprovalError as exc:
        raise HTTPException(409, str(exc)) from None
    except approval_rules.ApprovalRuleError as exc:
        raise HTTPException(422, str(exc)) from None
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from None


def _receipt_error(call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return call()
    except goods.ReceiptError as exc:
        message = str(exc)
        if "does not exist" in message:
            raise HTTPException(404, message) from None
        raise HTTPException(exc.status, message) from None


def _late(line: dict[str, Any], today: date) -> bool:
    """Still to receive and its due date has passed."""
    due, _ = line_due(line["promised_date"], line["need_by"])
    return due is not None and due < today and Decimal(line["received_qty"]) < Decimal(line["qty"])


def _days_late(line: dict[str, Any], today: date, calendar: BusinessCalendar) -> int:
    """How late a line is in working days of the place the goods go to (its holidays and working week); 0 when it is
    not late, also when it is past its date but no working day has passed since (a Friday date seen on Saturday)."""
    if not _late(line, today):
        return 0
    return working_days_late(line_due(line["promised_date"], line["need_by"])[0], today, calendar)


@router.get("/receiving/waiting", dependencies=[reads("receiving")])
def goods_waiting(db: Db, ctx: Ctx) -> list[dict[str, Any]]:
    """Orders sent to suppliers that still have goods to come."""
    orders_ = _rows(
        db,
        "select p.no, p.status, p.version, p.request_no, coalesce(s.trade_name, s.legal_name) as supplier, "
        "p.ship_to_location, p.acknowledged_at, "
        "(select max(promised_date) from po_line l where l.po_no = p.no) as promised, b.name as buyer "
        "from po p join supplier s on s.code = p.supplier_code left join org_user b on b.code = p.buyer "
        "where p.status = any(:st) "
        "order by p.sent_at nulls last, p.no",
        st=list(goods.RECEIVABLE),
    )
    out: list[dict[str, Any]] = []
    today = business_today()
    policy = input_policy.load(db)
    # the person who asked for the goods may receive them only with a reason, where the company allows it at all
    allowed = sod_rules.mode_of(db, "requester", "receiver", today).mode == sod_rules.ALLOWED_LOGGED
    me = approvals.org_code_of(db, ctx.user_id) if allowed else None
    calendars: dict[str | None, BusinessCalendar] = {}
    for o in orders_:
        place = o["ship_to_location"]
        if place not in calendars:
            calendars[place] = reference.calendar_for_location(db, place)
        lines = _rows(
            db,
            "select l.line_no, l.description, l.item_code, l.qty, l.uom, l.received_qty, l.promised_date, l.need_by, "
            "coalesce(i.serialised, false) as serialised, coalesce(i.batch_controlled, false) as batch_controlled, "
            "coalesce(c.certificate_required, false) as certificate_required, i.shelf_life_days, i.category_code, i.base_uom, i.attributes "
            "from po_line l left join item i on i.code = l.item_code "
            "left join item_category c on c.code = i.category_code "
            "where l.po_no = :n and l.status in ('open', 'part_received') order by l.line_no",
            n=o["no"],
        )
        services = service_lines(db, o["no"])  # the requester confirms these, the store does not receive them
        receivable = [
            (ln, goods.receipt_limit(db, o["no"], ln, ln, today, policy))
            for ln in lines
            if ln["line_no"] not in services
        ]
        if not receivable:
            continue
        out.append(
            {
                "id": o["no"],
                "version": o["version"],
                "status": o["status"],
                "supplier": o["supplier"],
                "buyer": o["buyer"],
                "ship_to": o["ship_to_location"],
                "next_step": handoff.RECEIVE_GOODS,
                "receive_needs_reason": bool(me) and me == goods.requester_of(db, o),
                "receive_asked_by_me": bool(me) and me == goods.requester_of(db, o, person_only=True),
                "acknowledged_at": _iso(o["acknowledged_at"]),
                "promised_date": o["promised"].isoformat() if o["promised"] else None,
                "dispatches": dispatch_notes.notes(db, o["no"], version=o["version"]),
                "lines": [
                    {
                        "line_no": ln["line_no"],
                        "name": ln["description"],
                        "item_code": ln["item_code"],
                        "ordered": _qty(ln["qty"]),
                        "received": _qty(limit.received),
                        "tolerance_pct": _qty(limit.tolerance),
                        "still_due": _qty(limit.due),
                        "max_receivable": _qty(limit.maximum),
                        "max_quantity": _qty(policy.max_qty),
                        "receipt_limit_message": limit.words,
                        "whole_quantity": limit.whole,
                        "uom": ln["uom"],
                        "serialised": bool(ln["serialised"]),
                        # a certificate belongs to a batch, so a non-batch line never asks for one
                        "batch_controlled": bool(ln["batch_controlled"]),
                        "certificate_required": bool(ln["batch_controlled"]) and bool(ln["certificate_required"]),
                        "shelf_life_days": None if ln["shelf_life_days"] is None else int(ln["shelf_life_days"]),
                        **_due(ln),
                        "late": _late(ln, today),
                        "days_late": _days_late(ln, today, calendars[place]),
                    }
                    for ln, limit in receivable
                ],
            }
        )
    # the order whose earliest open line is due first comes first; an order with no date at all last
    return sorted(out, key=lambda o: min((ln["due"] for ln in o["lines"] if ln["due"]), default="9999-12-31"))


@router.get("/receipts", dependencies=[reads("receiving")])
def list_receipts(db: Db, ctx: Ctx) -> list[dict[str, Any]]:
    rows = _rows(
        db,
        "select g.no, g.po_no, g.location_code, g.gate_entry_at, g.created_at, g.inspection_status, g.received_by, g.status, g.source, "
        "coalesce(s.trade_name, s.legal_name) as supplier, "
        "g.inspected_by, g.inspected_at, items.lines, items.received_items, items.pending_items, items.rejections, items.needed_by, "
        "array(select distinct rl.return_no from supplier_return_line rl where rl.gr_no = g.no order by rl.return_no) as returns "
        "from goods_receipt g join po on po.no = g.po_no join supplier s on s.code = po.supplier_code "
        "left join lateral (select count(*) as lines, "
        "jsonb_agg(jsonb_build_object('name', d.description, 'code', d.item_code, "
        "'qty', cast(l.qty_received as text), 'uom', d.uom) order by l.po_line_no) as received_items, "
        "jsonb_agg(jsonb_build_object('name', d.description, 'code', d.item_code, "
        "'qty', cast(l.qty_received as text), 'uom', d.uom) order by l.po_line_no) "
        "filter (where l.qty_accepted is null) as pending_items, "
        "jsonb_agg(jsonb_build_object('qty', cast(l.qty_rejected as text), 'uom', d.uom, 'reason', l.reject_reason) "
        "order by l.po_line_no) filter (where l.qty_rejected > 0) as rejections, "
        "min(coalesce((select min(src.need_by) from po_line_source src "
        "where src.po_no = l.po_no and src.po_line_no = l.po_line_no), d.need_by)) "
        "filter (where l.qty_accepted is null) as needed_by "
        "from gr_line l join po_line d on d.po_no = l.po_no and d.line_no = l.po_line_no "
        "where l.gr_no = g.no) items on true "
        "order by g.created_at desc, g.no desc limit 500",
    )
    person = People(db)
    today = business_today()
    return [
        {
            "id": r["no"],
            "po_no": r["po_no"],
            "supplier": r["supplier"],
            "location": r["location_code"],
            "received_at": _iso(r["created_at"]),
            "inspection": r["inspection_status"],
            "received_by": r["received_by"],
            "received_by_name": person(r["received_by"]),
            "inspected_by_name": person.display(person(r["inspected_by"])),
            "inspected_at": _iso(r["inspected_at"]),
            "return_nos": r["returns"],
            "rejections": r["rejections"] or [],
            "status": r["status"],
            "source": r["source"],
            "lines": r["lines"],
            "items": (r["pending_items"] if r["inspection_status"] == "pending" else r["received_items"]) or [],
            "received_items": r["received_items"] or [],
            "needed_by": _day_iso(r["needed_by"]),
            "waiting_days": max(0, (today - r["gate_entry_at"].astimezone(IST).date()).days)
            if r["gate_entry_at"] and r["inspection_status"] == "pending"
            else None,
        }
        for r in rows
    ]


def _inspect_blocked(db: Session, ctx: routing.TenantContext, g: dict[str, Any]) -> str | None:
    """Why this person may not inspect a receipt that waits for inspection, in words (segregation of duties, as
    `goods.inspect` decides it); "" when there is nothing for them to inspect; None when they may inspect it."""
    if g["inspection_status"] != "pending" or g["status"] != "posted":
        return ""
    if not can_anywhere(db, ctx.user_id, "grn.inspect"):
        return ""
    me = approvals.org_code_of(db, ctx.user_id)
    receiver = me == g["received_by"] or str(ctx.user_id) == str(g["posted_by"])
    if receiver and settings.value(db, "receiver_may_inspect", "false").strip().lower() != "true":
        return "You received these goods, so someone else must inspect them."
    po = db.execute(text("select * from po where no = :n"), {"n": g["po_no"]}).mappings().one()
    conflict = goods.conflict_of(db, dict(po), ctx.user_id, inspecting=True)
    if conflict:
        reason = conflict.replace("receive the goods", "inspect the goods").replace("receive them", "inspect them")
        return f"{reason[0].upper()}{reason[1:]}, so someone else must inspect them."
    return None


@router.get("/receipts/{no}", dependencies=[reads("receiving")])
def get_receipt(no: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    rows = _rows(db, "select * from goods_receipt where no = :n", n=no)
    if not rows:
        raise HTTPException(404, "Not found")
    g = rows[0]
    policy = input_policy.load(db)
    lines = _rows(
        db,
        "select l.*, d.description, d.uom, d.item_code, i.base_uom, i.attributes, i.serialised from gr_line l "
        "join po_line d on d.po_no = l.po_no and d.line_no = l.po_line_no "
        "left join item i on i.code = d.item_code where l.gr_no = :n order by l.po_line_no",
        n=no,
    )
    excess = {
        int(r["po_line_no"]): r for r in _rows(db, "select * from receipt_excess where gr_no = :n order by id", n=no)
    }
    returns = _rows(
        db,
        "select distinct r.no, r.status, r.dispatched_on from supplier_return r "
        "join supplier_return_line l on l.return_no = r.no where l.gr_no = :n order by r.no",
        n=no,
    )
    po = _rows(db, "select * from po where no = :n", n=g["po_no"])[0]
    supplier = db.execute(
        text("select coalesce(trade_name, legal_name) from supplier where code = :c"), {"c": po["supplier_code"]}
    ).scalar()
    from p2p.receiving import reversal  # noqa: PLC0415 - the window is read for this receipt only

    posted = reversal._posted_on(g)  # noqa: SLF001 - the same day the reversal service counts from
    last = reversal.window_end(db, posted, g["location_code"])
    conflict = goods.conflict_of(db, dict(po), ctx.user_id, receiving=True)
    can_reverse = (
        g["status"] == "posted"
        and g["source"] == "platform"
        and po["status"] not in ("closed", "cancelled")
        and conflict is None
        and can_anywhere(db, ctx.user_id, "grn.create")
    )
    people = People(db)
    team, next_step, owner = handoff.for_receipt(db, no, g["status"], g["inspection_status"])
    blocked = _inspect_blocked(db, ctx, g)
    # LR is a posting reference recorded with the receipt's original audit event.
    lr_no = db.scalar(
        text(
            "select after ->> 'lr_no' from audit_event where entity = 'goods_receipt' and entity_id = :n "
            "and action = 'grn.post' order by id limit 1"
        ),
        {"n": no},
    )
    return {
        "id": g["no"],
        "po_no": g["po_no"],
        "supplier": supplier,
        "location": g["location_code"],
        "received_at": _iso(g["created_at"]),
        "received_by": g["received_by"],
        "received_by_name": people(g["received_by"] or g["posted_by"]),
        "next_owner": people.display(people(owner)) or team,
        "next_step": next_step,
        "challan": g["delivery_challan_no"],
        "invoice_ref": g["supplier_invoice_ref"],
        "eway_bill": g["eway_bill_no"],
        "vehicle": g["vehicle_no"],
        "lr_no": lr_no,
        "inspection": g["inspection_status"],
        "accepted_on": g["accepted_on"].isoformat() if g["accepted_on"] else None,
        "remarks": g["remarks"],
        "status": g["status"],
        "source": g["source"],
        "external_ref": g["external_ref"],
        "inspected_by": g["inspected_by"],
        "inspected_by_name": people.display(people(g["inspected_by"])),
        "inspected_at": _iso(g["inspected_at"]),
        "reversed_on": g["reversed_on"].isoformat() if g["reversed_on"] else None,
        "reversal_reason": g["reversal_reason"],
        "window_end": last.isoformat(),
        "can_inspect": blocked is None,
        "inspect_blocked": blocked or "",
        "photos": _rows(
            db,
            "select id, filename from document where linked_type = 'goods_receipt' and linked_id = :n "
            "and doc_type = 'inspection_photo' order by id",
            n=no,
        ),
        "can_reverse": can_reverse,
        "reverse_by": "proposal" if business_today() > last else "store",
        "lines": [
            {
                "line_no": ln["po_line_no"],
                "name": ln["description"],
                "item_code": ln["item_code"],
                "uom": ln["uom"],
                "received": _qty(ln["qty_received"]),
                "accepted": _qty(ln["qty_accepted"] - (ln["qty_excess"] or 0))
                if ln["qty_accepted"] is not None
                else None,
                "rejected": _qty(ln["qty_rejected"]),
                "refused": _qty(ln["qty_refused"]) if ln["qty_refused"] else None,
                "refused_reason": ln["refused_reason"],
                "excess": _qty(ln["qty_excess"]),
                "excess_status": excess.get(int(ln["po_line_no"]), {}).get("status"),
                # a line kept by batch shows which one, with its dates and what the lot is doing
                **(
                    {
                        "batch_no": ln["batch_no"],
                        "mfg_date": _day_iso(ln["mfg_date"]),
                        "expiry_date": _day_iso(ln["expiry_date"]),
                        "lot_id": ln["lot_id"],
                    }
                    if ln["batch_no"]
                    else {}
                ),
                "reason": ln["reject_reason"],
                **(
                    {
                        "whole_quantity": Decimal(ln["qty_received"]) % 1 == 0
                        and (
                            bool(ln["serialised"])
                            or policy.whole(ln["uom"], ln["attributes"] if ln["uom"] == ln["base_uom"] else None)
                        )
                    }
                    if ln["qty_accepted"] is None
                    else {}
                ),
                "serials": [
                    {"serial": s["serial"], "status": s["status"]}
                    for s in _rows(
                        db,
                        "select serial, status from serial_number where gr_no = :g and po_line_no = :l order by serial",
                        g=no,
                        l=int(ln["po_line_no"]),
                    )
                ],
            }
            for ln in lines
        ],
        "returns": [
            {
                "no": r["no"],
                "status": r["status"],
                "dispatched_on": r["dispatched_on"].isoformat() if r["dispatched_on"] else None,
            }
            for r in returns
        ],
    }


@router.post("/purchase-orders/{no}/receive")
def receive_goods(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("grn.create"))]
) -> dict[str, Any]:
    raw_lines = payload.get("lines")
    if not isinstance(raw_lines, list) or not raw_lines:
        raise HTTPException(422, "lines must be a list with at least one line")
    try:
        lines = [
            goods.LineIn(
                int(raw["line_no"]),
                _decimal(raw.get("qty_received"), "qty_received"),
                _decimal(raw["qty_rejected"], "qty_rejected") if raw.get("qty_rejected") not in (None, "") else None,
                raw.get("reject_reason"),
                [str(s) for s in raw.get("serials") or []] or None,
                [str(s) for s in raw.get("rejected_serials") or []] or None,
                str(raw["batch_no"]) if raw.get("batch_no") else None,
                date.fromisoformat(str(raw["mfg_date"])) if raw.get("mfg_date") else None,
                date.fromisoformat(str(raw["expiry_date"])) if raw.get("expiry_date") else None,
                _decimal(raw["qty_refused"], "qty_refused") if raw.get("qty_refused") not in (None, "") else None,
                str(raw["refused_reason"]).strip()[:300] if raw.get("refused_reason") else None,
            )
            for raw in raw_lines
        ]
    except (KeyError, TypeError, ValueError):
        raise HTTPException(422, "each line needs a line_no and a qty_received") from None
    header = goods.Header(
        payload.get("challan"),
        payload.get("invoice_ref"),
        payload.get("eway_bill"),
        payload.get("vehicle"),
        payload.get("remarks"),
        str(payload["lr_no"]).strip()[:60] if payload.get("lr_no") else None,
        str(payload["sod_reason"]).strip()[:500] if payload.get("sod_reason") else None,
    )

    def post() -> dict[str, Any]:
        done = goods.post_receipt(db, no, lines, header, ctx.user_id, as_of=business_today(), tenant=ctx.slug)
        goods.tell_requesters(db, ctx.slug, done.no)
        goods.tell_refused(db, ctx.slug, done.no)
        goods.reserve_arrived(db, ctx.slug, done.no)
        return {
            "receipt": done.no,
            "refused": {k: str(v) for k, v in done.refused.items()},
            "po_status": done.po_status,
            "pending_inspection": done.pending_inspection,
            "accepted": {k: str(v) for k, v in done.accepted.items()},
            "excess": {k: str(v) for k, v in done.excess.items()},
            "return_no": done.return_no,
            "rematched": done.rematched,
        }

    return _receipt_error(post)


@router.post("/receipts/{no}/inspect")
def inspect_goods(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("grn.inspect"))]
) -> dict[str, Any]:
    raw_lines = payload.get("lines")
    if not isinstance(raw_lines, list) or not raw_lines:
        raise HTTPException(422, "lines must be a list")
    try:
        decisions = [
            goods.Decision(
                int(raw["line_no"]),
                _decimal(raw.get("qty_accepted"), "qty_accepted"),
                _decimal(raw.get("qty_rejected", 0), "qty_rejected"),
                raw.get("reason"),
                [str(s) for s in raw.get("rejected_serials") or []] or None,
            )
            for raw in raw_lines
        ]
    except (KeyError, TypeError, ValueError):
        raise HTTPException(422, "each line needs a line_no, qty_accepted and qty_rejected") from None

    def decide() -> dict[str, Any]:
        done = goods.inspect(db, no, decisions, ctx.user_id, as_of=business_today(), tenant=ctx.slug)
        goods.tell_requesters(db, ctx.slug, done.no, inspected=True)
        goods.reserve_arrived(db, ctx.slug, done.no)
        return {
            "receipt": done.no,
            "po_status": done.po_status,
            "accepted": {k: str(v) for k, v in done.accepted.items()},
            "excess": {k: str(v) for k, v in done.excess.items()},
            "rematched": done.rematched,
        }

    return _receipt_error(decide)


@router.post("/receipts/{no}/photos", status_code=201, dependencies=[ratelimit.limited("upload")])
def upload_inspection_photo(
    no: str, file: UploadFile, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("grn.inspect"))]
) -> file_store.FileOut:
    data = file.file.read(file_store.MAX_BYTES + 1)
    if len(data) > file_store.MAX_BYTES:
        raise HTTPException(413, "File is too large")
    if data.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    else:
        raise HTTPException(422, "Choose a JPEG or PNG photo.")
    rows = _rows(db, "select * from goods_receipt where no = :n for update", n=no)
    if not rows:
        raise HTTPException(404, "Receipt not found.")
    if (blocked := _inspect_blocked(db, ctx, rows[0])) is not None:
        raise HTTPException(409, blocked or "This receipt is no longer waiting for inspection.")
    return file_store.save_file(
        db, ctx.slug, data, filename=file.filename or "Inspection photo", content_type=mime,
        doc_type="inspection_photo", uploaded_by=ctx.user_id, linked_type="goods_receipt", linked_id=no,
    )  # fmt: skip


@router.post("/receipts/{no}/reverse")
def reverse_receipt(
    no: str, payload: dict[str, Any], db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("grn.create"))],
) -> dict[str, Any]:  # fmt: skip
    """Reverse a whole receipt: at once inside the correction window, else a proposal (9.7)."""
    from p2p.receiving import reversal  # noqa: PLC0415 - the reversal service is block 9's

    try:
        return reversal.reverse_receipt(
            db, ctx.slug, no, ctx.user_id, str(payload.get("reason") or ""), as_of=business_today()
        )
    except reversal.ReversalError as exc:
        raise HTTPException(exc.status, str(exc)) from None


def _dispatch_action(call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return call()
    except dispatch.DispatchError as exc:
        raise HTTPException(409 if "does not exist" not in str(exc) else 404, str(exc)) from None


def _po_send_state(db: Session, po: dict[str, Any]) -> dict[str, Any]:
    from p2p.orders import po_dispatch_mail

    current = po_dispatch_mail.current_mail(db, po["no"], po["version"]) if po["status"] == "approved" else None
    return {
        "send_error": current["last_error"] if current else None,
        "send_retryable": bool(current and current["last_error"] and current["retryable"]),
        "send_queued": bool(current and current["status"] == "queued"),
    }


@router.post("/purchase-orders/{no}/send")
def send_purchase_order(
    no: str, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("po.send"))]
) -> dict[str, Any]:
    def send() -> dict[str, Any]:
        to = dispatch.send_po(db, no, sod.user(ctx.user_id), tenant=ctx.slug, retry=True)
        po = dict(db.execute(text("select no, version, status from po where no = :no"), {"no": no}).mappings().one())
        return {"sent_to": to if po["status"] == "sent" else None, "status": po["status"], **_po_send_state(db, po)}

    return _dispatch_action(send)


@router.post("/purchase-orders/{no}/acknowledge")
def acknowledge_purchase_order(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("po.send"))]
) -> dict[str, Any]:
    """The buyer records the supplier's acknowledgement of a version (on the phone, in a letter): a date per line and a
    note of how the supplier confirmed (OP-16)."""
    note = str(payload.get("note") or "").strip()
    if not note:
        raise HTTPException(422, "say how the supplier confirmed the order (a note is needed)")
    raw = payload.get("lines") or {}
    if not isinstance(raw, dict):
        raise HTTPException(422, "lines must map each line number to a date")
    try:
        lines = {int(k): date.fromisoformat(str(v)) if v else None for k, v in raw.items()}
    except ValueError:
        raise HTTPException(422, "each line's date must be like 2026-12-07") from None
    email = payload.get("email_id")
    if email is not None and (isinstance(email, bool) or not str(email).isdigit()):
        raise HTTPException(422, "email_id must be a whole number")
    seen = _seen_version(payload)  # the version on the buyer's screen (OP-9); omitted: the current one, recorded
    current = db.execute(text("select version from po where no = :n"), {"n": no}).scalar()
    try:
        warnings = dispatch.acknowledge(
            db, no, sod.user(ctx.user_id), version=seen, via="app", promised=lines, note=note, tenant=ctx.slug,
            detail=dispatch.AckDetail(email_id=int(email) if email is not None else None),
        )  # fmt: skip
    except dispatch.DispatchError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return {"status": "acknowledged", "version": seen if seen is not None else current, "warnings": warnings}


@router.post("/purchase-orders/{no}/remind")
def remind_supplier(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("po.send"))]
) -> dict[str, Any]:
    """The buyer's "Follow up" (kind delivery) or "Remind" (kind order): the platform emails the supplier's order contact."""
    try:
        to = manual_reminders.send(db, ctx.slug, sod.user(ctx.user_id), no, str(payload.get("kind") or ""))
    except manual_reminders.ReminderError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return {"sent_to": to}


@router.post("/purchase-orders/{no}/resend-link")
def resend_purchase_order_link(
    no: str, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("po.send"))]
) -> dict[str, Any]:
    """Send the order again: a new respond link for the current version to the supplier's order contact (a contact
    removed or changed)."""
    status = db.execute(text("select status from po where no = :n"), {"n": no}).scalar()
    if status is None:
        raise HTTPException(404, f"{no} does not exist")
    if status != "sent":
        raise HTTPException(
            409, f"{no} is {status}; only an order with the supplier and not yet acknowledged is sent again"
        )
    try:
        to, version = supplier_links.mail_current(
            db, ctx.slug, no, why="sent again by the buyer", actor=sod.user(ctx.user_id)
        )
    except supplier_links.LinkError as exc:
        raise HTTPException(409, str(exc)) from None
    return {"sent_to": to, "version": version}


@router.post("/purchase-orders/{no}/approve")
def approve_purchase_order(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("po.approve"))]
) -> dict[str, Any]:
    version, code = _seen_version(payload), payload.get("code")
    result = _po_action(
        lambda: po_workflow.approve(
            db, ctx.slug, no, ctx.user_id, payload.get("comment"), version=version, code=str(code) if code else None
        )
    )
    return {**result, "next": decision_followup.order_next(db, no)}


@router.post("/purchase-orders/{no}/reject")
def reject_purchase_order(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("po.approve"))]
) -> dict[str, Any]:
    version = _seen_version(payload)
    result = _po_action(lambda: po_workflow.reject(db, no, ctx.user_id, payload.get("reason"), version=version))
    return {**result, "next": decision_followup.order_next(db, no)}


@router.post("/purchase-orders/{no}/send-back")
def send_back_purchase_order(
    no: str, payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("po.approve"))]
) -> dict[str, Any]:
    version = _seen_version(payload)
    reason = payload.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise HTTPException(422, "Give a reason for sending the order back.")
    result = _po_action(lambda: po_workflow.send_back(db, ctx.slug, no, ctx.user_id, reason.strip(), version=version))
    return {**result, "next": decision_followup.order_next(db, no)}


def _seen_version(payload: dict[str, Any]) -> int | None:
    """The version of the order the person saw (DF-07); omitted: the current one."""
    raw = payload.get("version")
    if raw in (None, ""):
        return None
    if isinstance(raw, bool) or not str(raw).isdigit():
        raise HTTPException(422, "version must be a whole number")
    return int(raw)


@router.post("/purchase-orders/{no}/approval-code")
def purchase_order_approval_code(
    no: str,
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("po.approve"))],
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Email the approver whose turn it is a one-time code to approve this version of the order (above the limit)."""
    try:
        sent_to = po_workflow.send_code(db, no, ctx.user_id, version=_seen_version(payload or {}))
    except approvals.ApprovalError as exc:
        raise HTTPException(409, str(exc)) from None
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from None
    return {"sent_to": sent_to, "expires_minutes": int(po_workflow.CODES.ttl.total_seconds() // 60)}


_CONTRACT_TYPES = {
    "rate_contract": "Rate contract",
    "service_contract": "Service contract",
    "framework": "Framework agreement",
}


def _contract_json(c: dict[str, Any], use: ContractUse) -> dict[str, Any]:
    return {
        "id": c["code"],
        "title": f"{_CONTRACT_TYPES.get(c['type'], (c['type'] or 'Contract').replace('_', ' ').capitalize())} {c['code']}",
        "vendor": {"id": c["supplier_code"], "name": c["supplier_name"]},
        "status": c["status"],
        "value": _money(use.max_value),
        "used": str(use.used.quantize(Decimal("0.01"))),
        "remaining": _money(use.remaining),
        "pct_used": None if use.pct_used is None else str(use.pct_used),
        "start_date": c["valid_from"].isoformat() if c["valid_from"] else None,
        "end_date": c["valid_to"].isoformat() if c["valid_to"] else None,
    }


_CONTRACT = (
    "select c.*, coalesce(s.trade_name, s.legal_name) as supplier_name from contract c "
    "left join supplier s on s.code = c.supplier_code"
)


@router.get("/contracts", dependencies=[reads("contracts")])
def list_contracts(db: Db, ctx: Ctx) -> list[dict[str, Any]]:
    rows = _rows(db, _CONTRACT + " order by c.status = 'active' desc, c.valid_to desc nulls last, c.code")
    return [_contract_json(c, contract_usage.usage(db, c["code"])) for c in rows]


def _activation_refused(db: Session, code: str, user_id: int) -> str | None:
    """Why this person may not activate a contract from an award now, in words (the activate button explains it)."""
    from p2p.masters import documents_and_contracts as masters  # noqa: PLC0415 - one check, read for the screen

    try:
        masters.refuse_award_steps(db, code, user_id)
    except masters.MasterError as exc:
        return str(exc)
    return None


@router.get("/contracts/{code}", dependencies=[reads("contracts")])
def get_contract(code: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    rows = _rows(db, _CONTRACT + " where c.code = :c", c=code)
    if not rows:
        raise HTTPException(404, "Not found")
    c = rows[0]
    terms = [
        f"{label}: {value}"
        for label, value in (
            ("Payment terms", c["payment_terms_code"]),
            ("Delivery", c["delivery_terms"]),
            ("Freight", c["freight_terms"]),
            ("Warranty (months)", c["warranty_months"]),
            ("Service levels", c["sla_text"]),
        )
        if value
    ]
    releases = _rows(
        db,
        "select po.no, po.status, po.created_at, sum(l.taxable) as taxable from po_line l join po on po.no = l.po_no "
        "where l.source = 'contract' and l.source_ref = :c and po.status <> 'cancelled' and l.status <> 'cancelled' "
        "group by po.no, po.status, po.created_at order by po.created_at desc",
        c=code,
    )
    prices = _rows(
        db,
        "select p.id, p.item_code, i.name, p.uom, p.price, p.min_qty, p.valid_from, p.valid_to, p.lead_days, p.version, "
        "p.status, p.location_code, p.region_code from price_record p left join item i on i.code = p.item_code "
        "where p.contract_code = :c and p.status <> 'withdrawn' order by p.item_code, p.min_qty, p.version",
        c=code,
    )
    draft = next((p["version"] for p in prices if p["status"] == "draft"), None)
    waiting = db.execute(
        text("select id from proposal where action = :a and status = 'pending' and payload->>'contract' = :c"),
        {"a": "contract.price_version", "c": code},
    ).scalar()
    may_activate = can_anywhere(db, ctx.user_id, "contract.activate")
    words = regions.names(db)
    return {
        **_contract_json(c, contract_usage.usage(db, code)),
        # an active contract takes new prices as a draft version that someone else activates (D48)
        "can_manage": can_anywhere(db, ctx.user_id, "contract.manage") and c["status"] in ("draft", "active"),
        "can_activate": may_activate and c["status"] == "draft",
        # a contract from an award (task 12.3): the supplier accepts its terms first (D53)
        "source_rfq": c["source_rfq"],
        "award_decision_id": c["award_decision_id"],
        "supplier_accepted_at": _iso(c["supplier_accepted_at"]),
        "supplier_accepted_by": c["supplier_accepted_by"],
        "supplier_declined_at": _iso(c["supplier_declined_at"]),
        "decline_reason": c["decline_reason"],
        "activation_refused": _activation_refused(db, code, ctx.user_id) if c["status"] == "draft" else None,
        "draft_version": draft,
        "version_waiting": waiting is not None,
        "can_submit_version": c["status"] == "active" and draft is not None and waiting is None,
        "can_activate_version": may_activate and waiting is not None,
        "prices": [
            {
                "id": p["id"],
                "item_code": p["item_code"],
                "name": p["name"],
                "uom": p["uom"],
                "price": _money(p["price"]),
                "min_qty": _qty(p["min_qty"]),
                "valid_from": p["valid_from"].isoformat() if p["valid_from"] else None,
                "valid_to": p["valid_to"].isoformat() if p["valid_to"] else None,
                "lead_days": p["lead_days"],
                "version": p["version"],
                "status": p["status"],
                "location_code": p["location_code"],
                "region_code": p["region_code"],
                "where": scope_label(regions.price_scope(p), words),
            }
            for p in prices
        ],
        "regions": regions.regions(db),
        "terms": "\n".join(terms),
        "orders": [
            {
                "id": r["no"],
                "status": _PO_STATUS.get(r["status"], r["status"]),
                "amount": _money(r["taxable"]),
                "created_at": _iso(r["created_at"]),
            }
            for r in releases
        ],
    }


for _name in ("payments",):

    def _list(db: Db, ctx: Ctx) -> list[Any]:
        return []

    def _detail(item_id: int, db: Db, ctx: Ctx) -> None:
        raise HTTPException(404, "Not found")

    router.add_api_route(f"/{_name}", _list, methods=["GET"], name=f"list_{_name}", dependencies=[reads("payments")])
    router.add_api_route(
        f"/{_name}/{{item_id}}", _detail, methods=["GET"], name=f"get_{_name}", dependencies=[reads("payments")]
    )


@router.get("/search")
def search(db: Db, ctx: Ctx, q: str = Query(..., min_length=1)) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    if can_any(db, ctx.user_id, "track.view"):
        found = track.document_key(db, q)
        if found and track.Reader(db, ctx.user_id).can_read(*found):
            kind, no = found
            results.append({"type": "track", "id": no, "label": no, "meta": dict(STAGES)[kind]})
    like = f"%{q}%"
    if not can_any(db, ctx.user_id, *SCREENS["suppliers"]):
        return results
    vendors = _rows(db, _VENDOR + " where s.legal_name ilike :q or s.trade_name ilike :q order by 2 limit 5", q=like)
    results.extend({"type": "vendor", "id": v["id"], "label": v["name"], "meta": v["category"]} for v in vendors)
    return results


@router.get("/budgets/variance")
def budget_variance(db: Db, ctx: Annotated[routing.TenantContext, Depends(require("budget.view"))]) -> dict[str, Any]:
    """Budget against what is held and spent, financial year to date, per cost centre and GL account."""
    position = budget.variance(db, business_today())
    rows = position["rows"] + position["locations"] + position["unassigned"]
    if rows:
        codes = sorted({row["gl_code"] for row in rows})
        accounts = {
            row["code"]: row["name"]
            for row in _rows(db, "select code, name from gl_account where code = any(:codes)", codes=codes)
        }
        for row in rows:
            row["gl_name"] = accounts.get(row["gl_code"])
    return position


# ---- the assistant: connected in a later step ------------------------------------------------


_GATEWAY: Gateway | None = None


def assistant_gateway() -> Gateway:
    """One model gateway for the whole process, so the providers' rate limits are shared by every conversation."""
    global _GATEWAY
    if _GATEWAY is None:
        _GATEWAY = Gateway()
    return _GATEWAY


def use_gateway(gateway: Gateway | None) -> None:
    """Replace the gateway (tests give it a scripted model); None goes back to the configured one."""
    global _GATEWAY
    _GATEWAY = gateway


SUGGESTIONS = ["What is waiting for me?", "Which requests have been approved?", "Show the latest purchase orders"]


def _answer(ctx: routing.TenantContext, message: str, current_record: str) -> tuple[str, list[dict[str, str]], str]:
    engine = routing.engine_for(ctx.slug)
    with Session(engine) as db:
        records = assistant_records.Records(db, ctx)
        direct, matches = records.lookup(message)
        if direct:
            if len(matches) == 1:
                record = matches[0]
                return f"Opened {record.title}", record.links(), record.href
            if matches:
                labels = [r.title if r.ref in r.title else f"{r.title} ({r.ref})" for r in matches]
                links = [{"label": label, "href": r.href} for label, r in zip(labels, matches, strict=True)]
                return "I found these records.\n" + "\n".join(f"- {label}" for label in labels), links, ""
            return (
                "I found no matching record you can open. Check the number or ask your administrator for access.",
                [],
                "",
            )
        if not assistant.enabled(db):
            return assistant.SWITCHED_OFF, [], ""
        question = f"{message}\n\n(Current record: {current_record})" if current_record else message
        read = message.split(maxsplit=1)[0].casefold() in {"open", "find", "show", "list"}
        if not read and assistant_stock.question_params(question) is None and intake.wants(db, ctx.user_id, message):
            answer = intake.handle(db, ctx.slug, ctx.user_id, message, assistant_gateway()).message
        else:
            answer = assistant.ask(db, ctx.slug, ctx.user_id, question, assistant_gateway()).text
        return answer, records.answer_links(answer), ""


@router.post("/chat", dependencies=[ratelimit.limited("model")])
async def chat(payload: dict[str, Any], ctx: Ctx) -> StreamingResponse:
    session = str(payload.get("session_id") or uuid.uuid4())
    message = str(payload.get("message") or "").strip()[:2000]
    current_record = str(payload.get("current_record") or "").strip()[:130]

    async def stream() -> AsyncIterator[str]:
        yield f"data: {json.dumps({'type': 'session', 'session_id': session, 'category': 'assistant'})}\n\n"
        reply, links, opened = (
            await run_in_threadpool(_answer, ctx, message, current_record)
            if message
            else ("Ask me about a request, a quotation, a purchase order or an item in stock.", [], "")
        )
        for part in reply.splitlines(keepends=True) or [reply]:
            yield f"data: {json.dumps({'type': 'token', 'content': part})}\n\n"
        if links:
            yield f"data: {json.dumps({'type': 'records', 'links': links, 'open': opened})}\n\n"
        yield f"data: {json.dumps({'type': 'suggestions', 'suggestions': SUGGESTIONS})}\n\n"
        yield f"data: {json.dumps({'type': 'done'})}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")


# ---- live updates (the interface opens two WebSockets) ---------------------------------------


def _slug_from_token(token: str) -> tuple[str, int] | None:
    try:
        claims = decode_access_token(token)
    except jwt.PyJWTError:
        return None
    return str(claims["tenant"]), int(claims["sub"])


async def _push_new_rows(
    ws: WebSocket, slug: str, max_sql: str, query: str, params: dict[str, Any], shape: Any
) -> None:
    """Accept the connection, then send rows created after it was opened, checking every two seconds, until the client
    goes away. What exists is read before the accept, so a row made the moment the client is connected is still sent."""
    engine = routing.engine_for(slug)

    def current_max() -> int:
        with Session(engine) as db:
            return int(db.execute(text(max_sql)).scalar_one())

    def fetch(after: int) -> list[dict[str, Any]]:
        with Session(engine) as db:
            return _rows(db, query, after=after, **params)

    first = await run_in_threadpool(current_max)  # what exists now is history; only newer rows are pushed
    await ws.accept()

    async def pusher() -> None:
        last = first
        while True:
            await asyncio.sleep(2)
            for row in await run_in_threadpool(fetch, last):
                await ws.send_json(shape(row))
                last = max(last, row["id"])

    task = asyncio.create_task(pusher())
    try:
        while True:
            message = await ws.receive()  # nothing is expected from the client; this notices when it disconnects
            if message["type"] == "websocket.disconnect":
                break
    finally:
        task.cancel()


@sockets.websocket("/ws/notifications")
async def ws_notifications(ws: WebSocket, token: str = "") -> None:
    who = _slug_from_token(token)
    if who is None:
        await ws.close(code=4401)
        return
    slug, user = who
    try:
        await _push_new_rows(
            ws,
            slug,
            "select coalesce(max(id), 0) from notification",
            "select * from notification where id > :after and (user_id = :u or user_id is null) order by id limit 50",
            {"u": user},
            _notification,
        )
    except WebSocketDisconnect:
        return


@sockets.websocket("/ws/trail/{session_id}")
async def ws_trail(ws: WebSocket, session_id: str, token: str = "") -> None:
    who = _slug_from_token(token)
    if who is None:
        await ws.close(code=4401)
        return
    slug, user_id = who

    def whole_trail() -> bool:
        with Session(routing.engine_for(slug)) as db:
            return can_any(db, user_id, *SCREENS["trail"])

    # those who decide on agent work see every step as it happens; anyone else only the steps of their own runs
    mine = "" if await run_in_threadpool(whole_trail) else " and r.user_id = :me"
    try:
        await _push_new_rows(
            ws,
            slug,
            "select coalesce(max(id), 0) from agent_step",
            f"{_TRAIL_SQL}{mine} and s.id > :after order by s.id limit 50",  # noqa: S608
            {"me": user_id} if mine else {},
            _trail_row,
        )
    except WebSocketDisconnect:
        return
