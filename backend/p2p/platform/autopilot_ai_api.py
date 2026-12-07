"""The internal API for Step 10. Register router and worker modules at integration."""

import json
from collections.abc import Callable, Coroutine
from datetime import date, datetime, time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import (
    advice_cards,
    advice_signals,
    ai_digest,
    ai_feed,
    ai_insights,
    ai_jobs,
    assistant,
    capabilities,
    monitoring,
    recommendations,
)
from p2p.formulas.calendar import IST, business_now
from p2p.platform import audit, permissions, proposals, routing, worker, workflows
from p2p.platform.sod import user
from p2p.requests import reorder_cards

_CODES = {401: "unauthenticated", 403: "forbidden", 404: "not_found", 409: "conflict", 422: "validation"}


class AIRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def wrapped(request: Request) -> Response:
            try:
                return await handle(request)
            except capabilities.AIError as exc:
                status, code, detail = exc.status, exc.code, str(exc)
            except recommendations.RecommendationError as exc:
                status, code, detail = exc.status, _CODES[exc.status], str(exc)
            except permissions.PermissionDenied as exc:
                status, code, detail = 403, "forbidden", str(exc)
            except proposals.ProposalError as exc:
                status, code, detail = 409, "stale", str(exc)
            except RequestValidationError as exc:
                status, code, detail = 422, "validation", str(exc.errors()[0]["msg"])
            except HTTPException as exc:
                status, code, detail = exc.status_code, _CODES.get(exc.status_code, "request_error"), exc.detail
            return JSONResponse({"detail": detail, "code": code}, status_code=status)

        return wrapped


