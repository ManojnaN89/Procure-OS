"""Human confirmation: a proposal is a sensitive action that waits for an allowed person.

Services and agents never run these actions themselves. They create a proposal. A person with the right permission
approves it (optionally after editing the payload) or rejects it. Approving runs the registered executor, which goes
through the normal service, after the same permission, limit and segregation-of-duties checks as any other approval.
Always a person: payment runs, releasing a payment block, accepting a price variance, approvals above a limit. Whether
other actions may skip this step is decided by the autonomy gate, not here. Some actions are no longer proposals
(`retire`): control changes apply at once (D60), the purchase manager activates a supplier and Finance makes a bank
account live, each alone and logged (D61); their old proposals stay readable and are never run.
"""

import json
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from p2p.platform import audit, permissions, sod
from p2p.platform.sod import Actor


class ProposalError(Exception):
    pass


class StaleError(ProposalError):
    """What a proposal was made for changed before it was decided; the proposal must be asked for again."""


class RetiredError(ProposalError):
    """The proposal's action no longer waits for a person (D60, D61): an old row is read, never executed."""


RETIRED: dict[str, str] = {}  # action -> why it is no longer decided here


def retire(action: str, why: str) -> None:
    """An action that applies at once now: its old proposals stay readable and are never approved or run."""
    RETIRED[action] = why


@dataclass(frozen=True)
class ProposalRef:
    id: int
    action: str
    status: str
    payload: dict[str, Any]
    proposed_by_type: str = "user"
    proposed_by_id: str = ""
    proposed_for: str | None = None


Executor = Callable[[Session, dict[str, Any], Actor], dict[str, Any] | None]
EXECUTORS: dict[str, Executor] = {}


Closer = Callable[[Session, int, dict[str, Any], Actor], None]
CLOSERS: dict[str, Closer] = {}  # what a proposal's action does when it ends rejected or expired (9.3.3)


def closer(action: str) -> Callable[[Closer], Closer]:
    """Register what happens to the document when a proposal of this action is rejected or expires (block 9's excess
    acceptance goes back to waiting; later blocks register payment runs and short closes)."""

    def wrap(fn: Closer) -> Closer:
        CLOSERS[action] = fn
        return fn

    return wrap


Guard = Callable[[Session, dict[str, Any], Actor], None]
GUARDS: dict[str, Guard] = {}
# What a guard may raise that is not the action's refusal. Guards raise their own area's error class (many of them), so
# the faults are named here rather than each area's refusals.
FAULTS = (DBAPIError, TypeError, AttributeError, NameError, LookupError, AssertionError, ArithmeticError)

# After a decision: what to tell the asker (a release's outcome, block 11). Runs in the same transaction as the result.
AfterExecution = Callable[[Session, "ProposalRef", str, dict[str, Any] | None, Actor], None]
AFTER_EXECUTION: dict[str, AfterExecution] = {}
Rejected = Callable[[Session, "ProposalRef", Actor, str], None]
REJECTED: dict[str, Rejected] = {}

# While an executor runs: the proposal's id and who proposed it (an executor that records the maker reads it here).
RUNNING: ContextVar[tuple[int, Actor] | None] = ContextVar("proposal_running", default=None)


def executor(action: str) -> Callable[[Executor], Executor]:
    def wrap(fn: Executor) -> Executor:
        EXECUTORS[action] = fn
        return fn

    return wrap


def guard(action: str) -> Callable[[Guard], Guard]:
    """Checks an action needs on the approver beyond permission and limit (who the rule names, segregation of duties).
    They run before the decision is claimed, so a refused person leaves the proposal waiting for the right one."""

    def wrap(fn: Guard) -> Guard:
        GUARDS[action] = fn
        return fn

    return wrap


def after_execution(action: str) -> Callable[[AfterExecution], AfterExecution]:
    """Register what to do once an action has run (or failed): the asker is told the outcome."""

    def wrap(fn: AfterExecution) -> AfterExecution:
        AFTER_EXECUTION[action] = fn
        return fn

    return wrap


def rejected(action: str) -> Callable[[Rejected], Rejected]:
    """Register what to do when an action is rejected: the asker is told, with the reason."""

    def wrap(fn: Rejected) -> Rejected:
        REJECTED[action] = fn
        return fn

    return wrap


