"""The ERP connection and its sync log: what we pull from, what a sync touched and why a row was refused.

Also the data-quality surfaces of WP12: which fields the ERP owns and which the platform does, how old each entity is and
the threshold it is judged by, the units the ERP sends beside the ones we keep, the ERP's own keys for our rows, and the
documents posted out to it (one per number and version).
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from p2p.erp import external_ref, freshness, outbound, ownership, uom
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
    """Pull each entity with a refused row again in full, not just the row, as a new run."""
    try:
        return syncing.retry(db, user(ctx.user_id), run_id)
    except syncing.ErpError as exc:
        raise _translate(exc) from None


@router.post("/events/plan-change")
def plan_change(payload: dict[str, Any], db: Db, ctx: Manager) -> dict[str, Any]:
    """The demo event "ERP changed the plan": more (or fewer) of one product on its open order. No product named:
    the first open order is used."""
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


# ---- how old the ERP's data is (WP12 12.3) ----------------------------------------------------------------------


@router.get("/freshness")
def freshness_state(db: Db, ctx: Manager) -> list[dict[str, Any]]:
    """Each entity the ERP sends: when it last came, how old it is and the threshold this company judges it by."""
    return freshness.listing(db)


@router.put("/freshness/{entity}")
def set_freshness(entity: str, payload: dict[str, Any], db: Db, ctx: Manager) -> list[dict[str, Any]]:
    """The company's own threshold for one entity, in hours."""
    if payload.get("hours") is None:
        raise HTTPException(422, "say how many hours the entity may go without an ERP sync, in hours")
    try:
        freshness.set_threshold(
            db,
            user(ctx.user_id),
            entity,
            payload["hours"],
            reason=str(payload.get("reason") or "the company's own freshness threshold"),
        )
    except freshness.FreshnessError as exc:
        raise HTTPException(422, str(exc)) from None
    return freshness.listing(db)


# ---- who owns a field (WP12 12.2) -------------------------------------------------------------------------------


@router.get("/ownership")
def ownership_matrix(db: Db, ctx: Manager, entity: str | None = None) -> list[dict[str, Any]]:
    """Who writes each field: the ERP or the platform."""
    return [{"entity": r.entity, "field": r.field, "owner": r.owner} for r in ownership.matrix(db, entity)]


@router.put("/ownership/{entity}/{field}")
def set_ownership(entity: str, field: str, payload: dict[str, Any], db: Db, ctx: Manager) -> dict[str, Any]:
    """Give one field to the ERP or to the platform, audited with the reason."""
    try:
        ownership.set_owner(
            db,
            user(ctx.user_id),
            entity,
            field,
            str(payload.get("owner") or ""),
            reason=str(payload.get("reason") or "the ownership matrix changed"),
        )
    except ownership.OwnershipError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"entity": entity, "field": field, "owner": ownership.owner_of(db, entity, field)}


# ---- the units the ERP sends (WP12 12.4) ------------------------------------------------------------------------


@router.get("/uom")
def uom_conversions(db: Db, ctx: Manager, item: str | None = None) -> list[dict[str, Any]]:
    return uom.conversions(db, item)


@router.post("/uom")
def add_uom(payload: dict[str, Any], db: Db, ctx: Manager) -> dict[str, Any]:
    """Record how many of our unit one of the ERP's makes, so its rows convert instead of being refused."""
    try:
        made = uom.add(
            db,
            user(ctx.user_id),
            str(payload.get("item_code") or ""),
            str(payload.get("from_uom") or ""),
            str(payload.get("to_uom") or ""),
            payload.get("factor"),
            note=payload.get("note"),
        )
    except uom.UomError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"id": made, "item_code": payload.get("item_code"), "factor": str(payload.get("factor"))}


# ---- the ERP's own keys for our rows (WP12 12.1) ----------------------------------------------------------------


@router.get("/external-refs")
def external_refs(db: Db, ctx: Manager, entity: str | None = None, system: str | None = None) -> list[dict[str, Any]]:
    return external_ref.listing(db, entity, system)


# ---- documents posted out to the ERP (WP12 12.5) ----------------------------------------------------------------


@router.get("/postings")
def postings(db: Db, ctx: Manager, status: str | None = None, document_no: str | None = None) -> list[dict[str, Any]]:
    return outbound.listing(db, status=status, document_no=document_no)


@router.get("/postings/{posting_id}")
def posting_detail(posting_id: int, db: Db, ctx: Manager) -> dict[str, Any]:
    try:
        return outbound.detail(db, posting_id)
    except outbound.PostingError as exc:
        raise HTTPException(404, str(exc)) from None


@router.post("/postings")
def post_document(payload: dict[str, Any], db: Db, ctx: Manager) -> dict[str, Any]:
    """Post one version of an order to the ERP; posting it again returns the same posting, never a second document."""
    if not str(payload.get("document_no") or "").strip():
        raise HTTPException(422, "say which order is posted, in document_no")
    try:
        return outbound.submit(
            db,
            user(ctx.user_id),
            str(payload["document_no"]),
            version=int(payload["version"]) if payload.get("version") is not None else None,
            tenant=ctx.slug,
        )
    except outbound.PostingError as exc:
        raise HTTPException(409, str(exc)) from None


@router.post("/postings/{posting_id}/attempt")
def retry_posting(posting_id: int, db: Db, ctx: Manager) -> dict[str, Any]:
    """Try a waiting posting again now (a person's nudge on the ERP screen)."""
    try:
        return outbound.attempt(db, user(ctx.user_id), posting_id, tenant=ctx.slug)
    except outbound.PostingError as exc:
        raise HTTPException(409, str(exc)) from None


@router.post("/postings/run-due")
def run_due_postings(db: Db, ctx: Manager) -> list[dict[str, Any]]:
    """Try every posting whose wait has passed: the same sweep the job makes, on a person's word."""
    return outbound.run_due(db, user(ctx.user_id), tenant=ctx.slug)
