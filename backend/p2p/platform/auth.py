"""Login, refresh and logout. Wrong passwords five times in a row lock the account for 15 minutes, and an address that
fails too often is refused for a while (ratelimit.py)."""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from p2p.approvals import rules
from p2p.masters import org
from p2p.platform import company_state, erp_mode, permissions, ratelimit, routing, tenants, users
from p2p.platform.control_models import AppUser, RefreshToken, Tenant
from p2p.platform.tokens import create_access_token
from p2p.platform.users import hasher

MAX_FAILED = 5
LOCK_MINUTES = 15
REFRESH_DAYS = 7

router = APIRouter(prefix="/api/auth", tags=["auth"])
_DUMMY_HASH = hasher.hash("not-a-real-password")


class LoginIn(BaseModel):
    email: str
    password: str


class RefreshIn(BaseModel):
    refresh_token: str


class TokensOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"  # noqa: S105


WorkRoleKey = Literal[
    "requester", "planner", "storekeeper", "quality", "buyer", "plant_head", "purchase_manager",
    "director", "ap", "finance", "admin", "manager", "operations",
]  # fmt: skip

_WORK_ROLES: dict[str, WorkRoleKey] = {
    "Requester": "requester",
    "Planner": "planner",
    "Store": "storekeeper",
    "Quality": "quality",
    "Buyer": "buyer",
    "AP": "ap",
    "Finance": "finance",
    users.PAYMENT_PREPARER: "finance",
    "Admin": "admin",
    "Manager": "manager",
    "Operations": "operations",
}
_APPROVER_TIERS: dict[str, WorkRoleKey] = {
    "plant_head": "plant_head",
    "head_of_plant": "plant_head",
    "location_head": "plant_head",
    "purchase_manager": "purchase_manager",
    "purchasing_manager": "purchase_manager",
    "purchase_head": "purchase_manager",
    "director": "director",
}
_APPROVER_ORDER: tuple[WorkRoleKey, ...] = ("plant_head", "purchase_manager", "director")


class MeOut(BaseModel):
    user_id: int
    tenant: str
    tenant_name: str
    role: str
    roles: list[str]
    display_name: str
    permissions: list[str]
    company_state: str
    has_erp: bool  # an ERP owns the items and bills: read only here
    manufactures: bool  # false for a services company: no MRP, no bills of materials
    mrp_from_erp: bool  # the ERP sends its own MRP results: MRP is not run here
    designation: str | None
    approver_roles: list[str]
    locations: list[str]
    primary_role_key: WorkRoleKey | None
    role_peers: dict[str, int]


def _dashboard_key(role: str, designation: str | None, approver_roles: list[str]) -> WorkRoleKey | None:
    if role != "Approver":
        return _WORK_ROLES.get(role)
    title = "_".join((designation or "").lower().replace("-", " ").split())
    designated = _APPROVER_TIERS.get(title)
    configured = {_APPROVER_TIERS[name] for name in approver_roles if name in _APPROVER_TIERS}
    if not configured or designated in configured:
        return designated
    return next(key for key in _APPROVER_ORDER if key in configured)


def _work_locations(
    db: Session, scopes: set[str | None], role: WorkRoleKey | None, person: org.OrgPerson | None
) -> list[str]:
    if scopes and None not in scopes:
        return sorted(scope for scope in scopes if scope is not None)
    if role == "plant_head" and person:
        headed = org.locations_headed_by(db, person.code)
        if person.location and (not headed or person.location in headed):
            return [person.location]
        return headed
    return []


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _role_of(slug: str, user_id: int) -> str:
    with Session(routing.engine_for(slug)) as ts:
        role = ts.execute(text("select role from user_profile where user_id = :i"), {"i": user_id}).scalar()
    if role is None:
        raise HTTPException(403, "No profile in this tenant")
    return str(role)


def _issue(s: Session, user: AppUser, slug: str) -> TokensOut:
    raw = secrets.token_urlsafe(32)
    expires = datetime.now(UTC) + timedelta(days=REFRESH_DAYS)
    s.add(RefreshToken(user_id=user.id, token_hash=_hash(raw), expires_at=expires))
    s.commit()
    return TokensOut(access_token=create_access_token(user.id, slug, _role_of(slug, user.id)), refresh_token=raw)


def sign_in_with_invite(token: str, password: str) -> TokensOut:
    """Commit the password, invitation consumption and the new session together."""
    from p2p.platform import invites

    link = invites.read(token)
    with tenants.control_session() as s:
        account, role = invites.accept(s, link, password)
        raw = secrets.token_urlsafe(32)
        access = create_access_token(account.id, link.slug, role)
        s.add(
            RefreshToken(
                user_id=account.id, token_hash=_hash(raw), expires_at=datetime.now(UTC) + timedelta(days=REFRESH_DAYS)
            )
        )
        s.commit()
        return TokensOut(access_token=access, refresh_token=raw)


