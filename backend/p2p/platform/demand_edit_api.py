"""Changing demand in the app: an open production order or sales order line (quantity, need-by, cancel), through the
same change path as a re-sent file (`requests/demand_edit.py`). Material request lines are changed on
`/api/material-requests` (`material_api.py`)."""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from p2p.platform import routing
from p2p.platform.permissions import require
from p2p.platform.sod import user
from p2p.requests import demand_edit

router = APIRouter(prefix="/api/demand", tags=["demand"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Editor = Annotated[routing.TenantContext, Depends(require("demand.import"))]


class QtyChange(BaseModel):
    qty: str | None = None
    need_by: date | None = None
    reason: str = ""


class Cancel(BaseModel):
    reason: str = ""


def _refused(exc: demand_edit.DemandEditError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


@router.get("/orders")
def open_orders(db: Db, ctx: Editor) -> dict[str, Any]:
    """The open production orders and sales order lines, each with whether it may be changed here."""
    return demand_edit.open_orders(db)


@router.put("/production-orders/{order_no}")
def change_production_order(order_no: str, body: QtyChange, db: Db, ctx: Editor) -> dict[str, Any]:
    try:
        return demand_edit.edit_production_order(
            db, user(ctx.user_id), order_no, qty=body.qty, need_by=body.need_by, reason=body.reason, tenant=ctx.slug
        )
    except demand_edit.DemandEditError as exc:
        db.rollback()
        raise _refused(exc) from None


@router.post("/production-orders/{order_no}/cancel")
def cancel_production_order(order_no: str, body: Cancel, db: Db, ctx: Editor) -> dict[str, Any]:
    try:
        return demand_edit.edit_production_order(
            db, user(ctx.user_id), order_no, cancel=True, reason=body.reason, tenant=ctx.slug
        )
    except demand_edit.DemandEditError as exc:
        db.rollback()
        raise _refused(exc) from None


@router.put("/sales-orders/{order_no}/{product_code}")
def change_sales_order(order_no: str, product_code: str, body: QtyChange, db: Db, ctx: Editor) -> dict[str, Any]:
    try:
        return demand_edit.edit_sales_order(
            db, user(ctx.user_id), order_no, product_code, qty=body.qty, need_by=body.need_by, reason=body.reason,
            tenant=ctx.slug,
        )  # fmt: skip
    except demand_edit.DemandEditError as exc:
        db.rollback()
        raise _refused(exc) from None


@router.post("/sales-orders/{order_no}/{product_code}/cancel")
def cancel_sales_order(order_no: str, product_code: str, body: Cancel, db: Db, ctx: Editor) -> dict[str, Any]:
    try:
        return demand_edit.edit_sales_order(
            db, user(ctx.user_id), order_no, product_code, cancel=True, reason=body.reason, tenant=ctx.slug
        )
    except demand_edit.DemandEditError as exc:
        db.rollback()
        raise _refused(exc) from None