def propose(
    db: Session,
    proposer: Actor,
    *,
    action: str,
    summary: str,
    payload: dict[str, Any],
    required_permission: str,
    risk: str = "medium",
    document: str | None = None,
    value: Decimal | None = None,
    case_id: int | None = None,
    expires_at: datetime | None = None,
    commit: bool = True,
) -> int:
    """Record the proposal. Nothing is executed."""
    if action in RETIRED:
        raise RetiredError(f"'{action}' is no longer proposed: {RETIRED[action]}")
    pid = int(
        db.execute(
            text(
                "insert into proposal (action, summary, payload, proposed_by_type, proposed_by_id, proposed_for, risk, "
                "required_permission, document, value, case_id, expires_at) values (:a, :s, cast(:p as jsonb), :pt, :pi, "
                ":pf, :r, :rp, :d, :v, :c, :e) returning id"
            ),
            {
                "a": action,
                "s": summary,
                "p": json.dumps(payload, default=str),
                "pt": proposer.kind,
                "pi": proposer.id,
                "pf": proposer.acts_as,
                "r": risk,
                "rp": required_permission,
                "d": document,
                "v": value,
                "c": case_id,
                "e": expires_at,
            },
        ).scalar_one()
    )
    audit.record(
        db, proposer, "proposal.create", "proposal", pid, after={"action": action, "summary": summary, "value": value}
    )
    if commit:
        db.commit()
    return pid


def _load(db: Session, proposal_id: int) -> Any:
    row = db.execute(
        text(
            "select id, action, payload, proposed_by_type, proposed_by_id, proposed_for, required_permission, document, "
            "value, status, expires_at, execution, result from proposal where id = :i for update"
        ),
        {"i": proposal_id},
    ).first()
    if row is None:
        raise ProposalError(f"proposal {proposal_id} not found")
    return row


def approve(
    db: Session,
    proposal_id: int,
    user_id: int,
    *,
    edited_payload: dict[str, Any] | None = None,
    note: str | None = None,
    now: datetime | None = None,
) -> ProposalRef:
    """An allowed person approves, and the action runs exactly as it was proposed.

    An approver who changes the payload does not approve: the changed version becomes a new proposal by that person,
    which someone else decides (DF-04). The decision is claimed and committed before the action runs, so an action that
    commits part of its work, or fails half way, can never be run a second time by another approver (DF-28)."""
    now = now or datetime.now(UTC)
    p = _load(db, proposal_id)
    if p.action in RETIRED:
        db.rollback()
        raise RetiredError(f"proposal {proposal_id} is retired: {RETIRED[p.action]}")
    if p.status != "pending":
        db.rollback()
        raise ProposalError(f"proposal {proposal_id} is already {p.status}")
    if p.expires_at is not None and p.expires_at <= now:
        _set(db, proposal_id, "expired", None, now, "expired before a decision")
        raise ProposalError(f"proposal {proposal_id} has expired")
    proposer = Actor(p.proposed_by_type, p.proposed_by_id, p.proposed_for)
    approver = sod.user(user_id)
    _authorize(db, p, user_id, proposer)
    if edited_payload is not None and edited_payload != p.payload:
        return _replace(db, p, approver, edited_payload, now, note)

    run = EXECUTORS.get(p.action)
    if run is None:
        db.rollback()
        raise ProposalError(f"no executor registered for '{p.action}'")
    _guard(db, p, approver)
    _recommended(db, p, user_id, note, now)
    db.execute(
        text(
            "update proposal set status = 'approved', decided_by = :u, decided_at = :n, decision_note = :note where id = :i"
        ),
        {"u": user_id, "n": now, "note": note, "i": proposal_id},
    )
    audit.record(db, approver, "proposal.approved", "proposal", proposal_id, reason=note)
    db.commit()  # claimed: nobody else can approve it from here on
    return _run(db, p, run, approver, proposer, note)


# The only actions a company's own rule may approve without a person, and only when the proposal itself records that
# the rule found it inside the automatic limit (`payload.small.decider == "auto"`). Nothing a person calls reaches this.
BY_RULE = frozenset({"budget.adjust"})


