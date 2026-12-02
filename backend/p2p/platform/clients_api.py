"""Platform client provisioning, and tenant-scoped people onboarding."""

import csv
import json
import logging
import secrets
from datetime import timedelta
from threading import Lock
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from p2p.config import get_settings
from p2p.formulas.calendar import business_now
from p2p.formulas.gstin import is_valid_gstin, state_of_gstin
from p2p.platform import (
    audit,
    auth,
    company_state,
    cutover,
    dev_switch,
    invites,
    link_pages,
    ratelimit,
    reference,
    routing,
    tenants,
    users,
)
from p2p.platform.company_api import cutover_blockers
from p2p.platform.permissions import require
from p2p.platform.sod import Actor, user

router = APIRouter()
log = logging.getLogger(__name__)
PLATFORM = Actor("service", "superadmin")
CUTOVER_ACTION = "client.cutover"
CUTOVER_RETRY_AFTER = timedelta(minutes=2)
_client_rate_lock = Lock()
PeopleAdmin = Annotated[routing.TenantContext, Depends(require("admin.users"))]
Db = Annotated[Session, Depends(routing.tenant_session)]


def _platform_admin(claims: dev_switch.SuperAdmin) -> None:
    if claims.get("kind") != dev_switch.SUPERADMIN or claims.get("sub") != dev_switch.SUPERADMIN:
        raise HTTPException(403, "Sign in as the platform super admin to manage clients.")


# The route permission sweep reads the permission named by this custom, control-only guard.
_platform_admin.permissions = ("platform.clients",)  # type: ignore[attr-defined]
PlatformAdmin = Depends(_platform_admin)


def _limit_provisioning() -> None:
    key, window = "client-provisioning", 60
    with _client_rate_lock:
        if ratelimit.count(key, window) >= 5:
            raise HTTPException(
                429,
                "Too many client setup requests. Try again shortly.",
                headers={"Retry-After": str(ratelimit.retry_after(key, window))},
            )
        ratelimit.add(key)


class ClientIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    slug: str = Field(min_length=2, max_length=31)
    gstin: str = Field(min_length=15, max_length=15)
    state_code: str = Field(pattern=r"^[0-9]{2}$")
    admin_name: str = Field(min_length=1, max_length=200)
    admin_email: str = Field(min_length=1, max_length=254)


def _states() -> dict[str, str]:
    with (reference.reference_dir() / "gst_state_codes.csv").open(encoding="utf-8-sig", newline="") as handle:
        return {row["code"]: row["name"] for row in csv.DictReader(handle)}


def _stage(slug: str, stage: str, *, tenant_id: int | None = None) -> None:
    with tenants.control_session() as control:
        control.execute(
            text(
                "update client_onboarding set stage = :stage, tenant_id = coalesce(:t, tenant_id), updated_at = :now "
                "where slug = :s"
            ),
            {"s": slug, "stage": stage, "t": tenant_id, "now": business_now()},
        )
        audit.record(control, PLATFORM, f"client.{stage}", "tenant", slug, after={"stage": stage})
        control.commit()


def _provisioned_tenant_id(slug: str) -> int | None:
    with tenants.control_session() as control:
        return control.execute(text("select id from tenant where slug = :s"), {"s": slug}).scalar_one_or_none()


def _queue_client(body: ClientIn) -> None:
    if not tenants.SLUG.fullmatch(body.slug):
        raise HTTPException(422, "Use 2 to 31 lowercase letters, digits or underscores, starting with a letter.")
    body.gstin = body.gstin.upper()
    if not is_valid_gstin(body.gstin):
        raise HTTPException(422, "Enter a valid GSTIN, including its check character.")
    if body.state_code not in _states() or state_of_gstin(body.gstin) != body.state_code:
        raise HTTPException(422, "Select the state registered on the GSTIN.")
    try:
        body.admin_email = users.normalise_email(body.admin_email)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    data = body.model_dump()
    with tenants.control_session() as control:
        control.execute(text("select pg_advisory_xact_lock(hashtextextended(:s, 1))"), {"s": body.slug})
        existing = control.execute(
            text("select request from client_onboarding where slug = :s"), {"s": body.slug}
        ).scalar_one_or_none()
        if existing is not None:
            if existing != data:
                raise HTTPException(409, "That short code is already in use.")
            return
        if control.execute(text("select 1 from tenant where slug = :s"), {"s": body.slug}).first():
            raise HTTPException(409, "That short code is already in use.")
        if control.execute(text("select 1 from app_user where email = :e"), {"e": body.admin_email}).first():
            raise HTTPException(409, "That administrator email is unavailable. Use a different address.")
        control.execute(
            text("insert into client_onboarding (slug, request, stage) values (:s, cast(:r as jsonb), 'queued')"),
            {"s": body.slug, "r": json.dumps(data)},
        )
        audit.record(control, PLATFORM, "client.queued", "tenant", body.slug, after={"name": body.name})
        control.commit()


