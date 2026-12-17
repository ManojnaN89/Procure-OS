"""Versioned portal policy and supplier-only authentication."""

import hashlib
import hmac
import json
import secrets
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal

import jwt
from fastapi import Request
from pydantic import BaseModel, Field, PositiveInt, model_validator
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from p2p.config import get_settings
from p2p.formulas.calendar import IST, business_now
from p2p.orders import supplier_links
from p2p.platform import audit, files, otp, ratelimit, routing, tenants, tokens
from p2p.platform.control_models import Tenant, TenantDatabase
from p2p.platform.signing import SignatureError, Signer
from p2p.platform.sod import Actor

AUDIENCE = "supplier_portal"
PURPOSE = "supplier_portal_login"
ORDER_SESSION = Signer("supplier-order-session")
ADDRESS_LIMIT_MULTIPLE = 10  # one network address may make this many times the requests one email may


class PortalError(Exception):
    def __init__(self, status: int, code: str, detail: str, *, retry_after: int | None = None) -> None:
        super().__init__(detail)
        self.status, self.code, self.retry_after = status, code, retry_after


class Policy(BaseModel):
    otp_digits: Annotated[int, Field(ge=1, le=32)]
    otp_ttl_seconds: PositiveInt
    otp_max_attempts: PositiveInt
    resend_seconds: PositiveInt
    auth_window_seconds: PositiveInt
    code_request_limit: PositiveInt
    verify_request_limit: PositiveInt
    session_ttl_seconds: PositiveInt
    upload_limit: PositiveInt
    upload_window_seconds: PositiveInt
    max_upload_bytes: Annotated[int, Field(gt=0, le=files.MAX_BYTES // 2)]
    account_suffix_digits: PositiveInt
    page_default: PositiveInt
    page_max: PositiveInt

    @model_validator(mode="after")
    def check_paging(self) -> "Policy":
        if self.page_default > self.page_max:
            raise ValueError("The default page size must be within the maximum")
        return self


class PolicyVersion(BaseModel):
    policy: Policy
    revision: int
    effective_from: date


class Issued(BaseModel):
    status: Literal["accepted"] = "accepted"


class PortalSession(BaseModel):
    token: str
    expires_at: datetime


class OrderSession(PortalSession):
    order: str


@dataclass(frozen=True)
class PortalContext:
    db: Session
    tenant: str
    supplier: str
    contact_id: int
    email: str
    user_id: int
    session_id: int
    policy_version: PolicyVersion
    order_link: supplier_links.Link | None = None
    order_version: int | None = None

    @property
    def actor(self) -> Actor:
        if self.order_link is not None:
            return Actor("service", f"supplier-order-link:{self.order_link.id}")
        return Actor("service", f"supplier-portal:{self.user_id}")

    @property
    def policy(self) -> Policy:
        return self.policy_version.policy


def canonical_email(email: str) -> str:
    return email.strip().lower()


def keyed_hash(value: str) -> str:
    return hmac.new(get_settings().jwt_secret.encode(), value.encode(), hashlib.sha256).hexdigest()


def policy_for(db: Session, day: date) -> PolicyVersion:
    row = (
        db.execute(
            text(
                "select policy, revision, effective_from from supplier_portal_policy_version "
                "where effective_from <= :d order by effective_from desc, revision desc limit 1"
            ),
            {"d": day},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise PortalError(409, "policy_missing", "Supplier portal policy is unavailable")
    return PolicyVersion.model_validate(dict(row))


def _codes(policy: Policy) -> otp.OneTimeCodes:
    return otp.OneTimeCodes(
        PURPOSE,
        ttl=timedelta(seconds=policy.otp_ttl_seconds),
        max_attempts=policy.otp_max_attempts,
        resend_gap=timedelta(seconds=policy.resend_seconds),
        digits=policy.otp_digits,
        exclusive_expiry=True,
    )


def _membership(db: Session, supplier: str, email: str) -> Any:
    return db.execute(
        text(
            "select u.id, u.revision from supplier_portal_user u "
            "join supplier_contact c on c.id = u.contact_id and c.supplier_code = u.supplier_code "
            "join supplier s on s.code = u.supplier_code "
            "where u.supplier_code = :s and u.canonical_email = :e and lower(trim(c.email)) = :e "
            "and u.enabled and s.status = 'active' for update of u for share of c"
        ),
        {"s": supplier, "e": email},
    ).first()


def _identity(company: str | None, supplier: str | None, email: str, ip: str) -> tuple[str, str] | None:
    """Resolve a single eligible membership without returning its tenant or supplier to an anonymous caller."""
    company = (company or "").strip().lower()
    supplier = (supplier or "").strip()
    if company and supplier:
        return company, supplier  # the issuer/verifier still checks the live tenant, contact and membership
    ratelimit.take_portal_discovery(ip)
    with Session(tenants.control_engine()) as control:
        # Older tenants can still be live while their databases await migration.
        query = (
            select(Tenant.slug)
            .join(TenantDatabase, TenantDatabase.tenant_id == Tenant.id)
            .where(Tenant.active, Tenant.state == "live", TenantDatabase.schema_revision >= "0277")
        )
        if company:
            query = query.where(Tenant.slug == company)
        slugs = list(control.scalars(query))
    match = None
    for slug in slugs:
        with Session(routing.engine_for(slug)) as db:
            codes = (
                db.execute(
                    text("""
                    select u.supplier_code from supplier_portal_user u
                    join supplier_contact c on c.id = u.contact_id and c.supplier_code = u.supplier_code
                    join supplier s on s.code = u.supplier_code
                    where u.canonical_email = :email and lower(trim(c.email)) = :email
                      and u.enabled and s.status = 'active'
                      and (cast(:supplier as text) = '' or u.supplier_code = :supplier)
                    limit 2
                """),
                    {"email": email, "supplier": supplier},
                )
                .scalars()
                .all()
            )
        if len(codes) > 1 or (codes and match is not None):
            return None  # a buyer's link can disambiguate without revealing the other memberships
        if codes:
            match = slug, str(codes[0])
    return match


def _credential_error() -> PortalError:
    return PortalError(401, "invalid_code", "Invalid or expired code")


def _session_error() -> PortalError:
    return PortalError(401, "invalid_session", "Invalid or expired supplier session")


def _count_auth(
    db: Session, operation: str, supplier: str, email: str, ip: str, now: datetime, version: PolicyVersion
) -> None:
    policy = version.policy
    limit = policy.code_request_limit if operation == "issue" else policy.verify_request_limit
    address = keyed_hash(json.dumps([operation, "ip", ip]))
    buckets = [address, keyed_hash(json.dumps([operation, supplier, email]))]
    # Suppliers of one office share an address: it may ask more often than one email, but still not without end.
    ratelimit.take_portal(
        db, buckets, limit, policy.auth_window_seconds, now, audit.SYSTEM, version.revision,
        {address: limit * ADDRESS_LIMIT_MULTIPLE},
    )  # fmt: skip


def order_link_code(
    link: supplier_links.Link, ip: str, code: str | None = None, *, view: bool = False
) -> str | OrderSession:
    """Exchange the recipient's code for a session scoped to the emailed order version."""
    if link.purpose != "respond" or routing._tenant_state(link.tenant) not in {"setup", "live"}:
        raise _session_error()
    now = business_now()
    with Session(routing.engine_for(link.tenant)) as db:
        policy = policy_for(db, now.astimezone(IST).date())
        check_link = supplier_links.check_for_view if view else supplier_links.check
        address = supplier_links.code_address(db, link, check_link(db, link))
        _count_auth(
            db, "issue" if code is None else "verify", link.supplier_code, canonical_email(address), ip, now, policy
        )
        codes = replace(_codes(policy.policy), purpose=supplier_links.CODES.purpose)
        if code is None:
            return supplier_links.mask(
                supplier_links.send_code(db, link, codes=codes, rule_version=str(policy.revision), view=view)
            )
        row = supplier_links.verify(db, link, code, codes=codes, rule_version=str(policy.revision), view=view)
        expires = min(
            link.expires, int((datetime.now(UTC) + timedelta(seconds=policy.policy.session_ttl_seconds)).timestamp())
        )
        token = ORDER_SESSION.sign(
            [link.token, row["code_id"], expires, "view"] if view else [link.token, row["code_id"], expires]
        )
        actor = Actor("service", f"supplier-order-link:{link.id}")
        audit.record(
            db, actor, "supplier_portal.order_login", "supplier_order_session", row["code_id"],
            after={"po_no": link.po_no, "version": row["po_version"]}, rule_version=str(policy.revision),
        )  # fmt: skip
        db.commit()
    return OrderSession(token=token, expires_at=datetime.fromtimestamp(expires, UTC), order=link.po_no)


def _authenticate_order(request: Request, token: str) -> Iterator[PortalContext]:
    try:
        link_token, code_id, expires, *scope = ORDER_SESSION.read(token)
        link = supplier_links.read(link_token)
        if datetime.now(UTC).timestamp() >= expires:
            raise _session_error()
    except (SignatureError, supplier_links.LinkError, ValueError, TypeError):
        raise _session_error() from None
    if routing._tenant_state(link.tenant) not in {"setup", "live"} or link.purpose != "respond":
        raise _session_error()
    name = getattr(request.scope.get("route"), "name", "")
    if scope == ["view"] and name == "answer_order":
        raise PortalError(403, "forbidden", "This session opens the recorded order for viewing.")
    if name != "end_session" and (
        name not in {"order", "order_pdf", "answer_order"} or request.path_params.get("no") != link.po_no
    ):
        raise PortalError(404, "not_found", "Open the purchase order from your email.")
    with Session(routing.engine_for(link.tenant)) as db:
        try:
            row = supplier_links.check(db, link, require_open=False)
            email = supplier_links.code_address(db, link, row)
        except supplier_links.LinkError:
            raise _session_error() from None
        if db.execute(
            text("select 1 from audit_event where action = 'supplier_portal.order_logout' "
                 "and entity = 'supplier_order_session' and entity_id = :i"),
            {"i": str(code_id)},
        ).first():  # fmt: skip
            raise _session_error()
        if name == "order_pdf" and request.path_params.get("version") != str(row["po_version"]):
            raise PortalError(404, "not_found", "This document is unavailable.")
        policy = policy_for(db, business_now().astimezone(IST).date())
        yield PortalContext(
            db, link.tenant, link.supplier_code, 0, email, -link.id, code_id, policy, link, row["po_version"]
        )


def issue_code(tenant: str | None, supplier_code: str | None, email: str, *, ip: str, now: datetime) -> Issued:
    email = canonical_email(email)
    identity = _identity(tenant, supplier_code, email, ip)
    if identity is None:
        return Issued()
    tenant, supplier_code = identity
    if routing._tenant_state(tenant) != "live":
        return Issued()
    with Session(routing.engine_for(tenant)) as db:
        version = policy_for(db, now.astimezone(IST).date())
        _count_auth(db, "issue", supplier_code, email, ip, now, version)
        row = _membership(db, supplier_code, email)
        if row:
            try:
                _codes(version.policy).issue_to(
                    db,
                    f"{row.id}:{row.revision}",
                    email,
                    subject="Supplier portal sign-in",
                    now=now,
                    rule_version=str(version.revision),
                    supplier_code=supplier_code,
                )
            except otp.CodeError:
                pass  # Unknown memberships and resends have the same public response.
    return Issued()


def verify_code(
    tenant: str | None, supplier_code: str | None, email: str, code: str, *, ip: str, now: datetime
) -> PortalSession:
    email = canonical_email(email)
    identity = _identity(tenant, supplier_code, email, ip)
    if identity is None:
        raise _credential_error()
    tenant, supplier_code = identity
    if routing._tenant_state(tenant) != "live":
        raise _credential_error()
    with Session(routing.engine_for(tenant)) as db:
        version = policy_for(db, now.astimezone(IST).date())
        _count_auth(db, "verify", supplier_code, email, ip, now, version)
        row = _membership(db, supplier_code, email)
        if not row:
            raise _credential_error()
        try:
            _codes(version.policy).verify_address(
                db,
                f"{row.id}:{row.revision}",
                email,
                code,
                now=now,
                rule_version=str(version.revision),
            )
        except otp.CodeError:
            raise _credential_error() from None
        expires_at = (now + timedelta(seconds=version.policy.session_ttl_seconds)).astimezone(UTC)
        token = tokens.encode_claims(
            {
                "aud": AUDIENCE,
                "tenant": tenant,
                "exp": expires_at,
                "jti": secrets.token_urlsafe(),
            }
        )
        session_id = db.execute(
            text(
                "insert into supplier_portal_session "
                "(user_id, principal_revision, token_hash, issued_at, expires_at, policy_revision) "
                "values (:u, :r, :h, :n, :e, :p) returning id"
            ),
            {"u": row.id, "r": row.revision, "h": keyed_hash(token), "n": now, "e": expires_at, "p": version.revision},
        ).scalar_one()
        audit.record(
            db,
            Actor("service", f"supplier-portal:{row.id}"),
            "supplier_portal.login",
            "supplier_portal_session",
            session_id,
            rule_version=str(version.revision),
        )
        db.commit()
    return PortalSession(token=token, expires_at=expires_at)


def authenticate(request: Request) -> Iterator[PortalContext]:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise _session_error()
    if token.count(".") == 1:
        yield from _authenticate_order(request, token)
        return
    try:
        claims = jwt.decode(
            token,
            get_settings().jwt_secret,
            algorithms=[tokens.ALGORITHM],
            audience=AUDIENCE,
            options={"verify_exp": False, "require": ["exp", "tenant", "jti"]},
        )
    except jwt.PyJWTError:
        raise _session_error() from None
    tenant = claims["tenant"]
    if not isinstance(tenant, str) or routing._tenant_state(tenant) != "live":
        raise _session_error()
    now = business_now()
    with Session(routing.engine_for(tenant)) as db:
        row = db.execute(
            text(
                "select u.id as user_id, u.supplier_code, u.contact_id, u.canonical_email, p.id as session_id "
                "from supplier_portal_session p join supplier_portal_user u on u.id = p.user_id "
                "join supplier_contact c on c.id = u.contact_id and c.supplier_code = u.supplier_code "
                "join supplier s on s.code = u.supplier_code "
                "where p.token_hash = :h and p.revoked_at is null and p.expires_at > :now "
                "and p.principal_revision = u.revision and u.enabled and lower(trim(c.email)) = u.canonical_email "
                "and s.status = 'active' for share of u, c"
            ),
            {"h": keyed_hash(token), "now": now},
        ).first()
        if row is None:
            raise _session_error()
        version = policy_for(db, now.astimezone(IST).date())
        yield PortalContext(
            db, tenant, row.supplier_code, row.contact_id, row.canonical_email, row.user_id, row.session_id, version
        )


def count_upload(ctx: PortalContext, now: datetime) -> None:
    # Use an independent transaction so even an unparseable upload consumes a hit.
    with Session(ctx.db.get_bind()) as db:
        ratelimit.take_portal(
            db,
            [f"upload:{ctx.supplier}:{ctx.session_id}"],
            ctx.policy.upload_limit,
            ctx.policy.upload_window_seconds,
            now,
            ctx.actor,
            ctx.policy_version.revision,
        )


def logout(ctx: PortalContext, now: datetime) -> None:
    if ctx.order_link is not None:
        audit.record(ctx.db, ctx.actor, "supplier_portal.order_logout", "supplier_order_session", ctx.session_id)
        ctx.db.commit()
        return
    changed = ctx.db.execute(
        text("update supplier_portal_session set revoked_at = :now where id = :id and revoked_at is null returning id"),
        {"now": now, "id": ctx.session_id},
    ).scalar()
    if changed:
        audit.record(ctx.db, ctx.actor, "supplier_portal.logout", "supplier_portal_session", changed)
    ctx.db.commit()