router = APIRouter(prefix="/api/ai", tags=["autopilot-ai"], route_class=AIRoute)
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=200)]
Limit = Annotated[int | None, Query(ge=1)]
Cursor = Annotated[int, Query(ge=0)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UndoBody(Body):
    subject_version: str | int
    reason: str = Field(min_length=1)


class DecisionBody(Body):
    revision: int = Field(ge=1)
    action: Literal["accept", "change", "dismiss"]
    changes: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = None


class AdviceBody(Body):
    kind: (
        Literal["request", "rfq", "contract", "supplier", "stock_item", "invoice", "material_request", "forecast"]
        | None
    ) = None
    ref: str | None = Field(default=None, max_length=240)


class AskBody(Body):
    question: str = Field(min_length=1, max_length=2000)


class ConfirmBody(Body):
    revision: int = Field(ge=1)
    accept: bool


class ForecastBody(Body):
    item_code: str
    location: str
    on: date | None = None


class PlanningBody(Body):
    subject_type: Literal["material_request", "mrp_run"]
    ref: str


class Readiness(Body):
    eval_id: str
    score: str
    target: str
    fixture_ref: str
    owner_id: int
    permission_test_ref: str
    tracing: bool
    switch_off_tested: bool


class EvalResultBody(Body):
    eval_id: str = Field(min_length=1, max_length=200)
    score: str = Field(min_length=1, max_length=50)
    fixture_ref: str = Field(min_length=1, max_length=500)


class PolicyBody(Body):
    enabled: bool
    parameters: dict[str, Any]
    expected_revision: int | None
    effective_from: date
    reason: str = Field(min_length=1)
    evidence: Readiness | None = None


def _mutate(
    db: Session,
    ctx: routing.TenantContext,
    path: str,
    key: str,
    body: Body,
    execute: Callable[[Session, datetime], dict[str, Any]],
    *,
    authorize_replay: Callable[[Session], object] | None = None,
) -> dict[str, Any]:
    payload_hash = workflows.hash_of(body.model_dump(mode="json"))
    params = {"user": ctx.user_id, "path": path, "key": key, "hash": payload_hash}
    if not key.strip():
        raise capabilities.AIError(422, "validation", "An idempotency key is required")
    db.execute(
        text("select pg_advisory_xact_lock(hashtextextended(:token, 0))"),
        {"token": f"ai.mutation:{ctx.user_id}:{path}:{key}"},
    )
    prior = db.execute(
        text("""
        select body_hash, response from ai_mutation_receipt
        where actor_id = :user and path = :path and request_key = :key
    """),
        params,
    ).first()
    if prior:
        if prior.body_hash != payload_hash:
            raise capabilities.AIError(409, "idempotency_conflict", "This key was used with different inputs")
        if authorize_replay:
            authorize_replay(db)
        return dict(prior.response)
    # Keep the receipt atomic with domain services that commit their own Session.
    with Session(bind=db.connection(), join_transaction_mode="create_savepoint") as work:
        response = jsonable_encoder(execute(work, business_now()))
        work.commit()
    db.execute(
        text("""
        insert into ai_mutation_receipt (actor_id, path, request_key, body_hash, response)
        values (:user, :path, :key, :hash, cast(:response as jsonb))
    """),
        {**params, "response": json.dumps(response)},
    )
    audit.record(db, user(ctx.user_id), "ai.mutation.receipt", "ai_api", path, after={"body_hash": payload_hash})
    db.commit()
    return dict(response)


@router.get(
    "/feed", dependencies=[Depends(permissions.require_any(*ai_feed.SUBJECT_READ_PERMISSIONS, *advice_signals.ACTIONS))]
)
def feed(
    db: Db,
    ctx: Ctx,
    case_key: str | None = None,
    capability: str | None = None,
    after_id: Cursor = 0,
    limit: Limit = None,
) -> dict[str, Any]:
    now = business_now()
    size = capabilities.page_limit(db, "feed.read", now.astimezone(IST).date(), limit)
    return ai_feed.page(db, ctx, case_key=case_key, capability=capability, after_id=after_id, limit=size, now=now)


@router.post("/feed/{id}/undo")
def undo(id: int, body: UndoBody, db: Db, ctx: Ctx, key: Key) -> dict[str, Any]:
    if not body.reason.strip():
        raise capabilities.AIError(422, "validation", "Give a reason for undoing the order")
    permissions.need_any(db, ctx.user_id, "po.create")
    return _mutate(
        db,
        ctx,
        f"feed/{id}/undo",
        key,
        body,
        lambda work, now: ai_feed.undo(work, ctx, id, version=str(body.subject_version), reason=body.reason, now=now),
        authorize_replay=lambda work: ai_feed.undo_row(work, ctx, id),
    )


@router.get("/cards/reorder", dependencies=[Depends(permissions.require_any(*reorder_cards.ACTIONS))])
def reorder_recommendations(db: Db, ctx: Ctx) -> dict[str, Any]:
    return {"items": reorder_cards.cards(db, ctx)}


@router.post("/cards/work/refresh")
def work_cards(body: AdviceBody, db: Db, ctx: Ctx) -> dict[str, Any]:
    permissions.need_any(db, ctx.user_id, *advice_signals.ACTIONS)
    if body.ref and not body.kind:
        raise HTTPException(422, "Choose which kind of record to review.")
    return {"items": advice_cards.refresh(db, ctx, business_now(), kind=body.kind, target=body.ref)}


@router.get(
    "/cards/{id}",
    dependencies=[
        Depends(
            permissions.require_any(*ai_feed.SUBJECT_READ_PERMISSIONS, *advice_signals.ACTIONS, "replenishment.run")
        )
    ],
)
def card(id: int, db: Db, ctx: Ctx) -> dict[str, Any]:
    """The decision card and its evidence, scoped to the underlying record."""
    return recommendations.card(db, ctx, id)[0]


def _decide(
    id_: int, body: DecisionBody, db: Session, ctx: routing.TenantContext, key: str, route: str
) -> dict[str, Any]:
    def decide(work: Session, now: datetime) -> dict[str, Any]:
        raw = recommendations.get(work, id_) if route == "cards" else None
        if raw and raw["kind"] == advice_cards.KIND:
            if body.changes:
                raise HTTPException(422, "Choose Act or Dismiss.")
            return advice_cards.decide(work, ctx, id_, action=body.action, revision=body.revision, now=now)
        _, rec, _ = recommendations.card(work, ctx, id_)
        if route == "cards" and rec["kind"] == reorder_cards.KIND:
            if body.changes:
                raise capabilities.AIError(422, "validation", "Create request uses the suggested quantity.")
            return reorder_cards.decide(work, ctx, id_, revision=body.revision, action=body.action, now=now)
        if body.action == "dismiss":
            raise capabilities.AIError(422, "validation", "This decision supports Accept or Change.")
        return recommendations.decide_card(
            work,
            ctx,
            id_,
            revision=body.revision,
            action=body.action,
            changes=body.changes,
            reason=body.reason,
            key=key,
            now=now,
            forecast_only=route == "forecast",
        )

    return _mutate(
        db,
        ctx,
        f"{route}/{id_}/decide",
        key,
        body,
        decide,
        authorize_replay=lambda work: recommendations.card(work, ctx, id_),
    )


@router.post("/cards/{id}/decide")
def decide_card(id: int, body: DecisionBody, db: Db, ctx: Ctx, key: Key) -> dict[str, Any]:
    return _decide(id, body, db, ctx, key, "cards")


@router.post("/assistant/ask")
def ask(body: AskBody, db: Db, ctx: Ctx, key: Key) -> dict[str, Any]:
    def check(work: Session) -> None:
        assistant.check_replay(work, ctx, body.question)

    return _mutate(
        db,
        ctx,
        "assistant/ask",
        key,
        body,
        lambda work, now: assistant.ask_ai(work, ctx, body.question, now=now),
        authorize_replay=check,
    )


@router.post("/assistant/proposals/{id}/confirm")
def confirm(id: int, body: ConfirmBody, db: Db, ctx: Ctx, key: Key) -> dict[str, Any]:
    return _mutate(
        db,
        ctx,
        f"assistant/proposals/{id}/confirm",
        key,
        body,
        lambda work, now: assistant.confirm_ai(work, ctx, id, revision=body.revision, accept=body.accept, now=now),
        authorize_replay=lambda work: assistant.recheck_confirmation_scope(work, ctx, id),
    )


@router.post("/forecast", status_code=201)
def forecast(body: ForecastBody, db: Db, ctx: Ctx, key: Key) -> dict[str, Any]:
    return _mutate(
        db,
        ctx,
        "forecast",
        key,
        body,
        lambda work, now: ai_insights.run_capability(work, "forecast.demand", ctx, body.model_dump(), now=now),
        authorize_replay=lambda work: permissions.need(work, ctx.user_id, "mrp.run", location=body.location),
    )


@router.post("/forecast/{id}/decide")
def decide_forecast(id: int, body: DecisionBody, db: Db, ctx: Ctx, key: Key) -> dict[str, Any]:
    return _decide(id, body, db, ctx, key, "forecast")


@router.post("/planning/explain")
def explain(body: PlanningBody, db: Db, ctx: Ctx, key: Key) -> dict[str, Any]:
    return _mutate(
        db,
        ctx,
        "planning/explain",
        key,
        body,
        lambda work, now: ai_insights.run_capability(work, "planning.explain", ctx, body.model_dump(), now=now),
        authorize_replay=lambda work: _read_subject(work, ctx, body.subject_type, body.ref),
    )


def _read_subject(db: Session, ctx: routing.TenantContext, kind: str, ref: str) -> None:
    if not ai_feed.can_read(db, ctx.user_id, {"type": kind, "ref": ref, "version": None}):
        raise capabilities.AIError(404, "not_found", "Document not found")


@router.get("/price", dependencies=[Depends(permissions.require_any("po.create", "po.approve"))])
def price(
    item_code: str,
    location: str,
    uom: str,
    db: Db,
    ctx: Ctx,
    on: date | None = None,
    proposed_unit_price: str | None = None,
) -> dict[str, Any]:
    return ai_insights.run_capability(
        db,
        "price.intelligence",
        ctx,
        {
            "item_code": item_code,
            "location": location,
            "uom": uom,
            "on": on,
            "proposed_unit_price": proposed_unit_price,
        },
        now=business_now(),
    )


@router.get("/supplier-risk/{code}", dependencies=[Depends(permissions.require("po.create"))])
def supplier_risk(code: str, location: str, db: Db, ctx: Ctx, on: date | None = None) -> dict[str, Any]:
    return ai_insights.run_capability(
        db, "supplier.risk", ctx, {"code": code, "location": location, "on": on}, now=business_now()
    )


@router.get(
    "/monitor",
    dependencies=[
        Depends(permissions.require_any("request.view", "request.approve", "material.manage", "mrp.run", "stock.view"))
    ],
)
def monitor(db: Db, ctx: Ctx, after_id: Cursor = 0, limit: Limit = None) -> dict[str, Any]:
    size = capabilities.page_limit(db, "monitor.stuck", business_now().astimezone(IST).date(), limit)
    return monitoring.page_ai(db, ctx, after_id, size)


@router.get(
    "/digest",
    dependencies=[
        Depends(
            permissions.require_any(
                "request.approve",
                "po.create",
                "po.approve",
                "stock.view",
                "material.manage",
                "invoice.view",
                "payment.propose",
                "payment.approve",
                "mrp.run",
            )
        )
    ],
)
def digest(db: Db, ctx: Ctx, on: date | None = None) -> dict[str, str]:
    return ai_digest.status(db, ctx.user_id, on or business_now().astimezone(IST).date())


@router.get(
    "/spend",
    dependencies=[
        Depends(permissions.require_any("po.create", "payment.propose", "payment.record", "payment.approve"))
    ],
)
def spend(
    db: Db,
    ctx: Ctx,
    start: Annotated[date, Query(alias="from")],
    to: date,
    location: str,
    group: Literal["category", "supplier", "location"],
) -> dict[str, Any]:
    return ai_insights.run_capability(
        db,
        "spend.insights",
        ctx,
        {
            "from": start,
            "to": to,
            "location": location,
            "group": group,
        },
        now=business_now(),
    )


@router.get("/request-suggestions", dependencies=[Depends(permissions.require("po.create"))])
def suggestions(
    db: Db, ctx: Ctx, q: str, location: str, kind: Literal["item", "category", "supplier"]
) -> dict[str, Any]:
    return ai_insights.run_capability(
        db, "request.suggest", ctx, {"q": q, "location": location, "kind": kind}, now=business_now()
    )


@router.get("/setup/capabilities/{key}", dependencies=[Depends(permissions.require("admin.settings"))])
def get_policy(key: str, db: Db) -> dict[str, Any]:
    return capabilities.policy_at(db, key, business_now().astimezone(IST).date())


@router.post("/setup/capabilities/{key}/eval-results")
def record_eval_result(key: str, body: EvalResultBody, db: Db, ctx: Ctx, request_key: Key) -> dict[str, Any]:
    permissions.need(db, ctx.user_id, "admin.settings")
    return _mutate(
        db,
        ctx,
        f"setup/capabilities/{key}/eval-results",
        request_key,
        body,
        lambda work, now: capabilities.record_eval_result(
            work, user(ctx.user_id), key, eval_id=body.eval_id, score=body.score, fixture_ref=body.fixture_ref
        ),
    )


@router.put("/setup/capabilities/{key}")
def put_policy(key: str, body: PolicyBody, db: Db, ctx: Ctx, request_key: Key) -> dict[str, Any]:
    permissions.need(db, ctx.user_id, "admin.settings")
    result = _mutate(
        db,
        ctx,
        f"setup/capabilities/{key}",
        request_key,
        body,
        lambda work, now: capabilities.save_policy(
            work,
            ctx.slug,
            user(ctx.user_id),
            key,
            enabled=body.enabled,
            parameters=body.parameters,
            expected_revision=body.expected_revision,
            effective_from=body.effective_from,
            reason=body.reason,
            evidence=body.evidence.model_dump() if body.evidence else {},
            now=now,
        ),
    )
    if key == "digest.daily" and result["enabled"]:
        ai_jobs.schedule_digest(ctx.slug, body.effective_from, ai_digest._send_at(result["parameters"]))
    if key == "feed.read" and result["enabled"]:
        now = business_now()
        at = max(now, datetime.combine(body.effective_from, time.min, tzinfo=IST))
        worker.enqueue(ctx.slug, ai_jobs.FEED, {}, at, key=f"policy:{result['revision']}")
    return result