def _prepare_company(db: Session, body: ClientIn) -> None:
    if db.execute(
        text("select 1 from audit_event where action = 'client.create' and entity_id = :s"), {"s": body.slug}
    ).first():
        return
    db.execute(
        text(
            "insert into gst_registration (gstin, state_code, is_default) values (:gst, :state, true) "
            "on conflict (gstin) do nothing"
        ),
        {"gst": body.gstin, "state": body.state_code},
    )
    audit.record(
        db,
        PLATFORM,
        "client.create",
        "tenant",
        body.slug,
        after={"name": body.name, "gstin": body.gstin, "state_code": body.state_code, "state": "setup"},
    )
    db.commit()


def _create_database(body: ClientIn) -> None:
    if _provisioned_tenant_id(body.slug) is not None:
        raise ValueError("Short code already in use")
    _stage(body.slug, "creating_database")
    result = tenants.create_tenant(body.slug, body.name, load_reference=False)
    tid = _provisioned_tenant_id(body.slug)
    if tid is None:
        raise RuntimeError("Tenant registration failed")
    _stage(body.slug, "loading_reference" if result.ok else "retry_database", tenant_id=tid)
    if not result.ok:
        raise ValueError("Tenant migration failed")
    _load_reference(body.slug)


def _load_reference(slug: str) -> None:
    with Session(routing.engine_for(slug)) as db:
        reference.load_reference(db)
        tenants._schedule_ai_jobs(db, slug)
    _stage(slug, "database_ready")


def _finish_client(body: ClientIn) -> None:
    with Session(routing.engine_for(body.slug)) as db:
        _prepare_company(db, body)
    uid = users.user_id_by_email(body.slug, body.admin_email)
    if uid is None:
        uid = users.create_invited_user(body.slug, body.admin_email, body.admin_name, "Admin", actor=audit.SYSTEM)
    else:
        users.finish_first_admin(body.slug, uid, body.admin_name, PLATFORM)
    invites.send(body.slug, uid, PLATFORM)
    _stage(body.slug, "ready")


def _client_job(slug: str) -> None:
    """The API's background task can be retried using the same reservation and tenant."""
    with tenants.control_engine().begin() as gate:
        if not gate.execute(
            text("select pg_try_advisory_xact_lock(hashtextextended(:s, 2))"), {"s": slug}
        ).scalar_one():
            return
        row = gate.execute(
            text("select request, stage, tenant_id from client_onboarding where slug = :s"), {"s": slug}
        ).first()
        if not row or row.stage == "ready":
            return
        try:
            body = ClientIn.model_validate(row.request)
            if row.tenant_id is None:
                _create_database(body)
            elif row.stage in {"retry_database", "loading_reference"}:
                if not tenants.migrate_tenant(slug, start_ai_jobs=False).ok:
                    raise ValueError("Tenant migration failed")
                _load_reference(slug)
            _stage(slug, "inviting_administrator")
            _finish_client(body)
        except Exception as exc:  # noqa: BLE001 - a failed job exposes its stage without SQL or secrets
            log.warning("client provisioning for %s stopped (%s)", slug, type(exc).__name__)
            stage = gate.execute(text("select stage from client_onboarding where slug = :s"), {"s": slug}).scalar_one()
            if stage != "retry_database":
                _stage(slug, "retry_database" if stage == "loading_reference" else "failed")


