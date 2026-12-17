"""An approver who will be away names a deputy for a date range; approvals that open in that range go to the deputy.

A row in the delegation table (the same table the master data loads). The chain is turned into people when a request is
submitted, and each later step checks again when it opens (approvals/rules.py deputy_on), so a deputy named after a
request was submitted still gets the steps that open while the approver is away. The deputy must be able to approve, and
never decides a request they raised themselves (workflow checks that at every decision).

A deputy named for a range that has started also takes the requests already waiting with the approver: when they are
named (workflow.bind_deputy), and when they first act on one (workflow `_stand_in`, for a range that started later).

A deputy also stands in for the store check and for a draft request, but only for the work the delegation names
(`covers`: approvals, stock_check, draft_requests) and only while it runs. They act with the delegator's roles, so the
delegator's location and department limit what they may do, and the audit row keeps the person the work was for.
"""

from collections.abc import Iterable
from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import workflow
from p2p.formulas.calendar import business_today
from p2p.platform import audit, notifications, permissions, setting_changes
from p2p.platform.sod import Actor

# what a deputy can be named for; a row made before this existed stands in for approvals (migration 0226)
APPROVALS, STOCK_CHECK, DRAFT_REQUESTS = "approvals", "stock_check", "draft_requests"
COVERS = (APPROVALS, STOCK_CHECK, DRAFT_REQUESTS)
# the permission the deputy must hold to stand in for each kind of work
NEEDS = {APPROVALS: "request.approve", STOCK_CHECK: "material.manage", DRAFT_REQUESTS: "request.create"}
WORDS = {APPROVALS: "approve requests", STOCK_CHECK: "run the store check", DRAFT_REQUESTS: "raise requests"}


class DeputyError(Exception):
    """The deputy cannot be named (unknown person, oneself, dates the wrong way round, cannot do the work)."""


def _me(db: Session, user_id: int) -> str:
    me = workflow.org_code_of(db, user_id)
    if me is None:
        raise DeputyError("this login is not linked to a person in the organisation")
    return me


def _covers(given: Iterable[str] | None) -> tuple[str, ...]:
    asked = tuple(dict.fromkeys(str(c).strip() for c in (given or (APPROVALS,)) if str(c).strip()))
    if not asked:
        asked = (APPROVALS,)
    unknown = [c for c in asked if c not in COVERS]
    if unknown:
        raise DeputyError(f"a deputy stands in for {', '.join(COVERS)}, not {', '.join(unknown)}")
    return asked


