"""Tenant-scoped Autopilot settings, decision evidence and retries."""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from p2p.agents import autopilot, autopilot_policy, capabilities
from p2p.formulas.calendar import business_now, business_today
from p2p.platform import permissions, routing, sod

router = APIRouter(tags=["autopilot"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
SettingsAdmin = Annotated[routing.TenantContext, Depends(permissions.require("admin.settings"))]
LOG_READ = permissions.require_any(
    "admin.settings",
    "admin.rules",
    "mrp.run",
    "material.manage",
    "request.approve",
    "rfq.send",
    "po.create",
    "po.approve",
    "grn.create",
    "budget.manage",
    what="review Autopilot decisions",
)


def _need_settings_admin(db: Session, ctx: routing.TenantContext) -> None:
    permissions.need(db, ctx.user_id, "admin.settings")
    if ctx.user_id not in capabilities.active_people(ctx.slug):
        raise permissions.refused("admin.settings")


@router.get("/api/setup/autopilot")
def get_policy(db: Db, ctx: SettingsAdmin, on: date | None = None) -> dict[str, Any]:
    _need_settings_admin(db, ctx)
    return autopilot_policy.listing(db, on or business_today())


@router.put("/api/setup/autopilot")
def put_policy(body: autopilot_policy.PolicyEdit, db: Db, ctx: SettingsAdmin) -> dict[str, Any]:
    _need_settings_admin(db, ctx)
    result = autopilot_policy.publish(db, ctx.slug, sod.user(ctx.user_id), body, now=business_now())
    db.commit()
    return result


@router.get("/api/autopilot/log", dependencies=[Depends(LOG_READ)])
def get_log(
    db: Db,
    ctx: Ctx,
    case_key: str | None = None,
    action: str | None = None,
    after_id: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    return autopilot.log_page(
        db, ctx.slug, ctx.user_id, case_key=case_key, action=action, after_id=after_id, limit=limit
    )


class RetryBody(BaseModel):
    log_id: Annotated[int, Field(gt=0)]
    reason: str


@router.post("/api/autopilot/stops/{task_id}/retry", status_code=202)
def retry_stop(task_id: int, body: RetryBody, db: Db, ctx: Ctx) -> dict[str, Any]:
    autopilot.queue_retry(db, ctx.slug, ctx.user_id, task_id, body.log_id, body.reason, now=business_now())
    db.commit()
    return {"task_id": task_id, "status": "queued"}
