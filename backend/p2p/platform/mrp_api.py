"""MRP: run the plan through the bills of materials, show the explosion, release the buy lines to the store check.

Routes only call the service (`mrp/service.py`), which writes and audits. Quantities and money leave as strings.
"""

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictInt
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.mrp import exceptions, policy, service
from p2p.platform import routing
from p2p.platform.permissions import can, require
from p2p.platform.sod import user

router = APIRouter(prefix="/api/mrp", tags=["mrp"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Runner = Annotated[routing.TenantContext, Depends(require("mrp.run"))]
Releaser = Annotated[routing.TenantContext, Depends(require("mrp.release"))]
Planner = Annotated[routing.TenantContext, Depends(require("mrp.firm"))]
Reader = Annotated[routing.TenantContext, Depends(require("master.view"))]


@router.post("/run")
def run_mrp(db: Db, ctx: Runner, payload: dict[str, Any] | None = None) -> Any:
    """Run MRP for one place or one order; an empty body sweeps every place in the planner's scope, one run each."""
    choices = payload or {}
    plan, location = choices.get("plan"), choices.get("location")
    try:
        if any(value is not None and (not isinstance(value, str) or not value.strip()) for value in (plan, location)):
            raise service.MrpError("Choose a place or production order by its code.")
        locations = None
        if not can(db, ctx.user_id, "mrp.run"):
            locations = {
                location
                for location in db.execute(text("select code from location")).scalars()
                if can(db, ctx.user_id, "mrp.run", location=location)
            }
        return service.run(db, user(ctx.user_id), plan=plan, location=location, locations=locations)
    except service.Conflict as exc:
        return _conflict(exc)
    except service.NoSuchRun as exc:
        raise HTTPException(404, str(exc)) from None
    except service.MrpError as exc:
        return JSONResponse({"detail": str(exc), "code": "invalid_planning_facts"}, 422)


@router.get("/run-options")
def run_options(db: Db, ctx: Runner) -> dict[str, Any]:
    return service.run_options(db, ctx.user_id)


@router.get("/runs")
def runs(db: Db, ctx: Runner) -> list[dict[str, Any]]:
    """The runs, newest first: what each covered, its lines, how many are short, and whether it was released."""
    return service.runs(db, user(ctx.user_id))


@router.get("/runs/{no}")
def run_detail(no: str, db: Db, ctx: Runner) -> dict[str, Any]:
    """One run: the parameters it used, every line's figures, and the explosion as a tree."""
    try:
        return service.run_detail(db, no, user(ctx.user_id))
    except service.NoSuchRun as exc:
        raise HTTPException(404, str(exc)) from None


@router.post("/runs/{no}/release")
def release(no: str, db: Db, ctx: Releaser) -> Any:
    """Release the buy lines to the store check (one open requirement each, basis net) and show the make lines."""
    try:
        actor = user(ctx.user_id)
        service.run_header(db, no, actor, "mrp.release")
        return service.release(db, no, actor, idempotent=True)
    except service.Conflict as exc:
        return _conflict(exc)
    except service.NoSuchRun as exc:
        raise HTTPException(404, str(exc)) from None
    except service.MrpError as exc:
        raise HTTPException(422, str(exc)) from None


def _conflict(exc: service.Conflict) -> JSONResponse:
    return JSONResponse({"detail": str(exc), "code": exc.code}, 409)


class FirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str


class FirmEdit(FirmBody):
    revision: StrictInt
    qty: Any
    due_on: date
    status: Literal["firm", "unfirmed"]


@router.get("/runs/{no}/exceptions")
def run_exceptions(no: str, db: Db, ctx: Runner) -> Any:
    try:
        return {"items": exceptions.list_for_run(db, user(ctx.user_id), no)}
    except service.NoSuchRun as exc:
        return JSONResponse({"detail": str(exc), "code": "not_found"}, 404)


@router.post("/runs/{no}/lines/{line_no}/firm", status_code=201)
def firm(
    no: str,
    line_no: int,
    db: Db,
    ctx: Planner,
    body: FirmBody,
    key: Annotated[str, Header(alias="Idempotency-Key")],
) -> Any:
    try:
        return service.firm(db, user(ctx.user_id), no, line_no, reason=body.reason, key=key, today=business_today())
    except service.Conflict as exc:
        return _conflict(exc)
    except service.NoSuchRun as exc:
        return JSONResponse({"detail": str(exc), "code": "not_found"}, 404)
    except service.MrpError as exc:
        return JSONResponse({"detail": str(exc), "code": "invalid_firm_order"}, 422)


@router.put("/firm-orders/{id}")
def revise_firm(id: int, db: Db, ctx: Planner, body: FirmEdit) -> Any:
    try:
        return service.revise_firm(
            db,
            user(ctx.user_id),
            id,
            revision=body.revision,
            qty=policy.decimal(body.qty, positive=True),
            due_on=body.due_on,
            status=body.status,
            reason=body.reason,
            today=business_today(),
        )
    except service.Conflict as exc:
        return _conflict(exc)
    except service.NoSuchRun as exc:
        return JSONResponse({"detail": str(exc), "code": "not_found"}, 404)
    except (service.MrpError, policy.PolicyError) as exc:
        return JSONResponse({"detail": str(exc), "code": "invalid_firm_order"}, 422)


@router.get("/items/{code}")
def item(code: str, db: Db, ctx: Reader) -> dict[str, Any]:
    """One item: made or bought, its lead time, its smallest lot, and its active bill of materials as a tree."""
    found = service.item_view(db, code)
    if found is None:
        raise HTTPException(404, f"there is no item {code}")
    return found


@router.get("/boms")
def boms(db: Db, ctx: Reader) -> list[dict[str, Any]]:
    """Every bill of materials, newest version first per parent, with how many components it lists."""
    return service.boms(db)