def approve_by_rule(db: Session, proposal_id: int, rule_label: str, *, now: datetime | None = None) -> ProposalRef:
    """A proposal a company's own rule lets through without a person (a budget top-up inside the automatic limit): it is
    approved by the system under that rule, and the action runs exactly as proposed. The rule, not a person, is named in
    the decision."""
    now = now or datetime.now(UTC)
    p = _load(db, proposal_id)
    if p.status != "pending":
        db.rollback()
        raise ProposalError(f"proposal {proposal_id} is already {p.status}")
    if p.action not in BY_RULE or ((p.payload or {}).get("small") or {}).get("decider") != "auto":
        db.rollback()
        raise ProposalError(f"proposal {proposal_id} needs a person to decide it")
    run = EXECUTORS.get(p.action)
    if run is None:
        db.rollback()
        raise ProposalError(f"no executor registered for '{p.action}'")
    _set(db, proposal_id, "approved", None, now, f"Approved automatically under {rule_label}", commit=False)
    db.commit()
    proposer = Actor(p.proposed_by_type, p.proposed_by_id, p.proposed_for)
    return _run(db, p, run, audit.SYSTEM, proposer, f"Approved automatically under {rule_label}")


def retry(db: Session, proposal_id: int, user_id: int, *, note: str | None = None) -> ProposalRef:
    """An approved proposal whose action failed is run again, on purpose, by a person allowed to approve it: the same
    permission, limit, segregation-of-duties and action checks as approving. The retry is claimed and committed first,
    so two people never run it at once."""
    p = _load(db, proposal_id)
    if p.action in RETIRED:
        db.rollback()
        raise RetiredError(f"proposal {proposal_id} is retired: {RETIRED[p.action]}")
    if p.status != "approved" or p.execution != "failed":
        db.rollback()
        raise ProposalError(f"proposal {proposal_id} has no failed action to retry")
    run = EXECUTORS.get(p.action)
    if run is None:
        db.rollback()
        raise ProposalError(f"no executor registered for '{p.action}'")
    proposer = Actor(p.proposed_by_type, p.proposed_by_id, p.proposed_for)
    approver = sod.user(user_id)
    _authorize(db, p, user_id, proposer)
    _guard(db, p, approver)
    db.execute(text("update proposal set execution = null, result = null where id = :i"), {"i": proposal_id})
    audit.record(db, approver, "proposal.retry", "proposal", proposal_id, before={"result": p.result}, reason=note)
    db.commit()  # claimed: a second retry sees no failed action
    return _run(db, p, run, approver, proposer, note)


def _guard(db: Session, p: Any, approver: Actor) -> None:
    check = GUARDS.get(p.action)
    if check is None:
        return
    try:
        check(db, dict(p.payload), approver)
    except permissions.PermissionDenied:
        db.rollback()
        raise
    except StaleError:
        db.rollback()
        raise
    except FAULTS:  # a database error or a bug is not a refusal: it surfaces as itself
        db.rollback()
        raise
    except Exception as exc:  # the action's own refusal (segregation of duties, not the named person): a 403
        db.rollback()
        raise permissions.PermissionDenied(str(exc)) from None


def _run(db: Session, p: Any, run: Executor, approver: Actor, proposer: Actor, note: str | None) -> ProposalRef:
    """Run a claimed proposal's action and record how it went (ok, or failed with the error, for a retry)."""
    proposal_id = int(p.id)
    running = RUNNING.set((proposal_id, proposer))
    try:
        result = run(db, dict(p.payload), approver)
        execution = "ok"
        db.commit()
    except Exception as exc:  # noqa: BLE001 - the failure is recorded on the proposal and shown to the person
        db.rollback()
        result, execution = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}, "failed"
    finally:
        RUNNING.reset(running)
    db.execute(
        text("update proposal set execution = :x, result = cast(:r as jsonb) where id = :i"),
        {"x": execution, "r": json.dumps(result, default=str) if result is not None else None, "i": proposal_id},
    )
    audit.record(
        db, approver, f"proposal.executed_{execution}", "proposal", proposal_id, after={"result": result}, reason=note
    )
    tell = AFTER_EXECUTION.get(p.action)
    if tell is not None:
        tell(
            db,
            ProposalRef(
                proposal_id, p.action, "approved", dict(p.payload), p.proposed_by_type, str(p.proposed_by_id),
                p.proposed_for,
            ),
            execution,
            result,
            approver,
        )  # fmt: skip
    db.commit()
    return ProposalRef(
        proposal_id, p.action, "approved", dict(p.payload), p.proposed_by_type, str(p.proposed_by_id), p.proposed_for
    )


