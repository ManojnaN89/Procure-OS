"""Tenant-scoped Autopilot settings, decision evidence and retries."""

import logging
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from p2p.agents import ai_feed, autopilot, autopilot_activity, autopilot_policy, autopilot_visibility, capabilities
from p2p.formulas.calendar import business_now, business_today
from p2p.invoices import service as invoices
from p2p.platform import audit, payment_api, permissions, routing, sod
from p2p.platform.rows import rows
from p2p.requests import demand_list

log = logging.getLogger(__name__)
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
PANEL_READ = permissions.require_any(*autopilot_visibility.DASHBOARD_PERMISSIONS, what="see the Autopilot dashboard")
_RECORDS = {
    "request": ("request", "requests"),
    "rfq": ("rfq", "quotations"),
    "po": ("po", "orders_read"),
    "receipt": ("goods_receipt", "receiving"),
    "invoice": ("invoice", None),
    "payment_run": ("payment_run", None),
}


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
    now = business_now()
    result = autopilot_policy.publish(db, ctx.slug, sod.user(ctx.user_id), body, now=now)
    db.commit()
    if body.enabled:  # demand that arrived while Autopilot was off is planned now, not at the next import
        try:
            demand_list.resume_waiting(db, ctx.slug, now=now)
        except Exception:  # noqa: BLE001 - the saved policy stays saved; the daily store check plans the waiting demand
            db.rollback()
            log.exception("Autopilot policy saved, but its waiting demand could not be planned now")
            return {**result, "waiting_demand": "saved; waiting demand will be picked up by the next run"}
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


@router.get("/api/autopilot/dashboard", dependencies=[Depends(PANEL_READ)])
def get_dashboard(db: Db, ctx: Ctx, plant: str | None = None) -> dict[str, Any]:
    return autopilot_visibility.dashboard(db, ctx.user_id, business_now(), plant)


@router.get("/api/autopilot/activity", dependencies=[Depends(LOG_READ)])
def get_autopilot_activity(
    db: Db, ctx: Ctx, period: autopilot_activity.Period = "today", plant: str | None = None
) -> dict[str, Any]:
    """The Autopilot activity page: done by itself, handed to a person and checks only, for today, the week or month."""
    return autopilot_activity.activity(db, ctx.user_id, business_now(), period, plant or None)


@router.get("/api/records/{kind}/{no:path}/activity")
def get_activity(
    kind: str,
    no: str,
    db: Db,
    ctx: Ctx,
    after_id: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 40,
) -> dict[str, Any]:
    record = _RECORDS.get(kind)
    if record is None:
        raise HTTPException(404, "Record not found")
    table, screen = record
    if screen:
        permissions.need_screen(db, ctx.user_id, screen)
    elif kind == "payment_run":
        payment_api._may_read(db, ctx, no)
    elif not invoices.can_read(db, ctx.user_id, no):
        raise permissions.refused(*permissions.INVOICES)
    if not rows(db, f"select 1 from {table} where no = :no", no=no):  # noqa: S608 - allowlisted tables
        raise HTTPException(404, "Record not found")
    result = audit.activity(db, table, no, after_id=after_id, limit=limit)
    if not after_id and kind in {"request", "rfq", "po"}:
        subject = {"type": kind, "ref": no}
        if permissions.can(db, ctx.user_id, "admin.settings") or ai_feed.can_read(db, ctx.user_id, subject):
            result["decisions"] = autopilot_visibility.decisions(db, kind, no)
    return result


class RetryBody(BaseModel):
    log_id: Annotated[int, Field(gt=0)]
    reason: str


@router.post("/api/autopilot/stops/{task_id}/retry", status_code=202)
def retry_stop(task_id: int, body: RetryBody, db: Db, ctx: Ctx) -> dict[str, Any]:
    autopilot.queue_retry(db, ctx.slug, ctx.user_id, task_id, body.log_id, body.reason, now=business_now())
    db.commit()
    return {"task_id": task_id, "status": "queued"}
