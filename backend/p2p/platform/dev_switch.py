"""Development and demo only: one super admin who switches into any user of a local company. Remove before release.

Always off in production (P2P_ENV=production). Otherwise off unless the setting DEV_SUPERADMIN is true, the control
database is on this machine (the check demo reset uses) and the chosen company's database is too; otherwise every call
here is refused (403). The login, SUPERADMIN_EMAIL and SUPERADMIN_PASSWORD, comes from .env only.

The super admin has no business rights. Its own token names no company, so it reaches no company's data; it can only
list the companies and their users and switch. Switching issues the chosen user's normal access token with one extra
claim, via=superadmin, so every permission, limit and segregation-of-duties check is that user's. Every audit row
written while switched carries via=superadmin (the middleware below), and each switch writes a superadmin.switch row.
The last user switched to is remembered in the storage folder, so the next sign-in opens as that user.
"""

import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

import httpx2
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from p2p.config import REPO_ROOT, get_settings, is_production
from p2p.platform import audit, company_state, demo, ratelimit, routing, tenants, tokens, users
from p2p.platform.auth import TokensOut, _role_of
from p2p.platform.control_models import AppUser, Tenant
from p2p.platform.sod import Actor

SUPERADMIN = "superadmin"
REFRESH_KIND = "superadmin-refresh"
PREFIX = "sa."  # marks a super admin refresh token, which is signed, not stored
ACCESS_MINUTES = 15
REFRESH_HOURS = 12
OFF = "The development super admin is off"

router = APIRouter(prefix="/api/dev", tags=["development only"])


class SwitchIn(BaseModel):
    tenant: str
    user_id: int


def enabled() -> bool:
    if is_production():
        return False
    s = get_settings()
    if not (s.dev_superadmin and s.superadmin_email and len(s.superadmin_password) >= users.MIN_PASSWORD_LENGTH):
        return False
    try:
        demo.require_local_database()
    except demo.DemoError:
        return False
    return True


def _company_is_local(slug: str) -> bool:
    try:
        return (routing.engine_for(slug).url.host or "") in demo.LOCAL_HOSTS
    except Exception:  # an unknown company, or one whose address cannot be read: not switched to
        return False


def _require() -> None:
    if not enabled():
        raise HTTPException(403, OFF)


# ---- tokens ----------------------------------------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


def _refresh_token(target: tuple[str, int] | None) -> str:
    claims: dict[str, Any] = {"kind": REFRESH_KIND, "exp": _now() + timedelta(hours=REFRESH_HOURS)}
    if target:
        claims |= {"tenant": target[0], "uid": target[1]}
    return PREFIX + tokens.encode_claims(claims)


def _superadmin_tokens() -> TokensOut:
    now = _now()
    access = tokens.encode_claims(
        {"sub": SUPERADMIN, "kind": SUPERADMIN, "iat": now, "exp": now + timedelta(minutes=ACCESS_MINUTES)}
    )
    return TokensOut(access_token=access, refresh_token=_refresh_token(None))


def _user_tokens(slug: str, user_id: int) -> TokensOut:
    """The chosen user's own token, marked as reached through the super admin."""
    with tenants.control_session() as s:
        found = s.scalar(
            select(AppUser.id)
            .join(Tenant, Tenant.id == AppUser.tenant_id)
            .where(Tenant.slug == slug, Tenant.active, AppUser.id == user_id, AppUser.active)
            .where(AppUser.provisioned_at.is_not(None))  # a login whose profile was never written (DF-36)
        )
    if found is None:
        raise HTTPException(404, "No such active user in this company")
    if not _company_is_local(slug):
        raise HTTPException(403, "Only a company whose database is on this machine can be switched to")
    if refused := company_state.allows_sign_in(slug, user_id):  # the company's state, as at a normal sign-in (D-04)
        raise HTTPException(403, refused)
    access = tokens.create_access_token(
        user_id, slug, _role_of(slug, user_id), minutes=ACCESS_MINUTES, extra={"via": SUPERADMIN}
    )
    return TokensOut(access_token=access, refresh_token=_refresh_token((slug, user_id)))


def _claims(connection: HTTPConnection) -> dict[str, Any] | None:
    scheme, _, token = connection.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        token = connection.query_params.get("token", "")  # a WebSocket carries it in the address
    try:
        return tokens.decode_claims(token) if token else None
    except jwt.PyJWTError:
        return None


