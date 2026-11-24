"""MRP: run the plan through the bills of materials, show the explosion, release the buy lines to the store check.

Routes only call the service (`mrp/service.py`), which writes and audits. Quantities and money leave as strings.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from p2p.mrp import service
from p2p.platform import routing
from p2p.platform.permissions import require
from p2p.platform.sod import user

router = APIRouter(prefix="/api/mrp", tags=["mrp"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Runner = Annotated[routing.TenantContext, Depends(require("mrp.run"))]
Releaser = Annotated[routing.TenantContext, Depends(require("mrp.release"))]
Reader = Annotated[routing.TenantContext, Depends(require("master.view"))]


@router.post("/run")
def run_mrp(db: Db, ctx: Runner, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run MRP now: the whole open plan, or the one production order named in `plan`. Supersedes the run before it."""
    plan = (payload or {}).get("plan")
    try:
        return service.run(db, user(ctx.user_id), plan=str(plan) if plan else None)
    except service.MrpError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/runs")
def runs(db: Db, ctx: Runner) -> list[dict[str, Any]]:
    """The runs, newest first: what each covered, its lines, how many are short, and whether it was released."""
    return service.runs(db)


@router.get("/runs/{no}")
def run_detail(no: str, db: Db, ctx: Runner) -> dict[str, Any]:
    """One run: the parameters it used, every line's figures, and the explosion as a tree."""
    try:
        return service.run_detail(db, no)
    except service.NoSuchRun as exc:
        raise HTTPException(404, str(exc)) from None


@router.post("/runs/{no}/release")
def release(no: str, db: Db, ctx: Releaser) -> dict[str, Any]:
    """Release the buy lines to the store check (one open requirement each, basis net) and show the make lines."""
    try:
        return service.release(db, no, user(ctx.user_id))
    except service.NoSuchRun as exc:
        raise HTTPException(404, str(exc)) from None
    except service.MrpError as exc:
        raise HTTPException(422, str(exc)) from None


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
