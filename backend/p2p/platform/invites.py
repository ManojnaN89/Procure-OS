"""Account invitations. The control database serialises resend and acceptance for each login."""

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_now
from p2p.platform import audit, company_state, outbox, public_url, routing, tenants, users
from p2p.platform.control_models import AppUser
from p2p.platform.link_pages import Refused
from p2p.platform.signing import SignatureError, Signer
from p2p.platform.sod import Actor, user

LIFETIME = timedelta(hours=72)
SIGNER = Signer("user-invitation")
UNAVAILABLE = "This invitation is no longer valid. Ask your administrator for a fresh invitation."
EXPIRED = "This invitation has expired. Ask your administrator for a fresh invitation."


@dataclass(frozen=True)
class InviteLink:
    slug: str
    user_id: int
    digest: str


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def statuses(slug: str) -> dict[int, str]:
    with tenants.control_session() as control:
        result = control.execute(
            text(
                "select u.id, case when not u.active then 'Inactive' "
                "when i.user_id is null or i.accepted_at is not null then 'Active' "
                "when i.expires_at > :now then 'Invited' else 'Expired' end "
                "from app_user u join tenant t on t.id = u.tenant_id "
                "left join user_invite i on i.user_id = u.id "
                "where t.slug = :s and u.provisioned_at is not null"
            ),
            {"s": slug, "now": business_now()},
        )
        return {row.id: row[1] for row in result}


def _lookup(control: Session, slug: str, uid: int, *, lock: bool = False) -> Any:
    query = (
        "select u.email, i.digest, i.expires_at, i.accepted_at, t.name, t.state "
        "from user_invite i join app_user u on u.id = i.user_id join tenant t on t.id = u.tenant_id "
        "where t.slug = :s and t.active and u.id = :u and u.active and u.provisioned_at is not null"
    )
    if lock:
        query += " for update of u, i for share of t"
    return control.execute(text(query), {"s": slug, "u": uid}).first()


def send(slug: str, uid: int, actor: Actor, *, resend: bool = False, reason: str = "") -> str:
    """Queue an invitation to the account's own address. Repeated initial sends keep the first invitation."""
    with tenants.control_session() as control:
        row = _lookup(control, slug, uid, lock=True)
        if row is None or (row.accepted_at is not None and resend):
            raise Refused(404, "No pending invitation for this person.")
        if row.accepted_at is not None:
            return "Active"
        if row.digest and not resend:
            return "Invited" if row.expires_at > business_now() else "Expired"
        if company_state.is_closed(slug):
            raise Refused(403, company_state.NOT_TAKING_ACTIONS)
        expires = business_now() + LIFETIME
        token = SIGNER.sign([slug, uid, secrets.token_urlsafe(32)])
        url = public_url.url(f"/#/invite?token={token}")
        action = "invite.resend" if resend else "invite.send"
        details = {"tenant": slug, "expires_at": expires}
        with Session(routing.engine_for(slug)) as db:
            outbox.queue_email(
                db,
                to=row.email,
                subject="Your ProcureOS invitation",
                body=f"You have been invited to join {row.name} on ProcureOS. The link expires in 72 hours.",
                secret=f"\n\nSet your password: {url}",
                linked_type="user_invite",
                linked_ref=str(uid),
                user_id=uid,
            )
            audit.record(db, actor, action, "user", uid, after=details, reason=reason)
            db.commit()
        control.execute(
            text("update user_invite set digest = :d, expires_at = :e where user_id = :u"),
            {"u": uid, "d": _digest(token), "e": expires},
        )
        audit.record(control, actor, action, "user", uid, after=details, reason=reason)
        control.commit()
    return "Invited"


def read(token: str) -> InviteLink:
    """Establish signed tenant context before opening a control session."""
    if len(token) > 512:
        raise Refused(400, UNAVAILABLE)
    try:
        slug, uid, nonce = SIGNER.read(token)
        if not isinstance(slug, str) or type(uid) is not int or not isinstance(nonce, str):
            raise ValueError
    except (SignatureError, ValueError):
        raise Refused(400, UNAVAILABLE) from None
    return InviteLink(slug, uid, _digest(token))


def _verify(control: Session, link: InviteLink, *, lock: bool = False) -> None:
    row = _lookup(control, link.slug, link.user_id, lock=lock)
    if row is None or row.accepted_at is not None or not row.digest or not hmac.compare_digest(row.digest, link.digest):
        raise Refused(400, UNAVAILABLE)
    if row.expires_at <= business_now():
        raise Refused(410, EXPIRED)
    if refused := company_state.allows_sign_in(link.slug, link.user_id, state=row.state):
        raise Refused(403, refused)


def check(token: str) -> None:
    link = read(token)
    with tenants.control_session() as control:
        _verify(control, link)


def accept(control: Session, link: InviteLink, password: str) -> tuple[AppUser, str]:
    """Consume the invite and set the hash. The sign-in service commits these with the new session."""
    _verify(control, link, lock=True)
    slug, uid = link.slug, link.user_id
    if len(password) > 1024:
        raise Refused(422, "Choose a password of at most 1024 characters.")
    try:
        hashed = users.password_hash(password)
    except ValueError as exc:
        raise Refused(422, str(exc)) from None
    account = control.get(AppUser, uid)
    assert account is not None  # the locked invitation belongs to this account
    with Session(routing.engine_for(slug)) as db:
        role = db.execute(text("select role from user_profile where user_id = :u"), {"u": uid}).scalar_one_or_none()
        if role is None:
            raise Refused(400, UNAVAILABLE)
        audit.record(db, user(uid), "invite.accept", "user", uid, after={"tenant": slug})
        db.commit()
    now = business_now()
    account.password_hash = hashed
    account.failed_attempts = 0
    account.locked_until = None
    control.execute(
        text("update user_invite set accepted_at = :n, digest = null where user_id = :u"), {"n": now, "u": uid}
    )
    audit.record(control, user(uid), "invite.accept", "user", uid, after={"tenant": slug})
    return account, str(role)
