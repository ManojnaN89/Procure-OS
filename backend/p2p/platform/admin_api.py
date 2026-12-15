"""Admin API: run viewer, model calls, rule evaluations, audit search, proposals, rules and users.

Every route needs a login and a permission. Read-only views need audit.view; rules need admin.rules; users need
admin.users. Proposals are decided by anyone who has the permission the proposal asks for. A new login is never an
Admin, and a role or a limit applies at once and is logged (D60), as on the setup screen.
"""

from datetime import date, datetime
from types import SimpleNamespace
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import advice_cards, advice_signals
from p2p.formulas.calendar import business_now, business_today
from p2p.formulas.words import job_name
from p2p.masters import suppliers
from p2p.platform import permissions, proposals, routing, setting_changes, setup_api, tenants, users
from p2p.platform.api_types import Money
from p2p.platform.permissions import require
from p2p.platform.rows import rows as _rows
from p2p.platform.sod import Actor
from p2p.platform.sod import user as user_actor
from p2p.rules import engine as rules

router = APIRouter(prefix="/api/admin", tags=["admin"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
Rows = list[dict[str, Any]]


# ---- run viewer, model calls, rule evaluations, audit ----------------------------------------


@router.get("/agent-runs", dependencies=[Depends(require("audit.view"))])
def agent_runs(
    db: Db,
    limit: int = 50,
    capability: str | None = None,
    user_id: int | None = None,
    status: str | None = None,
    workflow_id: int | None = None,
) -> Rows:
    return _rows(
        db,
        "select id, thread_id, agent, capability, started_by, user_id, via, workflow_id, status, input, result, "
        "waiting_for, started_at, finished_at from agent_run where (cast(:c as text) is null or capability = :c) "
        "and (cast(:u as int) is null or user_id = :u) and (cast(:s as text) is null or status = :s) "
        "and (cast(:w as int) is null or workflow_id = :w) order by id desc limit :n",
        n=min(limit, 200),
        c=capability,
        u=user_id,
        s=status,
        w=workflow_id,
    )


CALL_COLUMNS = (
    "id, at, step, provider, model, prompt_version, tokens_in, tokens_out, cost_usd, ms, attempts, outcome, error, "
    "run_id, capability, user_id, workflow_id, entity, entity_id"
)


@router.get("/agent-runs/{run_id}", dependencies=[Depends(require("audit.view"))])
def agent_run(run_id: int, db: Db) -> dict[str, Any]:
    run = _rows(db, "select * from agent_run where id = :i", i=run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    steps = _rows(db, "select id, at, kind, name, detail from agent_step where run_id = :i order by id", i=run_id)
    calls = _rows(  # tool rows are linked by time and the agent that wrote them (audit_event is insert only)
        db,
        "select * from audit_event where entity = 'tool' and at >= :s and (cast(:f as timestamptz) is null or at <= :f) "
        "and actor_id = :a order by id",
        s=run[0]["started_at"],
        f=run[0]["finished_at"],
        a=run[0]["agent"],
    )
    model_calls = _rows(db, f"select {CALL_COLUMNS} from model_call where run_id = :i order by id", i=run_id)  # noqa: S608
    recs = _rows(
        db,
        "select id, kind, business_key, summary, status, proposal_id from recommendation where run_id = :i",
        i=run_id,
    )
    return {"run": run[0], "steps": steps, "tool_audit": calls, "model_calls": model_calls, "recommendations": recs}


@router.get("/model-calls", dependencies=[Depends(require("audit.view"))])
def model_calls(
    db: Db,
    step: str | None = None,
    limit: int = 100,
    run_id: int | None = None,
    capability: str | None = None,
    month: str | None = None,
) -> dict[str, Any]:
    where = (
        "where (cast(:s as text) is null or step = :s) and (cast(:r as int) is null or run_id = :r) "
        "and (cast(:c as text) is null or capability = :c) and (cast(:m as text) is null or to_char(at at time zone 'UTC', "
        "'YYYY-MM') = :m)"
    )
    params: dict[str, Any] = {"s": step, "r": run_id, "c": capability, "m": month}
    calls = _rows(
        db,
        f"select {CALL_COLUMNS} from model_call {where} order by id desc limit :n",  # noqa: S608 - fixed text
        n=min(limit, 500),
        **params,
    )
    totals = _rows(
        db,
        f"select count(*) as calls, coalesce(sum(tokens_in), 0) as tokens_in, coalesce(sum(tokens_out), 0) as tokens_out, "  # noqa: S608
        f"coalesce(sum(cost_usd), 0) as cost_usd from model_call {where}",
        **params,
    )[0]
    return {"calls": calls, "totals": totals}


@router.get("/rule-evaluations", dependencies=[Depends(require("audit.view"))])
def rule_evaluations(db: Db, key: str | None = None, limit: int = 100) -> Rows:
    where = "where key = :k" if key else ""
    return _rows(
        db,
        f"select id, at, key, version, input, output, actor, case_ref from rule_evaluation {where} "  # noqa: S608
        "order by id desc limit :n",
        n=min(limit, 500),
        **({"k": key} if key else {}),
    )


@router.get("/rule-evaluations/{evaluation_id}", dependencies=[Depends(require("audit.view"))])
def rule_evaluation(evaluation_id: int, db: Db) -> dict[str, Any]:
    """One evaluation with the trace of which rule row matched, for explaining a decision."""
    rows = _rows(db, "select * from rule_evaluation where id = :i", i=evaluation_id)
    if not rows:
        raise HTTPException(404, "Evaluation not found")
    return rows[0]


@router.get("/audit", dependencies=[Depends(require("audit.view"))])
def audit_search(
    db: Db,
    entity: str | None = None,
    entity_id: str | None = None,
    action: str | None = None,
    actor_id: str | None = None,
    since: datetime | None = None,
    limit: int = 100,
) -> Rows:
    clauses: list[str] = ["action not like 'demo.%'"]  # demo-setup rows are not part of a company's own history
    params: dict[str, Any] = {"n": min(limit, 500)}
    for column, value in (("entity", entity), ("entity_id", entity_id), ("action", action), ("actor_id", actor_id)):
        if value:
            clauses.append(f"{column} = :{column}")
            params[column] = value
    if since:
        clauses.append("at >= :since")
        params["since"] = since
    where = ("where " + " and ".join(clauses)) if clauses else ""
    return _rows(
        db,
        "select event.*, coalesce(profile.display_name, person.name) as actor_name "  # noqa: S608
        "from (select id, at, actor_type, actor_id, action, entity, entity_id, before, after, reason, rule_version, model, "
        f"prompt_version from audit_event {where} order by id desc limit :n) event "
        "left join user_profile profile on event.actor_type = 'user' "
        "and profile.user_id::text = replace(event.actor_id, 'user:', '') "
        "left join org_user person on event.actor_type = 'user' and person.code = event.actor_id "
        "order by event.id desc",
        **params,
    )


@router.get("/background-jobs", dependencies=[Depends(require("audit.view"))])
def background_jobs(db: Db, ctx: Ctx) -> dict[str, Any]:
    """Activity and scheduled runs for this company, without job payloads or raw errors."""
    params = {"tenant": ctx.slug, "today": business_today()}
    with tenants.control_engine().connect() as control:
        counts = (
            control.execute(
                text("""
                select count(*) filter (where (finished_at at time zone 'Asia/Kolkata')::date = :today) as ran_today,
                       count(*) filter (where status = 'failed') as failed,
                       count(*) filter (where status = 'queued') as waiting,
                       max(locked_at) filter (where status = 'running') as running_job_heartbeat,
                       max(finished_at) as last_job_run
                from job where tenant_slug = :tenant
            """),
                params,
            )
            .mappings()
            .one()
        )
        schedule = (
            control.execute(
                text("""
                with last_run as (
                    select distinct on (kind) kind, status, finished_at
                    from job where tenant_slug = :tenant and finished_at is not null
                    order by kind, finished_at desc, id desc
                ), next_run as (
                    select kind, min(run_at) as run_at from job
                    where tenant_slug = :tenant and status = 'queued' group by kind
                )
                select kind, last_run.finished_at as last_run, last_run.status, next_run.run_at as next_run
                from last_run full join next_run using (kind) order by kind
            """),
                params,
            )
            .mappings()
            .all()
        )
    sent = db.execute(
        text("""
            select count(*) from audit_event where action = 'email.send'
            and (at at time zone 'Asia/Kolkata')::date = :today
        """),
        {"today": params["today"]},
    ).scalar_one()
    return {
        **counts,
        "emails_sent_today": sent,
        "schedule": [{**row, "name": job_name(row["kind"])} for row in schedule],
    }


@router.get("/work-recommendation-history", dependencies=[Depends(permissions.require_any(*advice_signals.ACTIONS))])
def work_recommendation_history(db: Db, ctx: Ctx) -> Rows:
    """The viewer's decisions, with evidence shown only while the current signal can still be read."""
    now = business_now()
    records = _rows(
        db,
        "select id, summary, status, evidence, engine_figures, decided_at from recommendation "
        "where kind = :kind and engine_figures->>'owner_id' = :owner and status in ('accepted', 'rejected') "
        "order by id desc limit 100",
        kind=advice_cards.KIND,
        owner=str(ctx.user_id),
    )
    history = []
    for rec in records:
        card = advice_cards.card(rec)
        if not advice_cards.can_read(db, ctx, rec, now):
            card = {**card, "advice": "", "facts": [], "href": None, "subject": {"type": None}}
        history.append({**card, "decided_at": rec["decided_at"]})
    return history


# ---- proposals -------------------------------------------------------------------------------


class Decision(BaseModel):
    note: str | None = None
    edited_payload: dict[str, Any] | None = None
    reason: str | None = None


@router.get("/proposals")
def list_proposals(db: Db, ctx: Ctx, status: str = "pending", proposal_id: int | None = None) -> Rows:
    """Proposals the caller is allowed to decide: the permission, their limit, not their own, the action's own check."""
    waiting = status == "pending"
    mine = _rows(
        db,
        "select id, action, summary, payload, proposed_by_type, proposed_by_id, proposed_for, risk, required_permission, "
        "document, value, status, created_at, expires_at, decision_note from proposal p where status = :s "
        "and (cast(:id as bigint) is null or p.id = :id) "
        "and exists (select 1 from user_role ur join role_permission rp on rp.role = ur.role "
        "where ur.user_id = :user_id and rp.action = p.required_permission) order by id desc limit :n",
        s=status,
        id=proposal_id,
        user_id=ctx.user_id,
        n=10000 if waiting else 200,
    )
    if waiting:  # the same checks approving makes, so the list never shows what the decide route would refuse
        mine = [r for r in mine if proposals.may_decide(db, SimpleNamespace(**r), ctx.user_id)][:200]
    for r in mine:
        r.pop("proposed_for")
        # a bank account is never listed in full: only its last four digits (F1)
        if isinstance(r.get("payload"), dict) and r["payload"].get("account_no"):
            r["payload"] = {**r["payload"], "account_no": suppliers.mask(str(r["payload"]["account_no"]))}
    return mine


def _known(db: Session, proposal_id: int) -> None:
    """A proposal of this company, else 404 (another company's id is simply not here)."""
    if db.execute(text("select 1 from proposal where id = :i"), {"i": proposal_id}).first() is None:
        raise HTTPException(404, "Not found")
    action = db.execute(text("select action from proposal where id = :i"), {"i": proposal_id}).scalar()
    if action == "payment_run.approve":
        raise HTTPException(409, "a payment run is decided on its page, with a one-time code")


@router.post("/proposals/{proposal_id}/approve")
def approve_proposal(proposal_id: int, body: Decision, db: Db, ctx: Ctx) -> dict[str, Any]:
    _known(db, proposal_id)
    if body.edited_payload and "*" in str(body.edited_payload.get("account_no", "")):
        raise HTTPException(422, "bank details are not changed here: ask for a bank change on the supplier's page")
    try:
        ref = proposals.approve(db, proposal_id, ctx.user_id, edited_payload=body.edited_payload, note=body.note)
    except permissions.PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from None
    except proposals.ProposalError as exc:
        raise HTTPException(409, str(exc)) from None
    ran = db.execute(text("select execution, result from proposal where id = :i"), {"i": ref.id}).one()
    return {"id": ref.id, "status": ref.status, "execution": ran[0], "result": ran[1]}  # did it run, and what it did


@router.post("/proposals/{proposal_id}/retry")
def retry_proposal(proposal_id: int, body: Decision, db: Db, ctx: Ctx) -> dict[str, Any]:
    """Run an approved proposal's failed action again (a person allowed to approve it; logged)."""
    _known(db, proposal_id)
    try:
        ref = proposals.retry(db, proposal_id, ctx.user_id, note=body.note)
    except permissions.PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from None
    except proposals.ProposalError as exc:
        raise HTTPException(409, str(exc)) from None
    ran = db.execute(text("select execution, result from proposal where id = :i"), {"i": ref.id}).one()
    return {"id": ref.id, "status": ref.status, "execution": ran[0], "result": ran[1]}


@router.post("/proposals/{proposal_id}/reject")
def reject_proposal(proposal_id: int, body: Decision, db: Db, ctx: Ctx) -> dict[str, Any]:
    _known(db, proposal_id)
    try:
        proposals.reject(db, proposal_id, ctx.user_id, body.reason or "")
    except permissions.PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from None
    except proposals.ProposalError as exc:
        raise HTTPException(409, str(exc)) from None
    return {"id": proposal_id, "status": "rejected"}


# ---- decision tables -------------------------------------------------------------------------


class RuleBody(BaseModel):
    jdm: dict[str, Any]
    note: str | None = None


class PublishedRuleBody(BaseModel):
    jdm: dict[str, Any]
    base_version: int
    base_jdm: dict[str, Any]
    effective_from: date
    reason: str


@router.get("/rules", dependencies=[Depends(require("admin.rules"))])
def list_rules(db: Db) -> Rows:
    return _rows(
        db,
        "select key, max(version) filter (where status = 'published') as published_version, "
        "max(version) filter (where status = 'draft') as draft_version from rule_table group by key order by key",
    )


@router.get("/rules/{key}", dependencies=[Depends(require("admin.rules"))])
def get_rule(key: str, db: Db) -> Rows:
    rows = _rows(
        db,
        "select r.version, r.status, r.jdm, r.note, r.created_by, r.created_at, r.published_at, p.display_name as name "
        "from rule_table r left join user_profile p on r.created_by = 'user:' || p.user_id::text "
        "where r.key = :k order by r.version desc",
        k=key,
    )
    if not rows:
        raise HTTPException(404, "No such rule table")
    return rows


@router.put("/rules/{key}/draft")
def save_rule_draft(
    key: str, body: RuleBody, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("admin.rules"))]
) -> dict[str, int]:
    try:
        return {"version": rules.save_draft(db, key, body.jdm, user_actor(ctx.user_id), body.note)}
    except rules.RuleError as exc:
        raise HTTPException(422, str(exc)) from None


@router.post("/rules/{key}/publish")
def publish_rule(
    key: str,
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("admin.rules"))],
    reason: str | None = None,
    change: PublishedRuleBody | None = None,
) -> dict[str, int]:
    if change is not None:
        return _publish_rule_change(db, ctx, key, change)
    try:
        return {"version": rules.publish(db, key, user_actor(ctx.user_id), reason)}
    except rules.RuleError as exc:
        raise HTTPException(409, str(exc)) from None


