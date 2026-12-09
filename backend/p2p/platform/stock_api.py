"""The store's stock quality and safety stock (tasks 4.1, 6.2) and the late-supply cases (task 6.1): held lots and their
decisions, asking to use safety stock, and the cases of supply promised too late."""

from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.workflow import name_of, org_code_of
from p2p.formulas.calendar import business_now, business_today
from p2p.formulas.money import format_qty
from p2p.platform import decision_followup, routing
from p2p.platform.permissions import SCREENS, WORDS, can, need_any, require, require_any
from p2p.platform.sod import user
from p2p.receiving import batches, quality, safety, transfers
from p2p.receiving.stock import StockError
from p2p.requests import drafts, material, replenishment, shortages, stock_check, supply_cases

router = APIRouter(tags=["stock"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Viewer = Annotated[routing.TenantContext, Depends(require("stock.view"))]
StockScreen = Annotated[
    routing.TenantContext, Depends(require_any(*SCREENS["stock"], what=WORDS["stock"]))
]  # the Stock menu item's reach
Quality = Annotated[routing.TenantContext, Depends(require("stock.quality"))]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
Restocker = Annotated[routing.TenantContext, Depends(require_any("material.manage", "replenishment.run"))]


class RestockItem(BaseModel):
    item_code: str = Field(min_length=1)
    location: str = Field(min_length=1)
    qty: Decimal | None = Field(default=None, gt=0, max_digits=14, decimal_places=3)


class RestockRun(BaseModel):
    location: str | None = None
    items: list[RestockItem] | None = Field(default=None, min_length=1)


def _restock_locations(db: Session, user_id: int, location: str | None) -> set[str]:
    department = drafts.planning_department(db)
    return {
        code
        for code in db.execute(text("select code from location where is_stock_location")).scalars()
        if (location is None or location == code)
        and (
            can(db, user_id, "replenishment.run", location=code, department=department)
            or can(db, user_id, "material.manage", location=code, department=department)
        )
    }


@router.get("/api/inventory/restock")
def preview_restock(db: Db, ctx: Restocker, location: str | None = None) -> dict[str, Any]:
    as_of = business_today()
    choices = replenishment.Restock(_restock_locations(db, ctx.user_id, location))
    plans, skipped = replenishment.plan(db, as_of, location=location, restock=choices)
    suggested = {
        (line.item_code, req.location_code): {"qty": format_qty(line.qty), "uom": line.uom, "value": str(line.value)}
        for req in plans
        for line in req.lines
    }
    refused = {(row.item_code, row.location_code): row.reason for row in skipped}
    return {
        "as_of": as_of.isoformat(),
        "items": [
            {
                "item_code": item,
                "location": place,
                **choices.evidence.get((item, place), {}),
                **suggested.get((item, place), {}),
                "blocked": refused.get((item, place)),
            }
            for item, place in sorted(suggested.keys() | refused.keys())
        ],
    }


@router.post("/api/inventory/restock")
def create_restock(payload: RestockRun, db: Db, ctx: Restocker) -> dict[str, Any]:
    locations = _restock_locations(db, ctx.user_id, payload.location)
    selected = {(item.item_code, item.location): item.qty for item in payload.items} if payload.items else None
    if not locations or (selected is not None and any(place not in locations for _, place in selected)):
        raise HTTPException(403, "You can create restock requests only for the stock locations you manage.")
    if payload.items is not None and selected is not None and len(payload.items) != len(selected):
        raise HTTPException(422, "Select an item only once at each location.")
    requester = org_code_of(db, ctx.user_id)
    if requester is None:
        raise HTTPException(403, "Link your login to a person in the company before creating a request.")
    now = business_now()
    result = replenishment.run(
        db,
        as_of=now.date(),
        actor=user(ctx.user_id),
        location=payload.location,
        tenant=ctx.slug,
        submit=True,
        now=now,
        restock=replenishment.Restock(locations, selected, requester=requester),
    )
    return {
        **replenishment.summary(result),
        "destinations": [
            decision_followup.request_for_user(db, request.no, ctx.user_id)
            for request in result.requests
            if request.no is not None
        ],
        "skipped_items": [
            {"item_code": row.item_code, "location": row.location_code, "reason": row.reason} for row in result.skipped
        ],
    }


def _decimal(payload: dict[str, Any], key: str, default: str | None = None) -> Decimal:
    raw = payload.get(key, default)
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        raise HTTPException(422, f"{key} must be a number") from None
    if not value.is_finite():
        raise HTTPException(422, f"{key} must be a number")
    return value


def _shown(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format_qty(value)
    return value.isoformat() if hasattr(value, "isoformat") else value


@router.post("/api/inventory/transfers", status_code=201)
def transfer_stock(
    payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require(transfers.ACTION))]
) -> dict[str, Any]:
    item = str(payload.get("item_code") or "")
    source = str(payload.get("source") or "")
    destination = str(payload.get("destination") or "")
    try:
        result = transfers.post(db, ctx.user_id, item, source, destination, _decimal(payload, "qty"))
    except StockError as exc:
        raise HTTPException(409, str(exc)) from None
    material.check_after(db, ctx.slug, [(item, source), (item, destination)], why=f"transfer {result['reference']}")
    return result


@router.get("/api/inventory/holds")
def list_holds(db: Db, ctx: StockScreen, item_code: str | None = None, location: str | None = None) -> dict[str, Any]:
    return {
        "holds": [{k: _shown(v) for k, v in h.items()} for h in quality.holds(db, item=item_code, location=location)]
    }


@router.get("/api/shortages")
def list_shortages(db: Db, ctx: Viewer, planning: bool = False) -> list[dict[str, Any]]:
    """Confirmed short lines, or the production planning view including lines set aside from stock."""
    rows = shortages.planning(db, ctx.user_id) if planning else shortages.listing(db)
    return [{k: _shown(v) for k, v in row.items()} for row in rows]


class ShortageRequest(BaseModel):
    mr_no: str = Field(min_length=1)
    item_code: str = Field(min_length=1)


@router.post("/api/shortages/request")
def request_for_shortage(payload: ShortageRequest, db: Db, ctx: Ctx) -> dict[str, Any]:
    """Create the purchase request for a confirmed shortage, or open the one that already buys for it."""
    place = db.execute(
        text(
            "select m.location_code, m.department_code from material_request m "
            "join material_request_line l on l.mr_no = m.no where m.no = :m and l.item_code = :i limit 1"
        ),
        {"m": payload.mr_no, "i": payload.item_code},
    ).first()
    if place is None:
        raise HTTPException(404, "Not found")
    if not can(db, ctx.user_id, "request.create", location=place[0], department=place[1]):
        raise HTTPException(403, "You cannot create purchase requests for this place.")
    requester = org_code_of(db, ctx.user_id)
    if requester is None:
        raise HTTPException(403, "Link your login to a person in the company before creating a request.")
    try:
        made = material.buy_shortfall(
            db, user(ctx.user_id), ctx.slug, payload.mr_no, payload.item_code, requester=requester
        )
    except material.MaterialError as exc:
        raise HTTPException(409, str(exc)) from None
    request_no = made["request_no"]
    return {**made, "next": decision_followup.request_for_user(db, request_no, ctx.user_id) if request_no else None}


@router.post("/api/inventory/holds", status_code=201)
def hold(payload: dict[str, Any], db: Db, ctx: Quality) -> dict[str, Any]:
    """Hold usable stock as quarantine or blocked, with a reason."""
    qty = _decimal(payload, "qty")
    try:
        done = quality.hold(
            db, ctx.slug, ctx.user_id, str(payload.get("item_code") or ""), str(payload.get("location") or ""), qty,
            str(payload.get("quality") or ""), str(payload.get("reason") or ""), payload.get("reference"),
        )  # fmt: skip
    except quality.QualityError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return {
        "hold_id": done.hold_id,
        "released": {mr: {i: format_qty(q) for i, q in v.items()} for mr, v in done.released.items()},
        "store_check": done.store_check,
    }


@router.post("/api/inventory/holds/{hold_id}/decide")
def decide(hold_id: int, payload: dict[str, Any], db: Db, ctx: Quality) -> dict[str, Any]:
    """The quality decision: quarantine to usable and/or blocked, blocked back to usable."""
    to_usable, to_blocked = _decimal(payload, "to_usable", "0"), _decimal(payload, "to_blocked", "0")
    try:
        done = quality.decide(
            db, ctx.slug, ctx.user_id, hold_id, to_usable, to_blocked, str(payload.get("reason") or "")
        )
    except quality.QualityError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return {
        "hold_id": done.hold_id,
        "left_qty": format_qty(done.left_qty),
        "blocked_hold_id": done.blocked_hold_id,
        "reserved_now": {mr: {i: format_qty(q) for i, q in v.items()} for mr, v in done.reservations.items()},
    }


# ---- batches: what is left of each, and the certificate a category requires -----------------------------


@router.get("/api/inventory/batches")
def list_batches(
    db: Db,
    ctx: StockScreen,
    item_code: str | None = None,
    location: str | None = None,
    open_only: bool = False,
) -> dict[str, Any]:
    """The batches at these places, the one that expires first first, with what is left of each (and what waits in
    quarantine: a batch whose units are all held is listed too, with nothing usable left of it)."""
    found = batches.lots(db, item=item_code, location=location, open_only=open_only)
    return {"batches": [{k: _shown(v) for k, v in b.items()} for b in found]}


@router.post("/api/inventory/batches/{lot_id}/certificate")
def attach_certificate(
    lot_id: int,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("grn.inspect"))],
) -> dict[str, Any]:
    """Say that a batch's certificate is a file already uploaded with `/api/files`, with the number it carries. It counts
    once another person has verified it."""
    try:
        batches.attach_certificate(
            db, ctx.user_id, lot_id, document_id=int(payload.get("document_id") or 0), number=payload.get("number")
        )
    except batches.BatchError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return {"lot_id": lot_id, "verified": False}


