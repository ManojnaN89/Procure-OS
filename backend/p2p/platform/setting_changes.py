"""Changes to the company's controls (D60): rules, rule versions, policies and tolerances, automation, roles,
permissions, limits, whether a person may log in and who their manager is. An administrator with the permission applies
a change in one action: it takes effect at once (a future-dated version governs from its date), the setup history and
the audit log record it, and a short email to the director is queued in the same transaction. No second administrator
approves it; the change of control is visible after the fact instead.

Each kind of change has one handler that checks the change and, when told to, writes it. `submit` previews the change
inside a savepoint, locks the setting, then previews it again to see what the previous writer committed. It only writes
if the values differ. Nobody changes their own access, roles, limits or manager.

The maker-checker proposals of D-22 (`ACTION`) are retired: old rows stay readable, none is executed again.
"""

import json
import logging
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import audit, notifications, outbox, permissions, proposals, routing, tenants, worker
from p2p.platform.sod import Actor

log = logging.getLogger(__name__)
ACTION = "setup.change"  # the retired maker-checker proposal (D-22): read for history, never executed again
EXPIRE_JOB = "setup_change_expire"
EXPIRES_AFTER = timedelta(days=7)
RETIRED = "control changes apply at once since D60; nothing waits for a second administrator"

# Kept for old readers during the rollout: who approved a change. Always None for a change applied at once.
APPROVED_BY: ContextVar[str | None] = ContextVar("setup_change_approved_by", default=None)
# While `submit` applies a change: the setup history rows it wrote (the first is the change's id and carries its email).
_WRITTEN: ContextVar[list[int] | None] = ContextVar("setup_change_written", default=None)
_EFFECTIVE: ContextVar[str | None] = ContextVar("setup_change_effective", default=None)  # a version's start, if any

SECRET_KEYS = ("password", "secret", "token", "credential", "api_key")


@dataclass(frozen=True)
class Change:
    """What a change does: the setting it touches (area and key, as in the setup history), from what, to what."""

    area: str
    key: str
    old: Any
    new: Any
    result: dict[str, Any] = field(default_factory=dict)  # what the screen gets back once it is applied
    person: int | None = None  # the login whose own access, roles, limits or manager it changes


Handler = Callable[[Session, Actor, dict[str, Any], str, bool], Change]
HANDLERS: dict[str, tuple[str, Handler]] = {}  # kind -> (permission to make it, handler)


def _json(value: Any) -> Any:
    """Plain JSON as the history keeps it (amounts as text, never as floats)."""
    return json.loads(json.dumps(value, default=str))


def handler(kind: str, permission: str) -> Callable[[Handler], Handler]:
    def wrap(fn: Handler) -> Handler:
        HANDLERS[kind] = (permission, fn)
        return fn

    return wrap


def _tenant(db: Session, tenant: str | None) -> str:
    slug = tenant or tenants.slug_of(str(db.get_bind().engine.url.database or ""))
    if not slug:
        raise HTTPException(400, "a control change needs a company")
    return slug


def submit(
    db: Session, maker: Actor, kind: str, args: dict[str, Any], reason: str, *, tenant: str | None = None
) -> dict[str, Any]:
    """Check the change and apply it at once. Raises the handler's HTTP error (403, 404, 409, 422).

    Returns {status: applied, area, key, old, new, change_id, result} with the handler's result also at the top level
    (what the screens read before D60); an identical change returns status unchanged and no change id."""
    slug = _tenant(db, tenant)
    reason = (reason or "").strip()
    if not reason:
        raise HTTPException(422, "a reason is needed")
    permission, fn = HANDLERS[kind]
    if maker.kind == "user" and not permissions.can_anywhere(db, int(maker.id), permission):
        raise permissions.refusal(permission, None, None)
    change = _check(db, fn, maker, args, reason)
    if change.person is not None and str(change.person) == maker.id:
        raise HTTPException(403, "you cannot change your own access, roles or limits; another administrator has to")
    _lock(db, change)
    change = _check(db, fn, maker, args, reason)
    if change.old == change.new:
        return _answer("unchanged", change, None)
    written = _WRITTEN.set([])
    effective = _EFFECTIVE.set(str(args["effective_from"]) if args.get("effective_from") else None)
    try:
        change = fn(db, maker, args, reason, True)
        ids = list(_WRITTEN.get() or [])
    finally:
        _WRITTEN.reset(written)
        _EFFECTIVE.reset(effective)
    db.commit()  # most handlers commit their own write; this covers the rest
    outbox_send(db, slug, ids[:1])
    return _answer("applied", change, ids[0] if ids else None)


