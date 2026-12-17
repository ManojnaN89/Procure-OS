"""Demand and need-check endpoints."""

from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_now, business_today
from p2p.platform import permissions, routing
from p2p.platform.sod import user
from p2p.requests import demand_list, need_check, supply_dates
from p2p.requests.need_check import NeedError
from p2p.sourcing import consolidation

router = APIRouter(prefix="/api")
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
Admin = Annotated[routing.TenantContext, Depends(permissions.require("admin.settings"))]
DemandReader = Annotated[routing.TenantContext, Depends(permissions.require_any(*demand_list.READ_ACTIONS))]


class Revision(BaseModel):
    revision: int = Field(ge=1)


class Reason(BaseModel):
    reason: str

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("A reason is required.")
        return value.strip()


class Review(Revision, Reason):
    decision: Literal["confirm", "decline"]


class Policy(Reason):
    expected_revision: int = Field(ge=1)
    effective_from: date
    usage_lookback_days: int = Field(gt=0)
    unusual_qty_multiplier: Decimal = Field(ge=0, max_digits=12, decimal_places=4)
    unusual_price_pct: Decimal = Field(ge=0, le=100, decimal_places=4)
    combine_window_days: int = Field(ge=0)
    receiving_buffer_days: int | None = Field(default=None, ge=0)


@router.get("/demand-lines")
def list_demand(
    db: Db,
    ctx: DemandReader,
    source_kind: str | None = None,
    status: str | None = None,
    after_id: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    return demand_list.listing(db, ctx.user_id, source_kind=source_kind, status=status, after_id=after_id, limit=limit)


@router.get("/demand-lines/{demand_id}/need-check")
def get_check(demand_id: int, db: Db, ctx: DemandReader) -> dict[str, Any]:
    try:
        return demand_list.checked(db, demand_list.visible_line(db, demand_id, ctx.user_id))
    except NeedError as exc:
        raise HTTPException(exc.status, str(exc)) from None


@router.post("/demand-lines/{demand_id}/submit")
def submit(demand_id: int, payload: Revision, db: Db, ctx: Ctx) -> dict[str, Any]:
    try:
        return demand_list.submit_group(db, ctx.slug, demand_id, ctx.user_id, payload.revision, now=business_now())
    except NeedError as exc:
        raise HTTPException(exc.status, str(exc)) from None


@router.post("/demand-lines/{demand_id}/need-decision")
def decide(demand_id: int, payload: Review, db: Db, ctx: Ctx) -> dict[str, Any]:
    try:
        return demand_list.decide(
            db,
            ctx.slug,
            demand_id,
            ctx.user_id,
            revision=payload.revision,
            accepted=payload.decision == "confirm",
            reason=payload.reason,
            now=business_now(),
        )
    except NeedError as exc:
        raise HTTPException(exc.status, str(exc)) from None


def _policy_payload(db: Session, row: dict[str, Any]) -> dict[str, Any]:
    return {
        **{key: str(value) if isinstance(value, Decimal) else value for key, value in row.items()},
        "receiving_buffer_days": supply_dates.buffer_days(db),
    }


@router.get("/setup/need-check")
def get_policy(db: Db, ctx: Admin) -> dict[str, Any]:
    return _policy_payload(db, need_check.policy_in_force(db, business_today()))


@router.put("/setup/need-check")
def put_policy(payload: Policy, db: Db, ctx: Admin) -> dict[str, Any]:
    try:
        if payload.receiving_buffer_days is not None and payload.receiving_buffer_days != supply_dates.buffer_days(db):
            raise NeedError("Change the receiving buffer in Settings under Policies.", 422)
        row = need_check.save_policy(
            db,
            ctx.slug,
            user(ctx.user_id),
            payload.model_dump(exclude={"expected_revision", "receiving_buffer_days"}),
            expected_revision=payload.expected_revision,
            now=business_now(),
        )
    except NeedError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    db.commit()
    return _policy_payload(db, row)


@router.post("/consolidation-proposals/{proposal_id}/reject")
def reject_consolidation(proposal_id: int, payload: Reason, db: Db, ctx: Ctx) -> dict[str, Any]:
    permissions.need_any(db, ctx.user_id, "po.create")
    location = db.execute(
        text("select location_code from consolidation_proposal where id = :id"), {"id": proposal_id}
    ).scalar()
    if location is None or not permissions.can(db, ctx.user_id, "po.create", location=location):
        raise HTTPException(404, "Consolidation proposal not found.")
    try:
        released = consolidation.reject(db, proposal_id, user(ctx.user_id), payload.reason)
    except consolidation.ConsolidationError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return {"id": proposal_id, "status": "rejected", "released_lines": released}