def _client_rows() -> list[dict[str, Any]]:
    with tenants.control_session() as control:
        rows = (
            control.execute(
                text("""
            select coalesce(t.slug, o.slug) as slug, coalesce(t.name, o.request->>'name') as name,
                t.created_at, coalesce(t.state, 'setup') as state, o.stage, o.updated_at,
                o.request->>'admin_name' as admin, o.request->>'admin_email' as admin_email,
                (select count(*) from app_user u where u.tenant_id = t.id and u.provisioned_at is not null) as people_count,
                t.id is not null as has_tenant, t.active,
                c.after->>'status' as cutover_status, c.after->>'error' as cutover_error,
                c.reason as cutover_reason, c.at as cutover_at
            from tenant t full join client_onboarding o on o.slug = t.slug
            left join lateral (
                select after, reason, at from audit_event
                where action = :cutover_action and entity = 'tenant' and entity_id = t.slug and at >= t.created_at
                order by id desc limit 1
            ) c on true
            order by lower(coalesce(t.name, o.request->>'name')), coalesce(t.slug, o.slug)
            """),
                {"cutover_action": CUTOVER_ACTION},
            )
            .mappings()
            .all()
        )
    result = []
    for row in rows:
        item = dict(row)
        has_tenant = item.pop("has_tenant")
        if has_tenant and not item["stage"] and item["people_count"]:
            item["admin"] = _existing_admin(item["slug"])
        item["can_retry"] = item["stage"] in {"failed", "retry_database"} or bool(
            item["stage"] not in {None, "ready"} and item["updated_at"] < business_now() - timedelta(minutes=2)
        )
        active = item.pop("active")
        item["can_cutover"] = bool(
            has_tenant and active and item["state"] == "setup" and item["stage"] in {None, "ready"}
        )
        item["can_retry_cutover"] = item["can_cutover"] and (
            item["cutover_status"] == "failed"
            or item["cutover_status"] == "running"
            and item["cutover_at"] < business_now() - CUTOVER_RETRY_AFTER
        )
        result.append(item)
    return result


def _existing_admin(slug: str) -> str | None:
    if not dev_switch._company_is_local(slug):
        return None
    try:
        with Session(routing.engine_for(slug)) as db:
            name = db.execute(
                text(
                    "select p.display_name from user_profile p join user_role r on p.user_id = r.user_id "
                    "where r.role = 'Admin' order by p.user_id limit 1"
                )
            ).scalar()
            return str(name) if name else None
    except SQLAlchemyError:
        log.warning("could not look up the administrator of %s", slug)
        return None


@router.get("/api/clients", dependencies=[PlatformAdmin])
def list_clients() -> dict[str, Any]:
    return {"clients": _client_rows(), "states": _states()}


@router.post("/api/clients", status_code=202, dependencies=[PlatformAdmin])
def new_client(body: ClientIn, background: BackgroundTasks) -> dict[str, str]:
    _limit_provisioning()
    _queue_client(body)
    background.add_task(_client_job, body.slug)
    return {"slug": body.slug}


@router.post("/api/clients/{slug}/retry", status_code=202, dependencies=[PlatformAdmin])
def retry_client(slug: str, background: BackgroundTasks) -> dict[str, str]:
    _limit_provisioning()
    with tenants.control_session() as control:
        if not control.execute(text("select 1 from client_onboarding where slug = :s"), {"s": slug}).first():
            raise HTTPException(404, "No such client setup to retry.")
    background.add_task(_client_job, slug)
    return {"slug": slug}


class CutoverIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    reason: str = Field(min_length=1, max_length=1000)


def _cutover_target(control: Session, slug: str) -> int:
    row = control.execute(
        text("""
        select t.state, d.database_name, p.oid::bigint as database_oid, o.stage
        from tenant t left join tenant_database d on d.tenant_id = t.id
        left join pg_database p on p.datname = d.database_name
        left join client_onboarding o on o.tenant_id = t.id
        where t.slug = :slug and t.active
        """),
        {"slug": slug},
    ).first()
    if row is None:
        raise HTTPException(404, "No such active client.")
    company_state.check_move(row.state, "cutover")
    if row.stage not in {None, "ready"}:
        raise HTTPException(409, "Finish client provisioning before cutover.")
    if row.database_oid is None:
        raise HTTPException(409, "The setup database is unavailable. Contact platform support.")
    url = routing.engine_for(slug).url
    control_url = tenants.control_url()
    if (
        not dev_switch._company_is_local(slug)
        or (url.port or 5432) != (control_url.port or 5432)
        or url.database != row.database_name
    ):
        raise HTTPException(403, "Screen cutover is available for companies on this database server.")
    return int(row.database_oid)