def _answer(status: str, change: Change, change_id: int | None) -> dict[str, Any]:
    result = _json(change.result)
    return {
        **result,
        "status": status,
        "area": change.area,
        "key": change.key,
        "old": _json(change.old),
        "new": _json(change.new),
        "change_id": change_id,
        "result": result,
    }


WHOLE_SET = {"tolerance": "the tolerances"}  # the tolerances are versioned as one set (owner decision 10, 22 Nov 2026)


def _lock(db: Session, change: Change) -> None:
    """One writer at a time per setting (per set for the tolerances), to the end of the transaction."""
    key = change.area if change.area in WHOLE_SET else f"{change.area}:{change.key}"
    db.execute(text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"setup:{key}"})


def _check(db: Session, fn: Handler, maker: Actor, args: dict[str, Any], reason: str) -> Change:
    """Run the handler's checks inside a savepoint that is always undone, so the transaction (and any lock the caller
    holds) is left as it was."""
    savepoint = db.begin_nested()
    try:
        return fn(db, maker, args, reason, False)
    finally:
        savepoint.rollback()


# ---- the history and the director's email --------------------------------------------------------------------------


def history(db: Session, actor: Actor, area: str, key: str, old: Any, new: Any, reason: str) -> int:
    """The setup history row of an applied change, and its email to the director, in the caller's transaction. A
    change `submit` applies may write several rows (one per tolerance value): the first carries the one email."""
    change_id = int(
        db.execute(
            text(
                "insert into setup_change (by_user, area, key, old_value, new_value, reason, approved_by) "
                "values (:u, :a, :k, cast(:o as jsonb), cast(:n as jsonb), :r, :ap) returning id"
            ),
            {
                "u": actor.id, "ap": APPROVED_BY.get(), "a": area, "k": key,
                "o": json.dumps(old, default=str), "n": json.dumps(new, default=str), "r": reason,
            },
        ).scalar_one()
    )  # fmt: skip
    written = _WRITTEN.get()
    if written is None or not written:
        _queue_notice(db, change_id, actor, area, key, old, new, reason)
    if written is not None:
        written.append(change_id)
    return change_id


def record_applied(
    db: Session,
    actor: Actor,
    *,
    tenant: str | None,
    area: str,
    key: str,
    old: Any,
    new: Any,
    reason: str,
    audit_action: str | None = None,
) -> int:
    """For a settings writer that owns its validation (other steps): the history row, the audit row and the director's
    email, in the caller's transaction (the caller commits). Returns the history id."""
    _tenant(db, tenant)
    change_id = history(db, actor, area, key, old, new, reason)
    audit.record(
        db, actor, audit_action or f"setup.{area}", area, key, before=_safe(old), after=_safe(new), reason=reason
    )
    return change_id