def _recommended(db: Session, p: Any, user_id: int, note: str | None, now: datetime) -> None:
    """A proposal made from an agent's recommendation (11a.2, 11a.3): its figures are checked again before anything
    runs. Changed figures close the proposal (a fresh recommendation is asked for) and stop the approval; otherwise the
    recommendation records who confirmed it, in the same transaction as the approval."""
    from p2p.agents import recommendations  # noqa: PLC0415 - agents build on this module

    if recommendations.KEY not in (p.payload or {}):
        return
    stale = recommendations.check_before_confirm(db, dict(p.payload), user_id)
    if stale is not None:
        why = f"the figures changed since this was recommended: {stale}; a fresh recommendation is being prepared"
        _set(db, p.id, "withdrawn", None, now, why)  # nobody can approve it on the old figures
        raise ProposalError(why)
    recommendations.on_decision(db, dict(p.payload), user_id, accepted=True, note=note)


def _replace(
    db: Session, p: Any, editor: Actor, payload: dict[str, Any], now: datetime, note: str | None
) -> ProposalRef:
    """The approver changed what was proposed: the original is closed and the changed version waits for someone else."""
    row = db.execute(text("select summary, risk, case_id, expires_at from proposal where id = :i"), {"i": p.id}).one()
    new_id = int(
        db.execute(
            text(
                "insert into proposal (action, summary, payload, proposed_by_type, proposed_by_id, proposed_for, risk, "
                "required_permission, document, value, case_id, expires_at) values (:a, :s, cast(:p as jsonb), :pt, :pi, "
                ":pf, :r, :rp, :d, :v, :c, :e) returning id"
            ),
            {
                "a": p.action, "s": f"{row[0]} (changed by the approver of proposal {p.id})",
                "p": json.dumps(payload, default=str), "pt": editor.kind, "pi": editor.id, "pf": editor.acts_as,
                "r": row[1], "rp": p.required_permission, "d": p.document, "v": p.value, "c": row[2], "e": row[3],
            },
        ).scalar_one()
    )  # fmt: skip
    why = f"changed before approval; the changed version is proposal {new_id}, for another person to decide"
    db.execute(
        text(
            "update proposal set status = 'rejected', decided_by = :u, decided_at = :n, decision_note = :w where id = :i"
        ),
        {"u": editor.id, "n": now, "w": why + (f". {note}" if note else ""), "i": p.id},
    )
    audit.record(
        db, editor, "proposal.replaced", "proposal", p.id, before=p.payload, after={"new": new_id}, reason=note
    )
    audit.record(
        db,
        editor,
        "proposal.create",
        "proposal",
        new_id,
        before={"replaces": p.id},
        after={"action": p.action, "payload": payload},
    )
    db.commit()
    return ProposalRef(new_id, p.action, "pending", payload)


def reject(db: Session, proposal_id: int, user_id: int, reason: str, *, now: datetime | None = None) -> None:
    """Rejecting needs the same permission as approving. A reason is required."""
    if not reason.strip():
        raise ProposalError("a reason is required to reject")
    p = _load(db, proposal_id)
    if p.status != "pending":
        db.rollback()
        raise ProposalError(f"proposal {proposal_id} is already {p.status}")
    if not permissions.can_anywhere(db, user_id, p.required_permission):
        db.rollback()
        raise permissions.PermissionDenied(f"role does not allow {p.required_permission}")
    from p2p.agents import recommendations  # noqa: PLC0415 - agents build on this module

    recommendations.on_decision(db, dict(p.payload or {}), user_id, accepted=False, note=reason)
    _set(db, proposal_id, "rejected", user_id, now or datetime.now(UTC), reason)
    _ended(db, proposal_id, str(p.action), dict(p.payload or {}), sod.user(user_id))
    tell = REJECTED.get(p.action)
    if tell is not None:
        tell(
            db,
            ProposalRef(
                proposal_id, p.action, "rejected", dict(p.payload), p.proposed_by_type, str(p.proposed_by_id),
                p.proposed_for,
            ),
            sod.user(user_id),
            reason,
        )  # fmt: skip
        db.commit()


