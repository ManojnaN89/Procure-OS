"""Autopilot delivery policy, Store due list, and receipt progress APIs."""

from datetime import date
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from p2p.approvals.workflow import org_code_of
from p2p.formulas import deliveries
from p2p.formulas.calendar import business_now, business_today
from p2p.orders import autopilot_followup, delivery_reminders
from p2p.platform import permissions, routing
from p2p.platform.sod import user
from p2p.receiving import autopilot_receipts

router = APIRouter(tags=["autopilot delivery and receipts"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
Admin = Annotated[routing.TenantContext, Depends(permissions.require("admin.settings"))]
Store = Annotated[routing.TenantContext, Depends(permissions.require_any("grn.create", "grn.inspect"))]
RECEIVING = ("grn.create", "grn.inspect")
CASE_OPERATORS = (*RECEIVING, "po.create", "po.approve", "receipt.reconcile")
CaseReader = Annotated[
    routing.TenantContext,
    Depends(permissions.require_any("request.view_own", *CASE_OPERATORS, what="read receipt progress")),
]


class PolicyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    supplier_ack_due_days: int = Field(ge=0)
    supplier_chase_days: int = Field(gt=0)
    supplier_chase_max: int = Field(ge=0)
    delivery_reminder_before_days: int = Field(ge=0)
    delivery_overdue_after_days: int = Field(ge=0)
    delivery_overdue_every_days: int = Field(gt=0)
    delivery_overdue_max: int = Field(ge=0)
    expected_revision: int = Field(gt=0)
    reason: str = Field(min_length=1, max_length=500)


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    receipt_ref: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=500)


def _policy(row: dict[str, Any]) -> dict[str, Any]:
    return {key: row[key] for key in (*autopilot_followup.TIMERS, "revision", "effective_from")}


@router.get("/api/setup/autopilot-delivery")
def get_delivery_policy(db: Db, ctx: Admin) -> dict[str, Any]:
    return _policy(autopilot_followup.policy_in_force(db, business_today()))


@router.put("/api/setup/autopilot-delivery")
def put_delivery_policy(payload: PolicyInput, db: Db, ctx: Admin) -> dict[str, Any]:
    try:
        row = autopilot_followup.publish(
            db,
            {key: getattr(payload, key) for key in autopilot_followup.TIMERS},
            expected_revision=payload.expected_revision,
            on=business_today(),
            actor=user(ctx.user_id),
            reason=payload.reason,
        )
    except autopilot_followup.PolicyConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    db.commit()
    return _policy(row)


@router.get("/api/receiving/due-today")
def due_today(
    db: Db,
    ctx: Store,
    on: date | None = None,
    location: str | None = None,
    include_overdue: bool = False,
) -> dict[str, Any]:
    day = on or business_today()
    if location is not None and not any(
        permissions.can(db, ctx.user_id, action, location=location) for action in RECEIVING
    ):
        raise permissions.refusal("grn.create", location, None)
    lines = []
    case_keys: dict[tuple[str, int], set[str]] = {}
    for row in autopilot_receipts.allocations(db):
        case_keys.setdefault((row["po_no"], row["po_line_no"]), set()).add(row["case_key"])
    for row in delivery_reminders.open_lines(db):
        place = row["ship_to_location"]
        if (location is not None and place != location) or not any(
            permissions.can(db, ctx.user_id, action, location=place) for action in RECEIVING
        ):
            continue
        due, basis = deliveries.line_due(row["promised_date"], row["need_by"])
        if due is None or not (due == day or (include_overdue and due < day)):
            continue
        lines.append(
            {
                "po_no": row["po_no"],
                "version": row["version"],
                "line_no": row["line_no"],
                "location": place,
                "supplier": row["supplier_code"],
                "item": row["item_code"],
                "uom": row["uom"],
                "ordered": str(row["qty"]),
                "accepted": str(row["received_qty"]),
                "remaining": str(row["remaining"]),
                "due_on": due,
                "due_basis": basis,
                "dispatch_qty": str(row["shipped"]),
                "dispatch_eta": row["eta"],
                "case_keys": sorted(case_keys.get((row["po_no"], row["line_no"]), set())),
                "pending_inspection": str(row["pending_inspection"]),
                "overdue": due < day,
            }
        )
    return {"on": day, "location": location, "lines": lines}


def _visible(db: Session, user_id: int, row: dict[str, Any]) -> bool:
    requester = org_code_of(db, user_id)
    return (
        requester is not None
        and requester == row["requester"]
        and permissions.can(
            db, user_id, "request.view_own", location=row["ship_to_location"], department=row["department"]
        )
    ) or any(
        permissions.can(db, user_id, action, location=row["ship_to_location"], department=row["department"])
        for action in CASE_OPERATORS
    )


@router.get("/api/autopilot/cases/{case_key}/receipt")
def case_receipt(case_key: str, db: Db, ctx: CaseReader) -> dict[str, Any]:
    rows = [r for r in autopilot_receipts.allocations(db, case_key=case_key) if _visible(db, ctx.user_id, r)]
    if not rows:
        raise HTTPException(404, "Receipt case not found.")
    return autopilot_receipts.progress(db, case_key, visible_sources={r["source_id"] for r in rows})


@router.post("/api/autopilot/cases/{case_key}/receipt/reconcile")
def reconcile_case(case_key: str, payload: ReviewInput, db: Db, ctx: Ctx) -> dict[str, Any]:
    rows = [r for r in autopilot_receipts.allocations(db, case_key=case_key) if _visible(db, ctx.user_id, r)]
    if not rows:
        raise HTTPException(404, "Receipt case not found.")
    allowed = [
        r
        for r in rows
        if permissions.can(
            db, ctx.user_id, "receipt.reconcile", location=r["ship_to_location"], department=r["department"]
        )
    ]
    if not allowed:
        raise permissions.refused("receipt.reconcile", what="reconcile receipts for this case")
    try:
        po_no = autopilot_receipts.receipt_order(db, payload.receipt_ref, {r["po_no"] for r in allowed})
        now = business_now()
        autopilot_receipts.review(
            db,
            ctx.slug,
            po_no,
            receipt_ref=payload.receipt_ref,
            event_key=f"manual:{po_no}:{payload.receipt_ref}:{uuid4()}",
            now=now,
            actor=user(ctx.user_id),
            reason=payload.reason,
        )
    except autopilot_receipts.ReceiptProgressError as exc:
        raise HTTPException(422, str(exc)) from None
    db.commit()
    return autopilot_receipts.progress(db, case_key, visible_sources={r["source_id"] for r in rows})
