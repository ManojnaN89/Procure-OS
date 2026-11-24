"""The ERP connection and its sync log: what we pull from, what a sync touched and why a row was refused."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from p2p.erp import sync as syncing
from p2p.erp.base import ENTITIES
from p2p.platform import routing
from p2p.platform.permissions import require
from p2p.platform.sod import user

router = APIRouter(prefix="/api/erp", tags=["erp"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Manager = Annotated[routing.TenantContext, Depends(require("erp.manage"))]


def _translate(exc: syncing.ErpError) -> HTTPException:
    message = str(exc)
    if message.startswith("there is no"):
        return HTTPException(404, message)
    return HTTPException(409, message)


@router.get("/connections")
def list_connections(db: Db, ctx: Manager) -> list[dict[str, Any]]:
    """The link the company pulls from. A company set up without the ERP step gets the demo connection here, so the
    screen always has the one it shows; it is made once and audited."""
    syncing.ensure_connection(db, user(ctx.user_id), slug=ctx.slug)
    return syncing.connections(db)


@router.post("/connections/{connection_id}/test")
def test_connection(connection_id: int, db: Db, ctx: Manager) -> dict[str, Any]:
    """Ask the ERP whether it answers; a system that cannot be reached is the answer, not an error."""
    return syncing.test_connection(db, connection_id)


@router.post("/sync")
def sync(db: Db, ctx: Manager, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Pull what the ERP has, when the administrator presses Sync now; all five entities by default."""
    body = payload or {}
    connection_id = body.get("connection_id")
    entities = body.get("entities")
    if entities is not None and not isinstance(entities, list):
        raise HTTPException(422, "entities must be a list of entity names")
    if entities is not None and any(str(e) not in ENTITIES for e in entities):
        raise HTTPException(422, f"entities must be one of {', '.join(ENTITIES)}")
    try:
        return syncing.sync(
            db,
            user(ctx.user_id),
            connection_id=int(connection_id) if connection_id is not None else None,
            entities=[str(e) for e in entities] if entities is not None else None,
        )
    except syncing.ErpError as exc:
        raise _translate(exc) from None


@router.get("/runs")
def list_runs(db: Db, ctx: Manager, connection_id: int | None = None, limit: int = 50) -> list[dict[str, Any]]:
    return syncing.list_runs(db, connection_id=connection_id, limit=limit)


@router.get("/runs/{run_id}")
def run_detail(run_id: int, db: Db, ctx: Manager) -> dict[str, Any]:
    try:
        return syncing.run_detail(db, run_id)
    except syncing.ErpError as exc:
        raise _translate(exc) from None


@router.post("/runs/{run_id}/retry")
def retry(run_id: int, db: Db, ctx: Manager) -> dict[str, Any]:
    """Pull again only what was left out, as a new run."""
    try:
        return syncing.retry(db, user(ctx.user_id), run_id)
    except syncing.ErpError as exc:
        raise _translate(exc) from None


@router.post("/events/plan-change")
def plan_change(payload: dict[str, Any], db: Db, ctx: Manager) -> dict[str, Any]:
    """The demo event "ERP changed the plan": more (or fewer) of one product on its open order."""
    if payload.get("qty_delta") is None:
        raise HTTPException(422, "say how much the plan changed by, in qty_delta")
    try:
        return syncing.plan_change(
            db,
            user(ctx.user_id),
            product_code=str(payload.get("product_code") or ""),
            qty_delta=str(payload["qty_delta"]),
        )
    except syncing.ErpError as exc:
        raise _translate(exc) from None
