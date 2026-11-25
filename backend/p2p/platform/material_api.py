"""Material requests for the store: the list with what is set aside and what is short, the store check, issue at
production start, cancelling, and making them for production orders already imported."""

from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import planning
from p2p.formulas.money import format_inr, format_qty
from p2p.platform import ratelimit, routing
from p2p.platform.permissions import can_anywhere, require
from p2p.platform.sod import user
from p2p.receiving.stock import StockError
from p2p.requests import material

router = APIRouter(prefix="/api/material-requests", tags=["material requests"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Viewer = Annotated[routing.TenantContext, Depends(require("stock.view"))]
Store = Annotated[routing.TenantContext, Depends(require("material.manage"))]
QTY_FIELDS = (
    "need_qty",
    "reserved_qty",
    "issued_qty",
    "requested_qty",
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


@router.post("/make")
def make(db: Db, ctx: Store) -> dict[str, Any]:
    """Material requests for production orders already imported that have none yet."""
    return {"material_requests": material.make_requests(db, user(ctx.user_id))}


@router.post("/check")
def check(db: Db, ctx: Store, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Work the store check out and propose it: what the stock covers, what is short. A storekeeper confirms it on
    Store check before anything is set aside or bought."""
    payload = payload or {}
    result = material.store_check(
        db,
        user(ctx.user_id),
        tenant=ctx.slug,
        location=str(payload.get("location") or "") or None,
        submit=payload.get("submit") if "submit" in payload else None,
    )
    return {
        "cases": [
            {k: c[k] for k in ("task_id", "po_no", "mr_no", "assignee", "due_at", "lines")} for c in result.cases
        ],
        "proposals": result.checks,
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


def _quantities(payload: dict[str, Any]) -> dict[int, Decimal] | None:
    given = payload.get("lines")
    if given is None:
        return None
    if not isinstance(given, dict):
        raise HTTPException(422, "lines must map line numbers to quantities")
    try:
        out = {int(k): Decimal(str(v)) for k, v in given.items()}
    except (ValueError, InvalidOperation):
        raise HTTPException(422, "lines must map line numbers to quantities") from None
    if not all(q.is_finite() for q in out.values()):
        raise HTTPException(422, "quantities must be numbers")
    return out


@router.post("/{no}/issue")
def issue(no: str, db: Db, ctx: Store, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Production starts: issue what is set aside (all of it, or {"lines": {line_no: qty}})."""
    try:
        issued = material.issue(db, ctx.user_id, no, _quantities(payload or {}))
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


@store_router.get("")
def pending_checks(db: Db, ctx: Viewer, mr_no: str | None = None) -> list[dict[str, Any]]:
    """The checks waiting for a storekeeper, with every figure the screen shows."""
    from p2p.requests import stock_check  # noqa: PLC0415 - one service for the check

    return stock_check.pending(db, mr_no=mr_no)


def _check_id(db: Session, no: str) -> int:
    found = db.execute(text("select id from stock_check where no = :n"), {"n": no}).scalar()
    if found is None:
        raise HTTPException(404, "There is no such stock check")
    return int(found)


@store_router.post("/{no}/confirm")
def confirm_check(no: str, db: Db, ctx: Store) -> dict[str, Any]:
    """The storekeeper confirms: the stock is set aside and the draft request for what is short is made. A check whose
    figures moved since it was proposed is replaced, not confirmed."""
    from p2p.requests import stock_check  # noqa: PLC0415

    try:
        return stock_check.confirm(db, user(ctx.user_id), _check_id(db, no), tenant=ctx.slug)
    except stock_check.Stale as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    except stock_check.StockCheckError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None


@store_router.post("/{no}/lines/{line_id}/correct")
def correct_check_line(no: str, line_id: int, payload: dict[str, Any], db: Db, ctx: Store) -> dict[str, Any]:
    """A correction lowers what is usable, with a reason (owner decision O-6). More stock is a stock count."""
    from p2p.requests import stock_check  # noqa: PLC0415

    try:
        counted = Decimal(str(payload.get("counted")))
    except (InvalidOperation, TypeError):
        raise HTTPException(422, "counted must be a quantity") from None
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