def _publish_rule_change(
    db: Session, ctx: routing.TenantContext, key: str, change: PublishedRuleBody
) -> dict[str, int]:
    reason = setup_api.need_reason(change.reason)
    if change.effective_from != business_today():
        raise HTTPException(422, "Decision tables can start on the current business date.")
    rules.lock_table(db, key)
    versions = get_rule(key, db)
    live = next((v for v in versions if v["status"] == "published"), None)
    start = next((v for v in versions if v["status"] == "draft"), live)
    if start is None or start["version"] != change.base_version or start["jdm"] != change.base_jdm:
        raise HTTPException(409, "The decision table changed. Reopen it and try again.")
    actor = user_actor(ctx.user_id)
    try:
        rules.save_draft(db, key, change.jdm, actor, reason, commit=False)
        version = rules.publish(db, key, actor, reason, commit=False)
    except rules.RuleError as exc:
        raise HTTPException(422, str(exc)) from None
    change_id = setting_changes.history(
        db, actor, "rule_table", key, {"version": live["version"]} if live else None,
        {"version": version, "effective_from": change.effective_from.isoformat()}, reason,
    )  # fmt: skip
    db.commit()
    setting_changes.outbox_send(db, ctx.slug, [change_id])
    return {"version": version}


# ---- users and roles -------------------------------------------------------------------------