@router.post("/api/inventory/batches/{lot_id}/certificate/verify")
def verify_certificate(
    lot_id: int,
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("grn.inspect"))],
) -> dict[str, Any]:
    """A second person checks the certificate against the original: never the one who uploaded it."""
    try:
        batches.verify_certificate(db, ctx.user_id, lot_id)
    except batches.BatchError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return {"lot_id": lot_id, "verified": True}


@router.post("/api/inventory/safety-overrides", status_code=202)
def ask_override(payload: dict[str, Any], db: Db, ctx: Ctx) -> dict[str, Any]:
    """Ask the manager to use safety stock: for an issue by hand, or for a material request line."""
    need_any(db, ctx.user_id, "stock.issue" if payload.get("kind") == "issue" else "material.manage")
    try:
        asked = safety.ask(db, ctx.slug, ctx.user_id, payload)
    except safety.OverrideError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return {"proposal_id": asked.proposal_id, "approver_hint": asked.approver_hint, "status": "waiting"}


# ---- late-supply cases ---------------------------------------------------------------------------------


def _case(db: Session, c: dict[str, Any]) -> dict[str, Any]:
    code = org_code_of(db, int(c["assignee"]))
    return {
        "task_id": c["task_id"], "po_no": c["po_no"], "mr_no": c["mr_no"], "order_no": c["order_no"],
        "supplier": c["supplier"], "assignee": name_of(db, code) if code else f"user {c['assignee']}",
        "due_at": c["due_at"].isoformat(), "lines": c["lines"], "buffer_days": c["buffer_days"],
        "outcome": c["outcome"], "note": c["note"], "title": c["title"],
        "closed_at": c["closed_at"].isoformat() if c["closed_at"] else None,
    }  # fmt: skip


