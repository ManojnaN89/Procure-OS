"""API contracts for the RFQ timing policy and version-bound PO buying decisions."""

from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_now, business_today
from p2p.orders import autopilot_release, quotes
from p2p.platform import permissions, routing, sod
from p2p.platform.rows import rows
from p2p.sourcing import autopilot_buying

router = APIRouter(tags=["autopilot buying"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
Admin = Annotated[routing.TenantContext, Depends(permissions.require("admin.settings"))]
ReadBuying = permissions.require_any("po.create", "po.approve", what="review buying decisions")
WriteBuying = permissions.require("po.create")
UndoBuying = permissions.require_any(*autopilot_release.UNDO_RIGHTS, what="undo an internal purchase")


class Undo(BaseModel):
    version: int = Field(gt=0)
    reason: str


class SupplierChoice(BaseModel):
    rfq_no: str = Field(min_length=1)
    line_no: int = Field(gt=0)
    supplier_code: str = Field(min_length=1)
    qty: Decimal = Field(gt=0)


class Choice(BaseModel):
    version: int = Field(gt=0)
    reason: str = ""
    choices: list[SupplierChoice] = Field(min_length=1)


def _scope(db: Session, ctx: routing.TenantContext, no: str, *rights: str) -> None:
    found = rows(db, "select ship_to_location from po where no = :n", n=no)
    if not found or not any(
        permissions.can(db, ctx.user_id, right, location=found[0]["ship_to_location"]) for right in rights
    ):
        raise HTTPException(404, "Purchase order not found")


@router.get("/api/setup/autopilot-rfq")
def get_rfq_policy(db: Db, ctx: Admin) -> dict[str, Any]:
    return autopilot_buying.rfq_policy(db, business_today())


@router.put("/api/setup/autopilot-rfq")
def put_rfq_policy(body: autopilot_buying.RfqPolicyEdit, db: Db, ctx: Admin) -> dict[str, Any]:
    try:
        return autopilot_buying.publish_rfq_policy(db, ctx.slug, sod.user(ctx.user_id), body, now=business_now())
    except autopilot_release.ReleaseError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.get("/api/purchase-orders/{no}/buying-decision", dependencies=[Depends(ReadBuying)])
def buying_decision(no: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    _scope(db, ctx, no, "po.create", "po.approve")
    return autopilot_release.decision_view(db, no, business_now())


@router.post("/api/purchase-orders/{no}/undo", dependencies=[Depends(UndoBuying)])
def undo(no: str, body: Undo, db: Db, ctx: Ctx) -> dict[str, Any]:
    _scope(db, ctx, no, *autopilot_release.UNDO_RIGHTS)
    try:
        return autopilot_release.undo_release(
            db, ctx.slug, no, body.version, sod.user(ctx.user_id), body.reason, now=business_now()
        )
    except autopilot_release.ReleaseError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.post("/api/purchase-orders/{no}/supplier-choice", dependencies=[Depends(WriteBuying)])
def choose_supplier(no: str, body: Choice, db: Db, ctx: Ctx) -> dict[str, Any]:
    _scope(db, ctx, no, "po.create")
    try:
        return autopilot_release.override_selection(
            db,
            ctx.slug,
            no,
            body.version,
            sod.user(ctx.user_id),
            body.reason,
            [choice.model_dump() for choice in body.choices],
            now=business_now(),
        )
    except autopilot_release.ReleaseError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    except quotes.QuoteError as exc:
        raise HTTPException(422, str(exc)) from exc
