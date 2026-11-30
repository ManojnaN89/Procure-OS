"""The ERP connection and its sync log: what we pull from, what a sync touched and why a row was refused.

Also the data-quality surfaces of WP12: which fields the ERP owns and which the platform does, how old each entity is and
the threshold it is judged by, the units the ERP sends beside the ones we keep, the ERP's own keys for our rows, and the
documents posted out to it (one per number and version).
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from p2p.erp import entity_import, external_ref, freshness, jobs, outbound, ownership, uom
from p2p.erp import sync as syncing
from p2p.platform import routing
from p2p.platform.permissions import require
from p2p.platform.sod import user

router = APIRouter(prefix="/api/erp", tags=["erp"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Manager = Annotated[routing.TenantContext, Depends(require("admin.erp"))]


def _translate(exc: syncing.ErpError) -> HTTPException:
    message = str(exc)
    if isinstance(exc, syncing.InvalidSync):
        return HTTPException(422, message)
    if message.startswith("there is no"):
        return HTTPException(404, message)
    return HTTPException(409, message)


class SyncRequest(BaseModel):
    connection_id: int | None = Field(default=None, gt=0, strict=True)
    entities: list[str] | None = None


class ScheduleRequest(BaseModel):
    cadence: str
    local_time: str
    time_zone: str
    expected_revision: int = Field(ge=0, strict=True)
    reason: str


@router.get("/templates")
def templates(db: Db, ctx: Manager) -> list[dict[str, Any]]:
    return entity_import.templates()


@router.get("/connections")
def list_connections(db: Db, ctx: Manager) -> list[dict[str, Any]]:
    return syncing.connections(db)


@router.post("/connections/{connection_id}/test")
def test_connection(connection_id: int, db: Db, ctx: Manager) -> dict[str, Any]:
    try:
        syncing._connection(db, connection_id)
        return syncing.test_connection(db, connection_id)
    except syncing.ErpError as exc:
        raise _translate(exc) from None


@router.get("/connections/{connection_id}/schedule")
def read_schedule(connection_id: int, db: Db, ctx: Manager) -> dict[str, Any]:
    try:
        return jobs.policy(db, connection_id).response()
    except syncing.ErpError as exc:
        raise _translate(exc) from None


@router.put("/connections/{connection_id}/schedule")
def write_schedule(connection_id: int, payload: ScheduleRequest, db: Db, ctx: Manager) -> dict[str, Any]:
    try:
        return jobs.set_schedule(
            db, user(ctx.user_id), connection_id, tenant=ctx.slug, **payload.model_dump()
        ).response()
    except syncing.ErpError as exc:
        raise _translate(exc) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


def _api_run(run: dict[str, Any]) -> dict[str, Any]:
    run = dict(run)
    run["counts"] = run.pop("counts_by_entity")
    return run


@router.post("/sync")
def sync(db: Db, ctx: Manager, payload: SyncRequest | None = None) -> dict[str, Any]:
    body = payload or SyncRequest()
    try:
        return _api_run(
            syncing.sync(
                db, user(ctx.user_id), connection_id=body.connection_id, entities=body.entities, tenant=ctx.slug
            )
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
        return _api_run(syncing.retry(db, user(ctx.user_id), run_id, tenant=ctx.slug))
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


class FreshnessRequest(BaseModel):
    hours: str | int
    reason: str = "the company's own freshness threshold"
    connection_id: int | None = Field(default=None, gt=0, strict=True)
    expected_revision: int | None = Field(default=None, ge=0, strict=True)
    revision: int | None = Field(default=None, ge=0, strict=True)


@router.get("/freshness")
def freshness_state(db: Db, ctx: Manager, connection_id: int | None = None) -> list[dict[str, Any]]:
    try:
        if connection_id is not None:
            syncing._connection(db, connection_id)
        return freshness.listing(db, connection_id=connection_id)
    except syncing.ErpError as exc:
        raise _translate(exc) from None


@router.put("/freshness/{entity}")
def set_freshness(entity: str, payload: FreshnessRequest, db: Db, ctx: Manager) -> list[dict[str, Any]]:
    try:
        if payload.connection_id is not None:
            syncing._connection(db, payload.connection_id)
        expected = payload.expected_revision if payload.expected_revision is not None else payload.revision
        freshness.set_threshold(
            db,
            user(ctx.user_id),
            entity,
            payload.hours,
            reason=payload.reason,
            connection_id=payload.connection_id,
            expected_revision=expected,
            tenant=ctx.slug,
        )
        return freshness.listing(db, connection_id=payload.connection_id)
    except syncing.ErpError as exc:
        raise _translate(exc) from None
    except freshness.FreshnessError as exc:
        raise HTTPException(409 if str(exc) == "freshness revision changed" else 422, str(exc)) from None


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
            tenant=ctx.slug,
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