def _signed_in_claims(request: Request) -> dict[str, Any]:
    claims = _claims(request)
    if claims is None:
        raise HTTPException(401, "Login required")
    return claims


def superadmin(request: Request) -> dict[str, Any]:
    """The caller's claims, when the caller is the super admin, on its own or switched into a user."""
    _require()
    claims = _signed_in_claims(request)
    if SUPERADMIN not in (claims.get("kind"), claims.get("via")):
        raise HTTPException(403, "Only the development super admin can do this")
    return claims


def platform_admin(request: Request) -> None:
    """Client management requires an authenticated, unswitched platform session."""
    claims = _signed_in_claims(request)
    _require()
    if claims.get("kind") != SUPERADMIN or claims.get("sub") != SUPERADMIN:
        raise HTTPException(403, "Sign in as the platform super admin to manage clients.")


SuperAdmin = Annotated[dict[str, Any], Depends(superadmin)]


# ---- the last user, remembered ---------------------------------------------------------------------------------------


def _state_file() -> Path:
    configured = get_settings().storage_dir
    return (Path(configured) if configured else REPO_ROOT / "storage") / "dev-superadmin.json"


def _remembered() -> tuple[str, int] | None:
    try:
        state = json.loads(_state_file().read_text(encoding="utf-8"))
        last = state[tenants.control_url().database or ""]
        return str(last["tenant"]), int(last["user_id"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _remember(slug: str, user_id: int) -> None:
    path = _state_file()
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    state[tenants.control_url().database or ""] = {"tenant": slug, "user_id": user_id}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def switch_to(slug: str, user_id: int, reason: str) -> TokensOut:
    issued = _user_tokens(slug, user_id)
    with Session(routing.engine_for(slug)) as db:
        audit.record(
            db,
            Actor("service", SUPERADMIN),
            "superadmin.switch",
            "user",
            user_id,
            after={"tenant": slug, "user_id": user_id, "via": SUPERADMIN},
            reason=reason,
        )
        db.commit()
    _remember(slug, user_id)
    return issued


# ---- the hooks in auth.py (login and refresh) ------------------------------------------------------------------------


def login(email: str, password: str, address: str) -> TokensOut | None:
    """The super admin's sign-in, or None when the email is not the super admin's (or it is off)."""
    s = get_settings()
    if not enabled() or email.strip().lower() != s.superadmin_email.strip().lower():
        return None
    if not secrets.compare_digest(password.encode(), s.superadmin_password.encode()):
        ratelimit.login_failed(address, email)
        raise HTTPException(401, "Wrong email or password")
    ratelimit.login_ok(address, email)
    last = _remembered()
    if last:
        try:
            return switch_to(*last, reason="sign-in as the last user")
        except HTTPException:
            pass  # that user or company is gone: choose again
    return _superadmin_tokens()


def refresh(raw: str) -> TokensOut:
    expired = HTTPException(401, "Invalid or expired refresh token")
    if not enabled():
        raise expired
    try:
        claims = tokens.decode_claims(raw.removeprefix(PREFIX))
    except jwt.PyJWTError:
        raise expired from None
    if claims.get("kind") != REFRESH_KIND:
        raise expired
    if "tenant" not in claims:
        return _superadmin_tokens()
    try:
        return _user_tokens(str(claims["tenant"]), int(claims["uid"]))
    except HTTPException:
        raise expired from None


# ---- every request made while switched -------------------------------------------------------------------------------


class MarkSwitchedRequests:
    """Marks every audit row written by a request made while switched (via=superadmin); refuses it when switched off."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        claims = _claims(HTTPConnection(scope)) if scope["type"] in ("http", "websocket") else None
        via = claims.get("via") if claims else None
        if not via:
            await self.app(scope, receive, send)
            return
        if not (enabled() and _company_is_local(str(claims.get("tenant") if claims else ""))):
            if scope["type"] == "websocket":
                await WebSocketClose(code=1008)(scope, receive, send)
            else:
                await JSONResponse({"detail": OFF}, status_code=403)(scope, receive, send)
            return
        mark = audit.VIA.set(str(via))
        try:
            await self.app(scope, receive, send)
        finally:
            audit.VIA.reset(mark)


# ---- the switcher's API ----------------------------------------------------------------------------------------------


@router.get("/companies")
def companies(claims: SuperAdmin) -> dict[str, Any]:
    """Every active company that is not suspended, and who the super admin is switched into now (none before the first switch)."""
    with tenants.control_session() as s:
        rows = s.execute(
            select(Tenant.slug, Tenant.name).where(Tenant.active, Tenant.state != "suspended").order_by(Tenant.name)
        ).all()
    current = {"tenant": claims["tenant"], "user_id": int(claims["sub"])} if claims.get("via") else None
    return {"companies": [{"slug": slug, "name": name} for slug, name in rows], "current": current}


@router.get("/companies/{slug}/users")
def company_users(slug: str, _: SuperAdmin) -> list[dict[str, Any]]:
    """The active users of one company with their name and role, to switch to."""
    with tenants.control_session() as s:
        logins = dict(
            s.execute(
                select(AppUser.id, AppUser.email)
                .join(Tenant, Tenant.id == AppUser.tenant_id)
                .where(Tenant.slug == slug, Tenant.active, AppUser.active)
            ).all()
        )
    if not logins:
        raise HTTPException(404, "No such company, or it has no active users")
    if not _company_is_local(slug):
        raise HTTPException(403, "Only a company whose database is on this machine can be switched to")
    with Session(routing.engine_for(slug)) as db:
        people = db.execute(
            text(
                "select user_id, display_name, role from user_profile where user_id = any(:i) order by role, display_name"
            ),
            {"i": list(logins)},
        ).all()
        # the job title from the organisation's own table, matched by email; a user with none shows the role
        titles: dict[str, str] = dict(
            db.execute(
                text("select lower(email), designation from org_user where lower(email) = any(:e)"),
                {"e": [e.lower() for e in logins.values()]},
            ).all()
        )
    return [
        {
            "user_id": i,
            "name": name,
            "role": role,
            "title": titles.get(logins[i].lower()) or role,
            "email": logins[i],
        }
        for i, name, role in people
    ]


@router.post("/switch")
def switch(body: SwitchIn, _: SuperAdmin) -> TokensOut:
    return switch_to(body.tenant, body.user_id, reason="switched by the super admin")


# ---- the switched-to user's emails, read from Mailpit ----------------------------------------------------------------

MESSAGE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _mailpit(path: str, params: dict[str, Any] | None = None) -> Any:
    try:
        reply = httpx2.get(f"{get_settings().mailpit_url.rstrip('/')}{path}", params=params, timeout=10)
        reply.raise_for_status()
        return reply.json()
    except httpx2.HTTPError:
        raise HTTPException(503, "Mailpit is not answering (python scripts/dev.py starts it)") from None


def _address(ctx: routing.TenantContext, claims: dict[str, Any]) -> str:
    if claims.get("via") != SUPERADMIN:
        raise HTTPException(403, "Switch to a user first")
    with tenants.control_session() as s:
        email = s.scalar(select(AppUser.email).where(AppUser.id == ctx.user_id))
    if email is None:
        raise HTTPException(404, "No such user")
    return str(email).lower()


def _sent_to(message: dict[str, Any], address: str) -> bool:
    people = [*(message.get("To") or []), *(message.get("Cc") or [])]
    return any(str(p.get("Address", "")).lower() == address for p in people)


Context = Annotated[routing.TenantContext, Depends(routing.tenant_context)]


@router.get("/emails")
def emails(ctx: Context, claims: SuperAdmin) -> list[dict[str, Any]]:
    """The emails sent to the switched-to user's address, newest first."""
    address = _address(ctx, claims)
    found = _mailpit("/api/v1/search", {"query": f'to:"{address}"', "limit": 100})
    rows = [
        {
            "id": m["ID"],
            "subject": m.get("Subject", ""),
            "from": (m.get("From") or {}).get("Address", ""),
            "date": m.get("Created", ""),
            "snippet": m.get("Snippet", ""),
        }
        for m in found.get("messages") or []
        if _sent_to(m, address)
    ]
    return sorted(rows, key=lambda r: r["date"], reverse=True)


@router.get("/emails/{message_id}")
def email(message_id: str, ctx: Context, claims: SuperAdmin) -> dict[str, Any]:
    """One of those emails with its text, whose links the screen makes clickable."""
    address = _address(ctx, claims)
    if not MESSAGE_ID.match(message_id):
        raise HTTPException(404, "No such email")
    message = _mailpit(f"/api/v1/message/{message_id}")
    if not _sent_to(message, address):
        raise HTTPException(404, "No such email")
    return {
        "id": message_id,
        "subject": message.get("Subject", ""),
        "from": (message.get("From") or {}).get("Address", ""),
        "date": message.get("Date", ""),
        "text": message.get("Text", ""),
    }