class NewUser(BaseModel):
    email: str
    password: str
    display_name: str
    role: str = "Requester"


class NewRole(BaseModel):
    role: str
    location: str | None = None
    department: str | None = None
    reason: str | None = None


class NewLimit(BaseModel):
    document: str
    max_value: Money
    category: str | None = None
    location: str | None = None
    reason: str | None = None


REASON = "Users and roles page"  # what a change from that page says when no reason is given


@router.get("/users", dependencies=[Depends(require("admin.users"))])
def list_users(db: Db) -> Rows:
    return _rows(
        db,
        "select p.user_id, p.display_name, p.role as primary_role, "
        "coalesce(json_agg(json_build_object('role', r.role, 'location', r.scope_location, 'department', r.scope_department)) "
        "filter (where r.id is not null), '[]') as roles from user_profile p left join user_role r on r.user_id = p.user_id "
        "group by p.user_id, p.display_name, p.role order by p.user_id",
    )


def _admin_actor(ctx: routing.TenantContext) -> Actor:
    return user_actor(ctx.user_id)


@router.post("/users", status_code=201)
def create_user(
    body: NewUser, ctx: Annotated[routing.TenantContext, Depends(require("admin.users"))]
) -> dict[str, int]:
    if body.role == "Admin":
        raise HTTPException(403, setup_api.ADMIN_NEEDS_A_SECOND)
    try:
        uid = users.create_user(
            ctx.slug, body.email, body.password, body.display_name, body.role, actor=_admin_actor(ctx)
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"user_id": uid}


@router.post("/users/{user_id}/roles")
def grant_role(
    user_id: int, body: NewRole, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("admin.users"))]
) -> dict[str, Any]:
    """Applied at once and logged, as on the setup screen (D60)."""
    grant = setup_api.RoleGrant(**{**body.model_dump(), "reason": body.reason or REASON})
    return setup_api.give_role(user_id, grant, db, ctx)


@router.post("/users/{user_id}/limits")
def set_limit(
    user_id: int, body: NewLimit, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("admin.users"))]
) -> dict[str, Any]:
    """Applied at once and logged, as on the setup screen (D60)."""
    limit = setup_api.LimitBody(**{**body.model_dump(), "reason": body.reason or REASON})
    return setup_api.put_limit(user_id, limit, db, ctx)