def _latest_cutover(control: Session, slug: str) -> dict[str, Any] | None:
    row = (
        control.execute(
            text("""
        select a.after, a.at from audit_event a join tenant t on a.entity_id = t.slug
        where a.action = :action and a.entity = 'tenant' and t.slug = :slug and a.at >= t.created_at
        order by a.id desc limit 1
        """),
            {"action": CUTOVER_ACTION, "slug": slug},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def _lock_cutover(control: Session, slug: str) -> bool:
    return bool(control.scalar(text("select pg_try_advisory_xact_lock(hashtextextended(:s, 3))"), {"s": slug}))


def _queue_cutover(slug: str, reason: str, operator: str) -> str | JSONResponse:
    with tenants.control_session() as control:
        if not _lock_cutover(control, slug):
            raise HTTPException(409, "Cutover is already running for this company.")
        database_oid = _cutover_target(control, slug)
        latest = _latest_cutover(control, slug)
        if latest and latest["after"]["status"] in {"running", "failed"}:
            if latest["after"]["database_oid"] != database_oid:
                raise HTTPException(
                    409, "The database was swapped during cutover. Contact platform support to finish it."
                )
            if latest["after"]["status"] == "running" and latest["at"] >= business_now() - CUTOVER_RETRY_AFTER:
                raise HTTPException(409, "Cutover is already running for this company.")
        with Session(routing.engine_for(slug)) as db:
            if blocked := cutover_blockers(db, slug):
                return JSONResponse(blocked, status_code=422)
        attempt = secrets.token_hex(16)
        audit.record(
            control, Actor("service", f"operator:{operator}"), CUTOVER_ACTION, "tenant", slug, reason=reason,
            after={"status": "running", "attempt": attempt, "database_oid": database_oid},
        )  # fmt: skip
        control.commit()
        return attempt


def _cutover_job(slug: str, attempt: str, reason: str, operator: str) -> None:
    with tenants.control_session() as control:
        if not _lock_cutover(control, slug):
            return
        latest = _latest_cutover(control, slug)
        if not latest or latest["after"]["attempt"] != attempt or latest["after"]["status"] != "running":
            return
        outcome = {"status": "failed", "attempt": attempt, "database_oid": latest["after"]["database_oid"]}
        try:
            if _cutover_target(control, slug) != outcome["database_oid"]:
                raise company_state.StateError("The setup database changed before cutover started.")
            cutover.archive_and_rebuild(slug, reason=reason, operator=operator)
        except cutover.NotReady as exc:
            outcome["error"] = f"Setup readiness blockers: {exc}"
        except HTTPException as exc:
            outcome["error"] = exc.detail
        except company_state.StateError as exc:
            outcome["error"] = str(exc)
        except Exception as exc:  # noqa: BLE001 - preserve a retriable status without database errors or credentials
            log.warning("cutover for %s stopped (%s)", slug, type(exc).__name__)
            outcome["error"] = "Cutover could not finish. Try again or contact platform support."
        else:
            outcome["status"] = "done"
        audit.record(control, Actor("service", f"operator:{operator}"), CUTOVER_ACTION, "tenant", slug,
                     after=outcome, reason=reason)  # fmt: skip
        control.commit()


@router.post("/api/clients/{slug}/cutover/preview", dependencies=[PlatformAdmin], response_model=None)
def preview_client_cutover(slug: str) -> dict[str, Any] | JSONResponse:
    with tenants.control_session() as control:
        if not _lock_cutover(control, slug):
            raise HTTPException(409, "Cutover is already running for this company.")
        _cutover_target(control, slug)
        try:
            preview = cutover.archive_and_rebuild(
                slug, reason="Cutover preview", operator=get_settings().superadmin_email, dry_run=True
            )
        except cutover.NotReady as exc:
            with Session(routing.engine_for(slug)) as db:
                blocked = cutover_blockers(db, slug)
            return JSONResponse(
                blocked or {"detail": "Setup readiness changed.", "blockers": str(exc).split(", ")}, status_code=422
            )
        return {"slug": slug, "dry_run": preview.dry_run, "carried": preview.carried}


@router.post("/api/clients/{slug}/cutover", status_code=202, dependencies=[PlatformAdmin], response_model=None)
def start_client_cutover(slug: str, body: CutoverIn, background: BackgroundTasks) -> dict[str, str] | JSONResponse:
    operator = get_settings().superadmin_email
    attempt = _queue_cutover(slug, body.reason, operator)
    if isinstance(attempt, JSONResponse):
        return attempt
    background.add_task(_cutover_job, slug, attempt, body.reason, operator)
    return {"slug": slug, "status": "running"}


@router.post("/api/clients/session")
def platform_session(
    claims: dev_switch.SuperAdmin,
    request: Request,
    password: Annotated[str, Form()],
) -> auth.TokensOut:
    """A switched user's access token alone cannot recover platform rights."""
    if claims.get("via") != dev_switch.SUPERADMIN:
        raise HTTPException(403, "This action is for the development switcher.")
    address = request.client.host if request.client else "unknown"
    ratelimit.check_login(address)
    settings = get_settings()
    if not secrets.compare_digest(password.encode(), settings.superadmin_password.encode()):
        ratelimit.login_failed(address, settings.superadmin_email)
        raise HTTPException(403, "Wrong platform password.")
    ratelimit.login_ok(address, settings.superadmin_email)
    return dev_switch._superadmin_tokens()


@router.post("/api/auth/invite/check", status_code=204)
def check_invite(request: Request, token: Annotated[str, Form()]) -> None:
    _use_invite(request, token)


@router.post("/api/auth/invite/accept")
def accept_invite(
    request: Request,
    token: Annotated[str, Form()],
    password: Annotated[str, Form()],
) -> auth.TokensOut:
    result = _use_invite(request, token, password)
    assert result is not None
    return result


def _use_invite(request: Request, token: str, password: str | None = None) -> auth.TokensOut | None:
    key = None
    try:
        key = link_pages.guard(request, "invite")
        if password is not None:
            return auth.sign_in_with_invite(token, password)
        invites.check(token)
        return None
    except link_pages.Refused as exc:
        if key:
            ratelimit.add(key)
        raise HTTPException(exc.status, exc.message) from None


class PersonIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    display_name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=1, max_length=254)
    role: str
    reason: str = Field(min_length=1, max_length=1000)


@router.get("/api/setup/people/invite-status")
def invite_status(ctx: PeopleAdmin) -> dict[int, str]:
    return invites.statuses(ctx.slug)


@router.post("/api/setup/people/invite", status_code=201)
def add_person(body: PersonIn, db: Db, ctx: PeopleAdmin) -> dict[str, Any]:
    ratelimit.take("upload", f"invite:{ctx.slug}:{ctx.user_id}")
    uid = users.add_invited_person(db, ctx, body.email, body.display_name, body.role, body.reason)
    return {"user_id": uid, "status": _send_invite(ctx, uid, body.reason)}


class ResendIn(BaseModel):
    reason: str = Field(default="", max_length=1000)


@router.post("/api/setup/people/{user_id}/resend-invite")
def resend_invite(user_id: int, ctx: PeopleAdmin, body: ResendIn | None = None) -> dict[str, str]:
    ratelimit.take("upload", f"invite:{ctx.slug}:{ctx.user_id}")
    reason = (body.reason.strip() if body else "") or "Resend invitation"
    return {"status": _send_invite(ctx, user_id, reason, resend=True)}


def _send_invite(ctx: routing.TenantContext, uid: int, reason: str, *, resend: bool = False) -> str:
    try:
        return invites.send(ctx.slug, uid, user(ctx.user_id), resend=resend, reason=reason)
    except link_pages.Refused as exc:
        raise HTTPException(exc.status, exc.message) from None


@router.post("/api/setup/people/bulk/{action}")
def people_bulk(
    action: str,
    db: Db,
    ctx: PeopleAdmin,
    file: Annotated[UploadFile, File()],
    role_file: Annotated[UploadFile | None, File()] = None,
    checked: Annotated[str, Form()] = "",
) -> dict[str, Any]:
    if action not in {"check", "apply"}:
        raise HTTPException(404, "Choose Check or Create and invite.")
    ratelimit.take("upload", f"people:{ctx.slug}:{ctx.user_id}")
    if action == "check":
        return _people_plan(db, ctx, file, role_file, checked, apply=False)
    with routing.engine_for(ctx.slug).begin() as gate:
        if not gate.execute(
            text("select pg_try_advisory_xact_lock(hashtextextended('people-upload', 0))")
        ).scalar_one():
            raise HTTPException(409, "Another people upload is being applied. Check your files again when it finishes.")
        return _people_plan(db, ctx, file, role_file, checked, apply=True)


def _people_plan(
    db: Session,
    ctx: routing.TenantContext,
    file: UploadFile,
    role_file: UploadFile | None,
    checked: str,
    *,
    apply: bool,
) -> dict[str, Any]:
    try:
        plan = users.plan_people(db, ctx, file, role_file)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    digest = users.people_plan_digest(ctx, plan)
    if apply:
        if not secrets.compare_digest(digest.encode(), checked.encode()):
            raise HTTPException(409, "The plan has changed. Check the files again before applying.")
        users.apply_people(db, ctx, plan, lambda uid: _send_invite(ctx, uid, "Bulk people upload"))
    return {"rows": [row.view() for row in plan], "checked": digest}
