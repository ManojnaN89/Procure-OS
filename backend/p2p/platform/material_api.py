"""Material requests for the store: the list with what is set aside and what is short, the store check, issue at
production start, cancelling, and making them for production orders already imported."""

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import planning
from p2p.approvals.workflow import name_of, org_code_of
from p2p.formulas import quantities as input_rules
from p2p.formulas.calendar import business_today
from p2p.formulas.money import format_inr, format_qty
from p2p.invoices.track import Reader
from p2p.platform import decision_followup, input_policy, ratelimit, routing
from p2p.platform.permissions import can, can_any, can_anywhere, require, require_any
from p2p.platform.sod import user
from p2p.receiving.stock import StockError
from p2p.requests import demand_edit, demand_list, estimates, material, progress, stock_check

router = APIRouter(prefix="/api/material-requests", tags=["material requests"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Viewer = Annotated[routing.TenantContext, Depends(require_any("stock.view", "material.manage", what="see stock"))]
Requester = Annotated[routing.TenantContext, Depends(require("request.view_own"))]
Store = Annotated[routing.TenantContext, Depends(require("material.manage"))]
QTY_FIELDS = (
    "need_qty",
    "entered_qty",
    "reserved_qty",
    "issued_qty",
    "issuable_qty",
    "requested_qty",
    "buy_qty",
    "short",
    "lacking_qty",
    "timely_qty",
    "late_qty",
    "at_risk_qty",
)


def _supply(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"doc_type": p["doc_type"], "doc_no": p["doc_no"], "line_no": p["line_no"], "qty": format_qty(p["qty"]),
         "date": p["date"].isoformat(), "date_kind": p["date_kind"], "timely": p["timely"], "supplier": p["supplier"]}
        for p in parts
    ]  # fmt: skip


def _shown(head: dict[str, Any]) -> dict[str, Any]:
    """Quantities as text (never a float on the way to the screen), dates as ISO."""
    lines = [
        {
            **{k: v for k, v in ln.items() if k not in QTY_FIELDS and k not in ("need_by", "latest_arrival", "supply")},
            **{k: format_qty(ln[k]) for k in QTY_FIELDS},
            "need_by": ln["need_by"].isoformat(),
            "latest_arrival": ln["latest_arrival"].isoformat() if ln["latest_arrival"] else None,
            "supply": _supply(ln["supply"]),
        }
        for ln in head["lines"]
    ]
    return {
        **{k: v for k, v in head.items() if k not in ("lines", "need_by", "created_at")},
        "need_by": head["need_by"].isoformat(),
        "created_at": head["created_at"].isoformat(),
        "lines": lines,
    }


@router.get("")
def list_requests(db: Db, ctx: Viewer, status: str | None = None) -> dict[str, Any]:
    return {
        "can_manage": can_anywhere(db, ctx.user_id, "material.manage"),
        "can_import": can_anywhere(db, ctx.user_id, "demand.import"),  # the ERP's files are loaded on this screen
        "requests": [_shown(h) for h in material.listing(db, status=status)],
    }


@router.get("/mine")
def my_material_requests(db: Db, ctx: Requester, worklist: bool = False) -> dict[str, Any]:
    """Read the requester's material needs in the quantities and units originally entered."""
    me = org_code_of(db, ctx.user_id)
    if me is None:
        return {"requests": []}

    rows = db.execute(
        text(
            "select m.no, m.status, m.location_code, m.department_code, m.need_by, m.created_at, "
            "exists (select 1 from material_request_line l where l.mr_no = m.no and l.reserved_qty > 0 "
            "and l.status = 'open') as ready_to_issue, "
            "sc.status as store_check_status, l.line_no, l.item_code, "
            "coalesce(i.name, l.item_code) as item_name, r.qty, r.unit as uom "
            "from material_request m "
            "left join lateral (select status from stock_check where mr_no = m.no order by id desc limit 1) sc on true "
            "left join (material_request_line l join material_requirement r "
            "on r.id = l.requirement_id and r.source_kind = 'manual') on l.mr_no = m.no "
            "left join item i on i.code = l.item_code "
            "where m.source_kind = 'manual' and m.requested_by = :me "
            "order by m.created_at desc, m.no desc, l.line_no"
        ),
        {"me": me},
    ).mappings()
    requests: dict[str, dict[str, Any]] = {}
    scope: dict[tuple[str, str | None], bool] = {}
    for row in rows:
        key = row["location_code"], row["department_code"]
        if key not in scope:
            scope[key] = can(db, ctx.user_id, "request.view_own", location=key[0], department=key[1])
        if not scope[key]:
            continue
        head = requests.get(row["no"])
        if head is None:
            head = {
                "no": row["no"],
                "status": row["status"],
                "store_check_status": row["store_check_status"],
                "lines": [],
            }
            if worklist:
                head.update(
                    need_by=row["need_by"].isoformat(),
                    created_at=row["created_at"].isoformat(),
                    ready_to_issue=row["ready_to_issue"],
                )
            requests[row["no"]] = head
        if row["line_no"] is not None:
            head["lines"].append(
                {
                    "line_no": row["line_no"],
                    "item_code": row["item_code"],
                    "item_name": row["item_name"],
                    "qty": format_qty(row["qty"]),
                    "uom": row["uom"],
                }
            )
    if worklist:
        summaries = _purchase_work(db, ctx.user_id, list(requests))
        reviews = demand_list.review_state(db, list(requests))
        for no, entry in requests.items():
            entry.update(summaries[no], review=reviews.get(no), requester_name=name_of(db, me))
    return {"requests": list(requests.values())}


def _purchase_work(db: Session, user_id: int, numbers: list[str]) -> dict[str, dict[str, Any]]:
    """The live stage of purchasing for these material lines, including shared purchases."""
    if not numbers:
        return {}
    reader = Reader(db, user_id)
    readable: dict[str, bool] = {}
    rows = (
        db.execute(
            text("""
            select m.mr_no, r.no, r.status, r.created_at,
                   array_agg(distinct p.line_no) filter (where p.status <> 'cancelled' and m.status <> 'cancelled') as lines,
                   bool_or(p.status = 'ordered') as ordered, bool_or(q.status <> 'cancelled') as quoted,
                   (select u.name from approval_step s join org_user u on u.code = coalesce(s.delegate, s.approver)
                    where s.request_no = r.no and s.round = r.approval_round and s.status = 'pending'
                    order by s.step limit 1) as waiting_for
            from material_request_buy b join material_request_line m on m.id = b.mr_line_id
            join request r on r.no = b.request_no
            join request_line p on p.request_no = b.request_no and p.line_no = b.request_line_no
            left join sourcing_decision d on d.request_no = p.request_no and d.line_no = p.line_no
            left join rfq q on q.no = d.rfq_no
            where m.mr_no = any(:numbers)
            group by m.mr_no, r.no order by r.created_at desc, r.no desc
        """),
            {"numbers": numbers},
        )
        .mappings()
        .all()
    )
    orders = progress.by_request(db, list({row["no"] for row in rows}))
    amounts = estimates.material_values(db, numbers, business_today())
    result: dict[str, dict[str, Any]] = {
        no: {"amount": str(amounts[no]) if amounts.get(no) is not None else None, "purchases": []} for no in numbers
    }
    material_parts: dict[str, list[progress.Progress]] = {}
    for row in rows:
        no = row["no"]
        if no not in readable:
            readable[no] = reader.can_read("request", no)
        parts = [part for line in row["lines"] or [] for part in orders.get(no, {}).get(line, [])]
        order = progress.summarize(parts)
        stage = "order" if order or row["ordered"] else "quotation" if row["quoted"] else None
        status = order.status if order else row["status"]
        if order is None and status == "closed" and row["ordered"]:
            status = "ordered"
        if row["status"] not in ("cancelled", "rejected"):
            material_parts.setdefault(row["mr_no"], []).extend(parts)
        result[row["mr_no"]]["purchases"].append(
            {
                "id": no,
                "status": status,
                "stage": stage,
                "order_due": order.due.isoformat() if order and order.due else None,
                "waiting_for": row["waiting_for"],
                "created_at": row["created_at"].isoformat(),
                "can_open": readable[no],
            }
        )
    for no, parts in material_parts.items():
        if order := progress.summarize(parts):
            result[no].update(order_status=order.status, order_due=order.due.isoformat() if order.due else None)
    return result


@router.get("/mine/{no}")
def my_material_request(no: str, db: Db, ctx: Requester) -> dict[str, Any]:
    me = org_code_of(db, ctx.user_id)
    mine = (
        db.execute(
            text("""
            select m.location_code, m.department_code, m.reason, u.name as requester_name, l.name as location_name
            from material_request m join org_user u on u.code = m.requested_by
            left join location l on l.code = m.location_code
            where m.no = :no and m.requested_by = :me and m.source_kind = 'manual'
            """),
            {"no": no, "me": me},
        )
        .mappings()
        .first()
    )
    if mine is None or not can(
        db, ctx.user_id, "request.view_own", location=mine["location_code"], department=mine["department_code"]
    ):
        raise HTTPException(404, "Material request not found")
    found = material.listing(db, no=no)
    if not found:
        raise HTTPException(404, "Material request not found")
    shown = _shown(found[0])
    for line in shown["lines"]:
        for part in line["supply"]:
            part.pop("supplier", None)
    review = demand_list.review_state(db, [no]).get(no)
    return {**shown, **dict(mine), **_purchase_work(db, ctx.user_id, [no])[no], "review": review}


@router.post("/make")
def make(db: Db, ctx: Store) -> dict[str, Any]:
    """Material requests for production orders already imported that have none yet."""
    return {"material_requests": material.make_requests(db, user(ctx.user_id))}


@router.post("/check")
def check(db: Db, ctx: Store, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Work the store check out and propose it: what the stock covers, what is short. A storekeeper confirms it on
    Store check before anything is set aside or bought."""
    payload = payload or {}
    location = str(payload.get("location") or "") or None
    result = material.store_check(
        db,
        user(ctx.user_id),
        tenant=ctx.slug,
        location=location,
        submit=payload.get("submit") if "submit" in payload else None,
        skip_pending=True,
    )
    return {
        "cases": [
            {k: c[k] for k in ("task_id", "po_no", "mr_no", "assignee", "due_at", "lines")} for c in result.cases
        ],
        "proposals": result.checks,
        "pending": result.pending_checks,
        "held": demand_list.store_holds(db, ctx.user_id, location=location),
        "checked": [
            {
                "no": c.mr_no,
                "order_no": c.order_no,
                "reserved_now": {ln.item_code: format_qty(ln.reserved_now) for ln in c.lines if ln.reserved_now},
                "short": {ln.item_code: format_qty(ln.short) for ln in c.lines if ln.short},
                "at_risk": {ln.item_code: format_qty(ln.at_risk) for ln in c.lines if ln.at_risk},
                "unpriced": c.unpriced,
                "combined_into": c.combined,
                "purchase_request": None
                if c.request is None
                else {
                    "no": c.request.no,
                    "lines": len(c.request.lines),
                    "total_value": str(c.request.total_value),
                    "total_shown": format_inr(c.request.total_value),
                    "route": c.request.route,
                    "outcome": c.request.outcome,
                    "submit_error": c.request.submit_error,
                },
            }
            for c in result.requests
        ],
    }


@router.get("/autopilot-hold")
def autopilot_hold(case_key: str, db: Db, ctx: Store) -> dict[str, Any]:
    for hold in demand_list.store_holds(db, ctx.user_id):
        if hold["case_key"] == case_key:
            return hold
    raise HTTPException(404, "This hold is no longer on your store check.")


def _quantities(payload: dict[str, Any]) -> dict[int, Decimal] | None:
    given = payload.get("lines")
    if given is None:
        return None
    if not isinstance(given, dict):
        raise HTTPException(422, "lines must map line numbers to quantities")
    try:
        return {
            input_rules.integer(k, "Line number", minimum=1): input_rules.number(v, f"Line {k} quantity")
            for k, v in given.items()
        }
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.post("/{no}/issue")
def issue(no: str, db: Db, ctx: Store, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Production starts: issue what is set aside (all of it, or {"lines": {line_no: qty}})."""
    try:
        issued = material.issue(db, ctx.user_id, no, _quantities(payload or {}))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except (material.MaterialError, StockError) as exc:
        raise HTTPException(404 if "there is no" in str(exc) else 409, str(exc)) from None
    return {"issued": {k: format_qty(v) for k, v in issued.items()}}


@router.post("/{no}/cancel")
def cancel(no: str, payload: dict[str, Any], db: Db, ctx: Store) -> dict[str, Any]:
    try:
        done = material.cancel(db, ctx.user_id, no, str(payload.get("reason") or ""), tenant=ctx.slug)
    except material.MaterialError as exc:
        raise HTTPException(404 if "there is no" in str(exc) else 409, str(exc)) from None
    return {"status": "cancelled", **done}


class LineChange(BaseModel):
    qty: str | None = None
    need_by: date | None = None
    reason: str = ""


@router.put("/{no}/lines/{line_no}")
def change_line(no: str, line_no: int, body: LineChange, db: Db, ctx: Store) -> dict[str, Any]:
    """A new quantity (stock unit) or need-by for an open line; zero cancels it. Less cuts and releases as a cancel
    does; more is bought by the store check, which runs again for the item and place (`requests/demand_edit.py`)."""
    try:
        return demand_edit.edit_material_line(
            db, user(ctx.user_id), no, line_no, qty=body.qty, need_by=body.need_by, reason=body.reason, tenant=ctx.slug
        )
    except demand_edit.DemandEditError as exc:
        db.rollback()
        raise HTTPException(exc.status, str(exc)) from None


@router.post("/{no}/explain", dependencies=[ratelimit.limited("model")])
def explain(no: str, db: Db, ctx: Viewer) -> dict[str, Any]:
    """The planning capability explains the request's short and at-risk lines from the engine's figures (or, switched
    off or not trusted, only the figures)."""
    try:
        got = planning.explain(db, ctx.slug, ctx.user_id, no, planning_gateway())
    except planning.UnknownRequest as exc:
        raise HTTPException(404, str(exc)) from None
    return {
        "status": got.status, "note_id": got.note_id, "summary": got.summary, "lines": got.lines, "facts": got.facts,
        "reasons": got.reasons, "run_id": got.run_id,
    }  # fmt: skip


def planning_gateway() -> Any:
    """The process's model gateway (the assistant's: one set of rate limits)."""
    from p2p.platform.ui_api import assistant_gateway  # noqa: PLC0415 - one gateway for the process

    return assistant_gateway()


# ---- the store check a storekeeper answers (D-4, brief 5.4) ------------------------------------------------
store_router = APIRouter(prefix="/api/store-checks", tags=["store check"])
CheckViewer = Annotated[
    routing.TenantContext, Depends(require_any("stock.view", "material.manage", "mrp.release", what="see stock checks"))
]
Planner = Annotated[routing.TenantContext, Depends(require("mrp.release"))]


class CheckDecision(BaseModel):
    reason: str = Field(min_length=1)


class CheckLineEdit(BaseModel):
    qty: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=4)
    need_by: date | None = None


class CheckResend(BaseModel):
    note: str = ""
    lines: dict[int, CheckLineEdit] = Field(default_factory=dict)


@store_router.get("")
def pending_checks(db: Db, ctx: Viewer, mr_no: str | None = None) -> list[dict[str, Any]]:
    """The checks waiting for a storekeeper, with every figure the screen shows."""
    return stock_check.pending(db, mr_no=mr_no)


def _check_id(db: Session, no: str) -> int:
    found = db.execute(text("select id from stock_check where no = :n"), {"n": no}).scalar()
    if found is None:
        raise HTTPException(404, "There is no such stock check")
    return int(found)


def _confirmation_result(db: Session, ctx: routing.TenantContext, result: dict[str, Any]) -> dict[str, Any]:
    reader = Reader(db, ctx.user_id)
    next_step = decision_followup.stock_next(db, result["mr_no"], reader, request_nos=result["requests"])
    for doc in next_step["documents"]:
        if reader.can_read("request", doc["no"]):
            doc["href"] = reader.link("request", doc["no"])
    return {**result, "next": next_step}


@store_router.get("/{no}")
def stock_check_record(no: str, db: Db, ctx: CheckViewer) -> dict[str, Any]:
    check = stock_check.detail(db, no)
    if check is None:
        raise HTTPException(404, "There is no such stock check")
    can_plan = stock_check.can_plan(db, ctx.user_id, check["mr_no"])
    if not (can_plan or can_any(db, ctx.user_id, "stock.view", "material.manage")):
        raise HTTPException(404, "There is no such stock check")
    check["can_resend"] = can_plan and check["status"] == "sent_back" and not check["replacement"]
    if check["can_resend"]:
        policy = input_policy.load(db)
        check["latest_need_by"] = policy.latest_need(business_today()).isoformat()
        check["max_quantity"] = format_qty(policy.max_qty)
        check["planner_lines"] = [
            {
                "id": line["mr_line_id"],
                "item": line["item_name"],
                "unit": line["unit"],
                "whole_quantity": policy.whole(
                    line["unit"], line["attributes"] if line["unit"] == line["base_uom"] else None
                ),
                "qty": format_qty(line["qty"]),
                "need_by": line["need_by"].isoformat(),
            }
            for line in stock_check.planner_lines(db, check["mr_no"])
        ]
    if "result" in check:
        check["result"] = _confirmation_result(db, ctx, check["result"])
    return check


@store_router.post("/{no}/confirm", response_model=None)
def confirm_check(no: str, db: Db, ctx: Store) -> dict[str, Any] | JSONResponse:
    """The storekeeper confirms: the stock is set aside and the draft request for what is short is made. A check whose
    figures moved since it was proposed is replaced, not confirmed."""
    try:
        result = stock_check.confirm(db, user(ctx.user_id), _check_id(db, no), tenant=ctx.slug)
        return _confirmation_result(db, ctx, result)
    except stock_check.Stale as exc:
        db.rollback()
        return JSONResponse(status_code=409, content={"detail": str(exc), "replacement": exc.replacement})
    except stock_check.StockCheckError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None


@store_router.post("/{no}/send-back")
def send_check_back(no: str, payload: CheckDecision, db: Db, ctx: Store) -> dict[str, Any]:
    try:
        return stock_check.decide(
            db, user(ctx.user_id), _check_id(db, no), "send_back", payload.reason, tenant=ctx.slug
        )
    except stock_check.StockCheckError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None


@store_router.post("/{no}/reject")
def reject_check(no: str, payload: CheckDecision, db: Db, ctx: Store) -> dict[str, Any]:
    try:
        return stock_check.decide(db, user(ctx.user_id), _check_id(db, no), "reject", payload.reason, tenant=ctx.slug)
    except stock_check.StockCheckError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None


@store_router.post("/{no}/resend")
def resend_check(no: str, payload: CheckResend, db: Db, ctx: Planner) -> dict[str, Any]:
    try:
        return stock_check.resend(
            db,
            user(ctx.user_id),
            _check_id(db, no),
            payload.note,
            tenant=ctx.slug,
            edits={line_id: (edit.qty, edit.need_by) for line_id, edit in payload.lines.items()},
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from None
    except stock_check.StockCheckError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None


@store_router.post("/{no}/lines/{line_id}/correct")
def correct_check_line(no: str, line_id: int, payload: dict[str, Any], db: Db, ctx: Store) -> dict[str, Any]:
    """A correction lowers what is usable, with a reason (owner decision O-6). More stock is a stock count."""
    try:
        counted = Decimal(str(payload.get("counted")))
    except (InvalidOperation, TypeError):
        raise HTTPException(422, "counted must be a quantity") from None
    if not counted.is_finite():
        raise HTTPException(422, "counted must be a quantity")
    try:
        return stock_check.correct(
            db,
            user(ctx.user_id),
            _check_id(db, no),
            line_id,
            counted,
            str(payload.get("reason") or ""),
            tenant=ctx.slug,
        )
    except stock_check.StockCheckError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