@router.get("/api/supply-risks")
def list_risks(db: Db, ctx: Ctx, status: str = "open") -> dict[str, Any]:
    need_any(db, ctx.user_id, "stock.view", "po.create")
    if status not in ("open", "closed"):
        raise HTTPException(422, "status is open or closed")
    return {"cases": [_case(db, c) for c in supply_cases.listing(db, status=status)]}


@router.post("/api/supply-risks/{task_id}/close")
def close_risk(task_id: int, payload: dict[str, Any], db: Db, ctx: Ctx) -> dict[str, Any]:
    try:
        return supply_cases.close(db, ctx.user_id, task_id, str(payload.get("outcome") or ""), payload.get("note"))
    except supply_cases.CaseError as exc:
        raise HTTPException(exc.status, str(exc)) from None


Counts = Annotated[routing.TenantContext, Depends(require("material.manage"))]


@router.get("/api/inventory/count-proposals")
def list_count_proposals(db: Db, ctx: Viewer, status: str = "proposed") -> dict[str, Any]:
    """The stock count proposals a second person has to decide."""
    if status not in ("proposed", "approved", "rejected"):
        raise HTTPException(422, "status is proposed, approved or rejected")
    return {"proposals": stock_check.count_proposals(db, status=status)}


@router.post("/api/inventory/count-proposals/{proposal_id}/decide")
def decide_count_proposal(proposal_id: int, payload: dict[str, Any], db: Db, ctx: Counts) -> dict[str, Any]:
    """A second store person approves or refuses a count. Only approval writes the balance, as one count movement."""
    try:
        return stock_check.decide_count(
            db, user(ctx.user_id), proposal_id, str(payload.get("decision") or ""), payload.get("note"), tenant=ctx.slug
        )
    except (stock_check.StockCheckError, StockError) as exc:
        raise HTTPException(422, str(exc)) from None