def _and(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _record_change(
    db: Session,
    user_id: int,
    delegation_id: int,
    action: str,
    *,
    reason: str | None,
    actor: Actor | None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> list[int]:
    audit.record(
        db, actor or Actor("user", str(user_id)), action, "delegation", delegation_id,
        before=before, after=after, reason=reason,
    )  # fmt: skip
    if actor is None:
        return []

    def names(value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        return {
            "person": workflow.name_of(db, value["from"]),
            "deputy": workflow.name_of(db, value["to"]),
            "start": value["start"],
            "end": value["end"],
            "work": [WORDS.get(cover, cover) for cover in value.get("covers", ())],
        }

    return [setting_changes.history(db, actor, "deputy", str(user_id), names(before), names(after), reason or "")]


def name_deputy(
    db: Session,
    tenant: str,
    user_id: int,
    deputy: str,
    start: date,
    end: date,
    reason: str | None = None,
    *,
    covers: Iterable[str] | None = None,
    actor: Actor | None = None,
) -> int:
    """Name a deputy from `start` to `end` (both included) for the work named. Returns the delegation's id."""
    me = _me(db, user_id)
    work = _covers(covers)
    if deputy == me:
        raise DeputyError("a deputy is someone else")
    if end < start:
        raise DeputyError("the last day comes before the first")
    if start < business_today():
        raise DeputyError("a deputy starts today or later")
    if actor is not None:
        unavailable = [w for w in work if not permissions.can_anywhere(db, user_id, NEEDS[w])]
        if unavailable:
            raise DeputyError(f"{workflow.name_of(db, me)} cannot {_and([WORDS[w] for w in unavailable])}")
    if not db.execute(text("select 1 from org_user where code = :c and active"), {"c": deputy}).first():
        raise DeputyError(f"there is no active person {deputy}")
    login = notifications.login_of(db, tenant, deputy)
    missing = [w for w in work if login is None or not permissions.can_anywhere(db, login, NEEDS[w])]
    if missing:
        raise DeputyError(
            f"{workflow.name_of(db, deputy)} cannot {_and([WORDS[w] for w in missing])}, so cannot stand in"
        )
    params = {"f": me, "t": deputy, "s": start, "e": end, "c": list(work)}
    if actor is not None:
        # Serialise repeated setup requests for the same person.
        db.execute(text("select 1 from org_user where code = :f for update"), {"f": me})
        existing = db.execute(
            text(
                "select id from delegation where from_user = :f and to_user = :t and start_date = :s and end_date = :e "
                "and covers @> cast(:c as text[]) and cast(:c as text[]) @> covers order by id limit 1"
            ),
            params,
        ).scalar()
        if existing is not None:
            return int(existing)
    new_id = int(
        db.execute(
            text(
                "insert into delegation (from_user, to_user, start_date, end_date, reason, covers) "
                "values (:f, :t, :s, :e, :r, cast(:c as text[])) returning id"
            ),
            {**params, "r": (reason or "").strip() or None},
        ).scalar_one()
    )
    changes = _record_change(
        db, user_id, new_id, "delegation.create", actor=actor, reason=reason,
        after={"from": me, "to": deputy, "start": start.isoformat(), "end": end.isoformat(), "covers": list(work)},
    )  # fmt: skip
    db.commit()
    setting_changes.outbox_send(db, tenant, changes)
    workflow.notify_person(
        db, tenant, deputy, "approval", f"{workflow.name_of(db, me)} named you deputy",
        f"From {start:%d %b %Y} to {end:%d %b %Y}, {_and([WORDS[w] for w in work])} for {workflow.name_of(db, me)} "
        f"come to you.",
    )  # fmt: skip
    if APPROVALS in work and start <= business_today():  # requests already waiting with the approver move over
        workflow.bind_deputy(db, tenant, me)
    return new_id


def stands_in_for(db: Session, user_id: int, *, cover: str, on: date | None = None) -> set[str]:
    """The people whose deputy this login is today for this kind of work (usually none, or one)."""
    me = workflow.org_code_of(db, user_id)
    if me is None or cover not in COVERS:
        return set()
    return {
        str(row[0])
        for row in db.execute(
            text(
                "select from_user from delegation where to_user = :me and :cover = any(covers) "
                "and start_date <= :d and (end_date is null or end_date >= :d) order by start_date desc, id desc"
            ),
            {"me": me, "cover": cover, "d": on or business_today()},
        )
    }


def acting_for(db: Session, tenant: str, user_id: int, person: str, cover: str, *, on: date | None = None) -> bool:
    """Whether this login may act today as that person's deputy for this kind of work."""
    return person in stands_in_for(db, user_id, cover=cover, on=on)


def authorise(
    db: Session,
    tenant: str,
    user_id: int,
    action: str,
    *,
    cover: str,
    location: str | None = None,
    department: str | None = None,
    on: date | None = None,
) -> str | None:
    """Who lets this login do this action here: None for their own roles, else the person they stand in for today.

    A deputy acts with the delegator's roles, so the delegator's scope is what is checked. Raises 403 when neither the
    person nor a delegation reaches the action.
    """
    if permissions.can(db, user_id, action, location=location, department=department):
        return None
    for person in sorted(stands_in_for(db, user_id, cover=cover, on=on)):
        login = notifications.login_of(db, tenant, person)
        if login is not None and permissions.can(db, login, action, location=location, department=department):
            return person
    raise permissions.refusal(action, location, department)


def candidates(db: Session, user_id: int) -> list[dict[str, Any]]:
    """The people one could name (the server still checks that the one chosen may approve)."""
    me = _me(db, user_id)
    return [
        dict(r)
        for r in db.execute(
            text("select code, name from org_user where active and code <> :me order by name"), {"me": me}
        ).mappings()
    ]


def mine(db: Session, user_id: int) -> list[dict[str, Any]]:
    """The deputies this person has named that are not over yet, and what each stands in for."""
    return [{key: value for key, value in row.items() if key != "from_user"} for row in current(db, _me(db, user_id))]


def current(db: Session, person_code: str | None = None) -> list[dict[str, Any]]:
    """The date ranges still in force or due to start, restricted to one person when supplied."""
    return [
        {
            **dict(r),
            "covers": list(r["covers"] or ()),
            "start_date": r["start_date"].isoformat(),
            "end_date": r["end_date"] and r["end_date"].isoformat(),
        }
        for r in db.execute(
            text(
                "select d.id, d.from_user, d.to_user, u.name as to_name, d.start_date, d.end_date, d.reason, d.covers "
                "from delegation d left join org_user u on u.code = d.to_user "
                "where (cast(:me as text) is null or d.from_user = :me) "
                "and (d.end_date is null or d.end_date >= :today) order by d.start_date, d.id"
            ),
            {"me": person_code, "today": business_today()},
        ).mappings()
    ]


def remove(
    db: Session,
    user_id: int,
    delegation_id: int,
    *,
    actor: Actor | None = None,
    tenant: str = "",
    reason: str | None = None,
) -> None:
    """Take back a deputy one named (steps already given to the deputy stay with them)."""
    me = _me(db, user_id)
    row = (
        db.execute(
            text("select * from delegation where id = :i and from_user = :me for update"),
            {"i": delegation_id, "me": me},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise DeputyError("no such deputy of yours")
    db.execute(text("delete from delegation where id = :i"), {"i": delegation_id})
    changes = _record_change(
        db, user_id, delegation_id, "delegation.remove", actor=actor, reason=reason,
        before={
            "from": me, "to": row["to_user"], "start": str(row["start_date"]),
            "end": str(row["end_date"]), "covers": list(row["covers"] or ()),
        },
    )  # fmt: skip
    db.commit()
    setting_changes.outbox_send(db, tenant, changes)
