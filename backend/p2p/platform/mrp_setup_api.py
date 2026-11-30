"""Versioned MRP setup API."""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictInt
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.mrp import policy
from p2p.platform import routing
from p2p.platform.permissions import require
from p2p.platform.sod import user

router = APIRouter(prefix="/api/setup", tags=["mrp setup"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Admin = Annotated[routing.TenantContext, Depends(require("admin.settings"))]


class _Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    location: str | None = None
    effective_from: date
    expected_revision: StrictInt | None
    reason: str


class PolicyEdit(_Edit):
    item_code: str | None = None
    policy: dict[str, Any]


class Share(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supplier_code: str
    pct: Any


class SharesEdit(_Edit):
    item_code: str
    shares: list[Share]


@router.get("/mrp-policy")
def get_policy(
    db: Db,
    ctx: Admin,
    item_code: str | None = None,
    location: str | None = None,
    on: date | None = None,
) -> dict[str, Any]:
    result = policy.get(db, item_code, location, on or business_today())
    for field in ("fixed_lot", "pack_qty", "qty_tolerance", "qty_quantum"):
        if result["policy"][field] is not None:
            result["policy"][field] = str(result["policy"][field])
    return result


@router.get("/mrp-supplier-shares")
def get_shares(
    db: Db,
    ctx: Admin,
    item_code: str,
    location: str | None = None,
    on: date | None = None,
) -> dict[str, Any]:
    return policy.get_shares(db, item_code, location, on or business_today())


def _publish(
    db: Db,
    ctx: Admin,
    edit: PolicyEdit | SharesEdit,
) -> Any:
    try:
        return policy.publish(
            db,
            user(ctx.user_id),
            tenant=ctx.slug,
            item=edit.item_code,
            location=edit.location,
            on=edit.effective_from,
            today=business_today(),
            expected=edit.expected_revision,
            reason=edit.reason,
            values=edit.policy if isinstance(edit, PolicyEdit) else None,
            shares=[row.model_dump() for row in edit.shares] if isinstance(edit, SharesEdit) else None,
        )
    except (ValueError, ArithmeticError) as exc:
        db.rollback()
        return JSONResponse(
            {"detail": str(exc), "code": getattr(exc, "code", "invalid_policy")}, getattr(exc, "status", 422)
        )


@router.put("/mrp-policy")
def update_policy(db: Db, ctx: Admin, edit: PolicyEdit) -> Any:
    return _publish(db, ctx, edit)


@router.put("/mrp-supplier-shares")
def update_shares(db: Db, ctx: Admin, edit: SharesEdit) -> Any:
    return _publish(db, ctx, edit)
