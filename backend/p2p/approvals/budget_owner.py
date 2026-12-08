"""Who decides a request that goes over a budget (more than 100% used with it).

An over-budget request is not refused. It needs the budget owner's approval on top of the approval rules, and the owner
writes a reason. The owner is the one the budget data names: the owner of the cost centre, else the head of its
department, else the owner's manager (`candidates`, also how a bill without an order finds its authoriser). A check not
held by one cost centre (a department's, a location's) goes to the head of the request's department. The requester is
never the owner (segregation of duties): the next candidate takes it.

At submission an owner who is not already in the approval chain is added as its last step. If the budget turned over
only after submission (other requests used it), the last approval adds the step before the request is approved.
"""

from collections.abc import Sequence
from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import budget, rules

ROLE = "budget_owner"
REASON = "the request is over budget, so the budget owner decides it as well"


def candidates(db: Session, owner_user: str | None, head_user: str | None) -> list[str]:
    """The cost centre's owner, else the head of its department, else the owner's manager, in that order."""
    out: list[str] = []
    if owner_user:
        out.append(str(owner_user))
    if head_user:
        out.append(str(head_user))
    if owner_user:
        manager = db.execute(text("select manager_code from org_user where code = :c"), {"c": owner_user}).scalar()
        if manager:
            out.append(str(manager))
    return out


def _active(db: Session, person: str) -> bool:
    return bool(db.execute(text("select active is not false from org_user where code = :c"), {"c": person}).scalar())


def _owner_of(db: Session, check: budget.GroupCheck, department: str | None, requester: str | None) -> str | None:
    """The owner of one over-budget check: the first candidate who is active and did not ask for the request."""
    if check.level == "cost_centre" and check.cost_centres:
        row = db.execute(
            text(
                "select c.owner_user, d.head_user from cost_centre c left join department d on d.code = c.department_code "
                "where c.code = :c"
            ),
            {"c": check.cost_centres[0]},
        ).first()
        found = candidates(db, row[0], row[1]) if row else []
    else:
        head = db.execute(text("select head_user from department where code = :d"), {"d": department}).scalar()
        found = candidates(db, None, head)
    return next((p for p in found if p != requester and _active(db, p)), None)


def owners_of(db: Session, over: Sequence[budget.GroupCheck], req: dict[str, Any]) -> list[str]:
    """The distinct owners of the over-budget checks, in order; a check with no one to decide it is left out."""
    found = (_owner_of(db, c, req["department_code"], req["requester"]) for c in over)
    return list(dict.fromkeys(p for p in found if p))


def steps_for(
    db: Session, over: Sequence[budget.GroupCheck], req: dict[str, Any], chain: Sequence[rules.Step], on: date
) -> list[rules.Step]:
    """The steps to add to the approval chain: one for each owner who is not in it already. When the data names nobody
    but the requester, no step is added: the chain still decides, as it did before."""
    owners = owners_of(db, over, req)
    have = {s.approver for s in chain}
    out: list[rules.Step] = []
    for person in owners:
        if person in have:
            continue
        deputy = rules.deputy_on(db, person, on)
        out.append(rules.Step(ROLE, person, deputy if deputy not in (req["requester"], *have) else None))
        have.add(person)
    return out


def add_missing(db: Session, req: dict[str, Any], over: Sequence[budget.GroupCheck]) -> None:
    """The last approval of a request that is over budget now: an owner who has not decided or been asked yet gets a
    step at the end of the round (waiting; the approval that follows opens it)."""
    no, round_no = req["no"], int(req["approval_round"])
    seen = {
        str(p)
        for row in db.execute(
            text("select approver, acted_by from approval_step where request_no = :n and round = :r"),
            {"n": no, "r": round_no},
        )
        for p in row
        if p
    }
    for person in owners_of(db, over, req):
        if person in seen:
            continue
        db.execute(
            text(
                "insert into approval_step (request_no, round, step, role, approver, status, rule_code, rule_version, "
                "route_reason) select :n, :r, coalesce(max(step), 0) + 1, :role, :p, 'waiting', :rc, :rv, :why "
                "from approval_step where request_no = :n and round = :r"
            ),
            {
                "n": no,
                "r": round_no,
                "role": ROLE,
                "p": person,
                "rc": req["rule_code"],
                "rv": req["rule_version"],
                "why": REASON,
            },  # fmt: skip
        )
        seen.add(person)