def withdraw(
    db: Session, proposal_id: int, user_id: int | None, note: str, *, commit: bool = True, stale: bool = False
) -> None:
    """A proposal that is no longer needed (what it asked for was cancelled): it expires, and nobody has to decide it.
    A stale one (its figures moved before anyone decided) is closed as withdrawn.
    With `commit=False` it is part of the caller's transaction: nothing is committed or rolled back here."""
    p = _load(db, proposal_id)
    if p.status != "pending":
        if commit:
            db.rollback()
        return
    _set(db, proposal_id, "withdrawn" if stale else "expired", user_id, datetime.now(UTC), note, commit=commit)


def expire_due(db: Session, now: datetime | None = None, *, action: str | None = None) -> int:
    """Proposals past their expiry without a decision become expired (of one action only, when it is given)."""
    moment = now or datetime.now(UTC)
    rows = db.execute(
        text(
            "update proposal set status = 'expired', decided_at = :n where status = 'pending' and expires_at <= :n "
            "and (cast(:a as text) is null or action = :a) returning id, action, payload"
        ),
        {"n": moment, "a": action},
    ).all()
    for r in rows:
        audit.record(db, audit.SYSTEM, "proposal.expired", "proposal", r[0])
        _ended(db, int(r[0]), str(r[1]), dict(r[2] or {}), audit.SYSTEM)
    db.commit()
    return len(rows)


def _ended(db: Session, proposal_id: int, action: str, payload: dict[str, Any], actor: Actor) -> None:
    """The action's own end hook: the same transaction (a rejected excess goes back to waiting)."""
    fn = CLOSERS.get(action)
    if fn is not None:
        fn(db, proposal_id, payload, actor)


def _refusal(db: Session, p: Any, user_id: int, proposer: Actor) -> str | None:
    """Why this person may not decide the proposal (permission, limit, segregation of duties), or None."""
    if not permissions.can_anywhere(db, user_id, p.required_permission):
        return f"role does not allow {p.required_permission}"
    if p.value is not None and p.document and not permissions.within_limit(db, user_id, p.document, Decimal(p.value)):
        return f"value {p.value} is above the user's limit for {p.document}"
    try:
        sod.check_segregation({"requester": proposer}, "approver", sod.user(user_id))
    except sod.SegregationError as exc:
        return str(exc)
    return None


def _authorize(db: Session, p: Any, user_id: int, proposer: Actor) -> None:
    why = _refusal(db, p, user_id, proposer)
    if why is not None:
        db.rollback()
        raise permissions.PermissionDenied(why)


def may_decide(db: Session, p: Any, user_id: int) -> bool:
    """Whether approving this proposal would be allowed for this person now: what `approve` checks before it claims the
    decision (permission, limit, segregation of duties, the action's own guard), asked without changing anything."""
    if _refusal(db, p, user_id, Actor(p.proposed_by_type, p.proposed_by_id, p.proposed_for)) is not None:
        return False
    check = GUARDS.get(p.action)
    if check is None:
        return True
    try:
        check(db, dict(p.payload), sod.user(user_id))
    except StaleError:
        return True  # its figures moved: acting on it closes it, which is for anyone who holds the permission
    except FAULTS:
        raise
    except Exception:  # noqa: BLE001 - the action's own refusal: this person is not the one it waits for
        return False
    return True


def _set(
    db: Session, proposal_id: int, status: str, user_id: int | None, now: datetime, note: str, *, commit: bool = True
) -> None:
    db.execute(
        text("update proposal set status = :s, decided_by = :u, decided_at = :n, decision_note = :note where id = :i"),
        {"s": status, "u": user_id, "n": now, "note": note, "i": proposal_id},
    )
    actor = sod.user(user_id) if user_id is not None else audit.SYSTEM
    audit.record(db, actor, f"proposal.{status}", "proposal", proposal_id, reason=note)
    if commit:
        db.commit()