def _safe(value: Any) -> Any:
    """A value as the email and the audit log may show it: no password or key, an account number by its last digits."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            name = str(k).lower()
            if any(s in name for s in SECRET_KEYS):
                out[k] = "(hidden)"
            elif "account_no" in name and v:
                out[k] = f"****{str(v)[-4:]}"
            else:
                out[k] = _safe(v)
        return out
    if isinstance(value, list):
        return [_safe(v) for v in value]
    return value


def director(db: Session) -> tuple[str, str] | None:
    """The director the company's change emails go to: the person the approver role `director` names by designation,
    else anyone active whose designation says director, else the head of the organisation (the active person with no
    manager). (email, name), or None when there is nobody with an email."""
    row = db.execute(
        text(
            "select o.email, o.name from org_user o where coalesce(o.active, true) and o.email is not null and ("
            " o.designation in (select value from approver_role where role = 'director' and source = 'designation')"
            " or lower(o.designation) like '%director%' or coalesce(o.manager_code, '') = '') "
            "order by coalesce(o.designation in (select value from approver_role where role = 'director'), false) desc, "
            "coalesce(lower(o.designation) like '%director%', false) desc, o.code limit 1"
        )
    ).first()
    return (str(row[0]), str(row[1] or row[0])) if row else None


def _effective(new: Any) -> str | None:
    if _EFFECTIVE.get():
        return _EFFECTIVE.get()
    if isinstance(new, dict):
        for k in ("effective_from", "from"):
            if new.get(k):
                return str(new[k])
    return None


def _words(value: Any) -> str:
    plain = _json(_safe(value))
    if isinstance(plain, dict) and set(plain) == {"value"}:
        plain = plain["value"]
    return "(none)" if plain in (None, "", {}) else json.dumps(plain) if not isinstance(plain, str) else plain


def _actor_name(db: Session, actor: Actor) -> str:
    if actor.kind == "user" and str(actor.id).isdigit():
        name = db.execute(text("select display_name from user_profile where user_id = :u"), {"u": int(actor.id)})
        found = name.scalar()
        if found:
            return str(found)
    return f"{actor.kind} {actor.id}"


def _queue_notice(
    db: Session, change_id: int, actor: Actor, area: str, key: str, old: Any, new: Any, reason: str
) -> None:
    """Queue the change's email to the director, keyed by the change id; with no director, a notice waiting to be
    sent again (shown in the setup history and sent once a director is set up)."""
    found = director(db)
    if found is None:
        db.execute(
            text(
                "insert into setup_change_notice (change_id, status, problem) values (:c, 'no_director', :p) "
                "on conflict (change_id) do nothing"
            ),
            {"c": change_id, "p": "The change email is waiting for an active contact with an email address"},
        )
        return
    email, name = found
    what = f"{area.replace('_', ' ')} {key}".strip()
    lines = [
        f"{_actor_name(db, actor)} changed {what}.",
        f"From: {_words(old)}",
        f"To: {_words(new)}",
        *([f"Effective from: {eff}"] if (eff := _effective(_json(new))) else []),
        f"Reason: {reason}",
        f"Change {change_id} in the setup history.",
    ]
    message_id = outbox.queue_email(
        db,
        to=email,
        subject=notifications.short_subject(f"Setting changed: {what}"),
        body="\n".join(lines),
        linked_type="setup_change",
        linked_ref=str(change_id),
    )
    db.execute(
        text(
            "insert into setup_change_notice (change_id, status, message_id, director) values (:c, 'queued', :m, :d) "
            "on conflict (change_id) do update set status = 'queued', message_id = :m, director = :d, problem = null, "
            "updated_at = now()"
        ),
        {"c": change_id, "m": message_id, "d": name},
    )


def retry_notices(db: Session, tenant: str) -> int:
    """Send the change emails that waited for a director, now that one may be set up. The same change id each time;
    no setting is edited again. Commits; returns how many were queued."""
    _tenant(db, tenant)
    if director(db) is None:
        return 0
    waiting = db.execute(
        text(
            "select c.id, c.by_user, c.area, c.key, c.old_value, c.new_value, c.reason from setup_change_notice n "
            "join setup_change c on c.id = n.change_id where n.status = 'no_director' order by c.id"
        )
    ).all()
    for r in waiting:
        who = Actor("user" if str(r[1]).isdigit() else "service", str(r[1]))
        _queue_notice(db, int(r[0]), who, str(r[2]), str(r[3]), r[4], r[5], str(r[6]))
    db.commit()
    queued = [
        str(m[0])
        for m in db.execute(
            text("select message_id from setup_change_notice where change_id = any(:i) and message_id is not null"),
            {"i": [int(r[0]) for r in waiting]},
        )
    ]
    if queued:
        outbox.send_now(tenant, queued, engine=db.get_bind().engine)
    return len(waiting)


def outbox_send(db: Session, tenant: str, change_ids: list[int]) -> None:
    """After the commit: send the change's email now (the outbox job is the safety net when the mail server is down)."""
    if not change_ids:
        return
    ids = [
        str(r[0])
        for r in db.execute(
            text("select message_id from setup_change_notice where change_id = any(:i) and message_id is not null"),
            {"i": change_ids},
        )
    ]
    if ids:
        try:
            outbox.send_now(tenant, ids, engine=db.get_bind().engine)
        except Exception:  # noqa: BLE001 - the change is applied; the email job retries the same message
            log.warning(
                "could not send the email of setting changes %s at once; the email job retries",
                change_ids,
                exc_info=True,
            )


# ---- the retired maker-checker proposals ----------------------------------------------------------------------------

proposals.retire(ACTION, RETIRED)


@proposals.executor(ACTION)
def _refuse(db: Session, payload: dict[str, Any], approver: Actor) -> dict[str, Any]:
    """A retired setup proposal never runs, from any API."""
    raise ValueError(RETIRED)


def pending(db: Session, now: datetime | None = None) -> list[dict[str, Any]]:
    """Nothing waits for a second administrator any more (D60): retired proposals are not listed as waiting."""
    return []


@worker.register(EXPIRE_JOB)
def _expire(ctx: worker.JobContext) -> None:
    """A job queued before D60 for a proposal that may still be waiting: it expires, nothing is applied."""
    with Session(routing.engine_for(ctx.tenant)) as db:
        proposals.expire_due(db, ctx.now, action=ACTION)