@router.post("/login")
def login(body: LoginIn, request: Request) -> TokensOut:
    now = datetime.now(UTC)
    address = request.client.host if request.client else "unknown"
    ratelimit.check_login(address)
    from p2p.platform import dev_switch  # development only: remove with dev_switch.py

    if (superadmin := dev_switch.login(body.email, body.password, address)) is not None:
        return superadmin
    with tenants.control_session() as s:
        user = s.scalar(select(AppUser).where(AppUser.email == body.email.strip().lower()))
        # a login whose profile was never written (DF-36) is refused exactly like a wrong password
        if user is None or not user.active or user.provisioned_at is None:
            try:  # same work as a real check, so timing does not reveal which emails exist
                hasher.verify(_DUMMY_HASH, body.password)
            except VerificationError:
                pass
            ratelimit.login_failed(address, body.email)
            raise HTTPException(401, "Wrong email or password")
        if user.locked_until and user.locked_until > now:
            ratelimit.login_failed(address, body.email)
            raise HTTPException(423, "Account locked after repeated failures; try again later")
        try:
            hasher.verify(user.password_hash, body.password)
        except (VerificationError, InvalidHashError):
            user.failed_attempts += 1
            if user.failed_attempts >= MAX_FAILED:
                user.locked_until = now + timedelta(minutes=LOCK_MINUTES)
                user.failed_attempts = 0
            s.commit()
            ratelimit.login_failed(address, body.email)
            raise HTTPException(401, "Wrong email or password") from None
        slug = s.scalar(select(Tenant.slug).where(Tenant.id == user.tenant_id, Tenant.active))
        if slug is None:
            raise HTTPException(403, "Tenant is not active")
        refused = company_state.allows_sign_in(slug, user.id)
        if refused:
            raise HTTPException(403, refused)
        user.failed_attempts = 0
        user.locked_until = None
        ratelimit.login_ok(address, body.email)
        return _issue(s, user, slug)


@router.post("/refresh")
def refresh(body: RefreshIn) -> TokensOut:
    from p2p.platform import dev_switch  # development only: remove with dev_switch.py

    if body.refresh_token.startswith(dev_switch.PREFIX):
        return dev_switch.refresh(body.refresh_token)
    now = datetime.now(UTC)
    with tenants.control_session() as s:
        row = s.scalar(select(RefreshToken).where(RefreshToken.token_hash == _hash(body.refresh_token)))
        if row is None or row.expires_at <= now:
            raise HTTPException(401, "Invalid or expired refresh token")
        if row.revoked_at is not None:
            # a used token came back: assume it leaked and end every session of this user
            s.execute(
                update(RefreshToken)
                .where(RefreshToken.user_id == row.user_id, RefreshToken.revoked_at.is_(None))
                .values(revoked_at=now)
            )
            s.commit()
            raise HTTPException(401, "Invalid or expired refresh token")
        user = s.get(AppUser, row.user_id)
        slug = s.scalar(select(Tenant.slug).where(Tenant.id == user.tenant_id, Tenant.active)) if user else None
        if user is None or not user.active or user.provisioned_at is None or slug is None:
            raise HTTPException(401, "Invalid or expired refresh token")
        refused = company_state.allows_sign_in(slug, user.id)
        if refused:
            raise HTTPException(403, refused)
        row.revoked_at = now
        return _issue(s, user, slug)


@router.post("/logout", status_code=204)
def logout(body: RefreshIn) -> None:
    with tenants.control_session() as s:
        s.execute(
            update(RefreshToken)
            .where(RefreshToken.token_hash == _hash(body.refresh_token), RefreshToken.revoked_at.is_(None))
            .values(revoked_at=datetime.now(UTC))
        )
        s.commit()


@router.get("/me")
def me(
    ctx: Annotated[routing.TenantContext, Depends(routing.tenant_context)],
    db: Annotated[Session, Depends(routing.tenant_session)],
) -> MeOut:
    profile = db.execute(
        text("select display_name, role from user_profile where user_id = :i"), {"i": ctx.user_id}
    ).first()
    if profile is None:
        raise HTTPException(404, "No profile")
    with tenants.control_session() as s:
        found = s.execute(
            select(Tenant.name, Tenant.state, AppUser.email)
            .outerjoin(AppUser, (AppUser.tenant_id == Tenant.id) & (AppUser.id == ctx.user_id))
            .where(Tenant.slug == ctx.slug)
        ).first()
    tenant_name, state, email = found if found else (ctx.slug, "live", None)
    person = org.person_by_email(db, email)
    designation = person.designation if person else None
    approver_roles = rules.roles_for_person(db, person.code) if person else []
    scopes = users.role_locations(db, ctx.user_id)
    role = profile.role
    if role not in scopes:
        role = next((held for held in users.ROLES if held != "Requester" and held in scopes), "")
        if not role and "Requester" in scopes:
            role = "Requester"
    primary = _dashboard_key(role, designation, approver_roles)
    return MeOut(
        user_id=ctx.user_id,
        tenant=ctx.slug,
        tenant_name=tenant_name,
        role=ctx.role,
        roles=sorted(scopes),
        display_name=profile.display_name,
        permissions=permissions.granted(db, ctx.user_id),
        company_state=state,
        **erp_mode.facts(db),
        designation=designation,
        approver_roles=approver_roles,
        locations=_work_locations(db, scopes.get(role, set()), primary, person),
        primary_role_key=primary,
        role_peers=users.role_headcount(db, scopes),
    )
