"""The life of a request through approval: submit, approve, reject, return.

Deterministic. The rule table decides whether a request approves itself or who has to approve it; this module only
carries that out, one step at a time, and writes an audit row for every change. Rules read: approvals/rules.py.
"""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import budget, budget_owner, rules, system_requests
from p2p.formulas.calendar import business_today
from p2p.formulas.estimate import request_total
from p2p.formulas.money import format_inr
from p2p.masters import org
from p2p.platform import (
    audit,
    input_policy,
    notifications,
    permissions,
    task_lifecycle,
    tasks,
    users,
    worker,
    workflows,
)
from p2p.platform.sod import Actor
from p2p.requests import structure, versions


class ApprovalError(Exception):
    """The action is not allowed now (wrong status, not this person's turn, missing reason...)."""


class ApprovalInputError(ApprovalError):
    """The approver entered a quantity that cannot be saved."""


@dataclass
class Submitted:
    request_no: str
    status: str  # approved (automatically) or submitted (waiting for people)
    rule_code: str
    rule_version: int
    reason: str
    approvers: list[str]  # person codes, in order


# ---- who is acting ----------------------------------------------------------------------------


def org_code_of(db: Session, user_id: int) -> str | None:
    """The person in the organisation behind a login, found by email."""
    person = org.person_by_email(db, notifications.email_of(user_id))
    return person.code if person else None


def approval_actors(db: Session, request_nos: list[str]) -> dict[str, str | None]:
    """Who approved each request's current version, if approval is complete."""
    return {
        no: ("policy" if decided_by.startswith("rule ") else decided_by) if decided_by else None
        for no, decided_by in db.execute(
            text("""
            select r.no, v.decided_by
            from request r left join request_version v
              on v.request_no = r.no and v.version = r.version and v.status = 'approved'
            where r.no = any(:nos)
            """),
            {"nos": request_nos},
        )
    }


def name_of(db: Session, code: str | None) -> str:
    if not code:
        return "someone"
    row = db.execute(text("select name from org_user where code = :c"), {"c": code}).first()
    return str(row[0]) if row else code


def notify_person(
    db: Session, tenant: str | None, code: str | None, kind: str, title: str, body: str = "", *, link: str | None = None
) -> bool:
    """Tell a person of the organisation (in the app and by email) if they have a login. False if nobody was told."""
    if not tenant:
        return False
    user_id = notifications.login_of(db, tenant, code)
    if user_id is None:
        return False
    notifications.notify(db, tenant, user_id, kind, title, body, link=link)
    return True


def _tell_requesters(
    db: Session, tenant: str | None, req: dict[str, Any], title: str, body: str, *, decision: str
) -> None:
    """Tell the PR requester and the people whose own material needs the request buys for."""
    if not tenant:
        return
    no = req["no"]
    requester = notifications.login_of(db, tenant, req["requester"])
    told: set[int] = set()
    if requester is not None:
        notifications.notify(db, tenant, requester, "request", title, body, link=f"#/requisitions/{no}")
        told.add(requester)

    origins = db.execute(
        text(
            "select distinct m.requested_by from material_request_buy b "
            "join material_request_line l on l.id = b.mr_line_id "
            "join material_request m on m.no = l.mr_no "
            "join request_line r on r.request_no = b.request_no and r.line_no = b.request_line_no "
            "where b.request_no = :n and b.qty > 0 and m.source_kind = 'manual' and m.requested_by is not null "
            "and m.status <> 'cancelled' and l.status <> 'cancelled' and r.status <> 'cancelled'"
        ),
        {"n": no},
    )
    for code in origins.scalars().all():
        login = notifications.login_of(db, tenant, code)
        if login is not None and login not in told:
            # A grouped PR may contain other people's lines or decision details, and the originator may not open it.
            notifications.notify(
                db,
                tenant,
                login,
                "request",
                f"Request {no} {decision}",
                f"The purchase request for your material shortfall was {decision}.",
            )
            told.add(login)


def _locked(db: Session, no: str) -> dict[str, Any]:
    row = db.execute(text("select * from request where no = :n for update"), {"n": no}).mappings().first()
    if row is None:
        raise ApprovalError(f"request {no} does not exist")
    return dict(row)


def _unpriced_lines(db: Session, no: str) -> list[int]:
    """Live lines with no estimated price or no account: they count as nothing in the value and are left out of the
    budget check, so a request with one cannot be judged by its value alone."""
    return list(
        db.execute(
            text(
                "select line_no from request_line where request_no = :n and status <> 'cancelled' "
                "and (coalesce(est_price, 0) <= 0 or gl_code is null) order by line_no"
            ),
            {"n": no},
        ).scalars()
    )


def _requires_budget(db: Session) -> bool:
    """Whether the company wants auto-approval only when the budget allows it (the default)."""
    value = db.execute(text("select value from org_setting where key = 'auto_approve_requires_budget'")).scalar()
    return value != "false"


def budget_needs_person(db: Session, no: str, checks: list[budget.GroupCheck]) -> bool:
    """A request that is unpriced, or over budget while the company wants budget for auto-approval, never approves
    itself, whatever its value or source."""
    over = any(c.check.status == "over" for c in checks)
    return bool(_unpriced_lines(db, no)) or over and _requires_budget(db)


# ---- submit -----------------------------------------------------------------------------------


def submit(
    db: Session,
    tenant: str,
    no: str,
    actor: Actor,
    *,
    today: date | None = None,
    policy_revision: int | None = None,
    taxable: Decimal | None = None,
    require_human: bool = False,
    now: datetime | None = None,
) -> Submitted:
    """Send a draft (or a returned request) for approval, or approve it on the spot when the rule says so."""
    today = today or business_today()
    req = _locked(db, no)
    if req["status"] not in ("draft", "returned"):
        raise ApprovalError(f"request {no} is {req['status']}; only a draft or a returned request can be submitted")
    spend = "capex" if req["type"] == "capex" else "opex"
    value = Decimal(req["total_value"])

    where: dict[str, Any] = {
        "spend_type": spend,
        "categories": rules.request_categories(db, no),  # a mixed request meets every category's rules
        "department": req["department_code"],
        "location": req["ship_to_location"],
    }
    rule = rules.find_rule(db, "request", value, today, **where)
    checks = budget.check_request(db, no, today)
    over = [c for c in checks if c.check.status == "over"]
    if budget.blocked(checks):
        raise ApprovalError(f"request {no} cannot be submitted: {budget.summary(checks)} The budget policy blocks it.")
    budget_note = budget.request_note(db, no, checks)
    human_reason = ""
    unpriced = _unpriced_lines(db, no)
    noted = over or any(c.check.status == "warn" for c in checks)
    # a request the system wrote needs no approval when the company says so, unless the budget needs a person
    system_origin = None if policy_revision is not None or require_human else system_requests.waived_origin(db, no)
    system_approved = system_origin is not None and not budget_needs_person(db, no, checks)
    # what the decision rested on, so it can be read back whatever the company setting says later
    system_basis = (
        {"system_request": system_origin, "system_sources": sorted(system_requests.sources(db, no))}
        if system_approved
        else {}
    )
    if (
        (rule.is_automatic or system_origin)
        and policy_revision is None
        and (require_human or budget_needs_person(db, no, checks))
    ):
        # a request that is over budget, or whose value or budget cannot be known, never approves itself: it goes to
        # the first rule above the automatic band
        rule = rules.human_rule(db, "request", value, today, **where)
        if require_human:
            human_reason = "this request needs a person under the Autopilot approval policy"
        elif unpriced:
            human_reason = (
                f"{'line' if len(unpriced) == 1 else 'lines'} {', '.join(map(str, unpriced))} "
                f"{'has' if len(unpriced) == 1 else 'have'} no estimated price or account, so the request's value "
                "and budget cannot be checked and a person decides it"
            )
            budget_note += f" It cannot approve itself: {human_reason}."
            noted = True  # the budget note says what could not be checked
        else:
            human_reason = "the request is over budget and needs a person under the company budget policy"
        if over:
            budget_note += " It cannot approve itself, so it goes to a person."
        if system_origin:
            human_reason = (
                f"this request, created by the system from {system_origin}, needs no approval, but {human_reason}"
            )
    db.execute(  # budget_use leaves a request for stock from the plan out
        text("update request set budget_check = cast(:b as jsonb), budget_exempt = :x where no = :n"),
        {"b": json.dumps([c.as_json() for c in checks]), "x": budget.unbudgeted(db, no), "n": no},
    )
    steps = (
        []
        if policy_revision is not None or system_approved
        else rules.resolve_chain(
            db,
            rule.roles,
            requester=req["requester"],
            department=req["department_code"],
            on_date=today,
            location=req["ship_to_location"],
            sources=rule.sources,
        )
    )
    if steps and over:  # over budget: the budget owner decides it as well, with a written reason
        steps += budget_owner.steps_for(db, over, req, steps, today)
    round_no = int(req["approval_round"]) + 1
    audit.record(
        db,
        actor,
        "request.submit",
        "request",
        no,
        before={"status": req["status"]},
        after={
            "rule": rule.code,
            "version": rule.version,
            "approvers": [s.approver for s in steps],
            "rows": sorted({s.source.rule_id for s in steps if s.source}),
            "budget": budget_note,
            **({"budget_exempt": True} if budget.unbudgeted(db, no) else {}),
            **system_basis,
        },
        rule_version=f"{rule.code}:v{rule.version}",
    )
    common = {"n": no, "rc": rule.code, "rv": rule.version, "round": round_no, "now": now or datetime.now(UTC)}
    # what the approvers are given, as it is now: an approval is of these lines, not of a number (G8)
    version = versions.record(
        db, no, actor, reason="submitted", round_no=round_no, rule_code=rule.code, rule_version=rule.version
    )

    if rule.is_automatic or policy_revision is not None or system_approved:
        reason = (
            f"Auto-approved under rule {rule.code} v{rule.version}: {format_inr(value)} is within the automatic limit "
            f"of {format_inr(rule.max_value)}. {budget_note}"
        )
        if system_approved:
            reason = f"No approval needed: made by the system from {system_origin}. {budget_note}"
        if policy_revision is not None:
            reason = f"Autopilot policy v{policy_revision} approved {format_inr(taxable or Decimal(0))}. {budget_note}"
        db.execute(
            text(
                "update request set status = 'approved', rule_code = :rc, rule_version = :rv, decision_reason = :why, "
                "submitted_at = :now, decided_at = :now, approval_round = :round where no = :n"
            ),
            {**common, "why": reason},
        )
        audit.record(
            db,
            Actor("rule", "autopilot.request") if policy_revision is not None else Actor("rule", rule.code),
            "request.approved" if policy_revision is not None else "request.auto_approve",
            "request",
            no,
            before={"status": req["status"]},
            after={
                "status": "approved",
                "version": version,
                "taxable": str(taxable),
                "policy_revision": policy_revision,
            }
            if policy_revision is not None
            else {"status": "approved", **system_basis},
            reason=reason,
            rule_version=f"autopilot:v{policy_revision}"
            if policy_revision is not None
            else f"{rule.code}:v{rule.version}",
        )
        versions.close(db, no, version, "approved", by=f"rule {rule.code}", reason=reason)
        if policy_revision is not None:
            from p2p.agents import autopilot_feedback

            autopilot_feedback.record(db, tenant, "request", no, f"Autopilot approved {no}")
        db.commit()
        worker.enqueue(tenant, "source_request", {"request_no": no})
        queue_forward_buy(db, tenant, no)
        _tell_requesters(
            db,
            tenant,
            req,
            f"Request {no} approved",
            "The system made it and it needs no approval, so it was approved at once. The buyer takes it from here."
            if system_approved
            else "It was within the automatic limit, so it was approved at once. The buyer takes it from here.",
            decision="approved",
        )
        return Submitted(no, "approved", rule.code, rule.version, reason, [])

    for n, step in enumerate(steps, start=1):
        step_reason = step.source.why if step.source else None
        if step.role == budget_owner.ROLE:
            step_reason = budget_owner.REASON
        if human_reason and step.source:
            step_reason = (
                f"{human_reason}. Company approval rule {step.source.code} v{step.source.version} sets this step"
            )
        db.execute(
            text(
                "insert into approval_step (request_no, round, step, role, approver, delegate, status, rule_id, rule_code, "
                "rule_version, route_reason) values (:no, :round, :step, :role, :who, :dele, :status, :rid, :rc, :rv, :why)"
            ),
            {
                "no": no,
                "round": round_no,
                "step": n,
                "role": step.role,
                "who": step.approver,
                "dele": step.delegate,
                "status": "pending" if n == 1 else "waiting",
                "rid": step.source.rule_id if step.source else None,
                "rc": step.source.code if step.source else rule.code,
                "rv": step.source.version if step.source else rule.version,
                "why": step_reason,
            },
        )
    names = " then ".join(name_of(db, s.approver) for s in steps)
    db.execute(
        text(
            "update request set status = 'submitted', rule_code = :rc, rule_version = :rv, submitted_at = :now, "
            "decided_at = null, decision_reason = :why, approval_round = :round where no = :n"
        ),
        {
            **common,
            "why": f"Waiting for approval by {names} under rule {rule.code} v{rule.version}."
            + (f" {budget_note}" if noted else ""),
        },
    )
    db.commit()
    queue_forward_buy(db, tenant, no)
    _open_step(db, tenant, no, req["total_value"], 1, round_no)
    return Submitted(
        no, "submitted", rule.code, rule.version, f"Needs approval by {names}", [s.approver for s in steps]
    )


def submit_autopilot(
    db: Session,
    tenant: str,
    no: str,
    *,
    now: datetime,
    attempt_key: str,
    source_facts: dict[str, Any],
) -> Any:
    """Apply the Autopilot decision to the same workflow used for regular requests."""
    from p2p.agents import autopilot  # noqa: PLC0415 - the policy gate uses approval facts
    from p2p.approvals import budget_periods  # noqa: PLC0415 - the budget ledger uses this workflow
    from p2p.formulas.calendar import IST  # noqa: PLC0415

    db.execute(text("select pg_advisory_xact_lock(hashtext('autopilot_request_budget'))"))
    req = _locked(db, no)
    if req["status"] not in ("draft", "returned"):
        return None
    on = now.astimezone(IST).date()
    taxable_row = db.execute(
        text("""
        select coalesce(sum(round(qty * est_price, 2)), 0) as taxable,
               bool_and(coalesce(est_price, 0) > 0 and gl_code is not null) as priced
        from request_line where request_no = :no and status <> 'cancelled'
    """),
        {"no": no},
    ).one()
    taxable = Decimal(taxable_row.taxable)
    unbudgeted = budget.unbudgeted(db, no)  # stock from the plan: no budget to run out of
    locked = budget_periods.is_locked(db, on.strftime("%Y-%m")) and not unbudgeted
    checks = budget.check_request(db, no, on)
    # Each budget group compares its own exposure. One passing group cannot cover another group's deficit.
    covered = (
        taxable_row.priced is True
        and (bool(checks) or unbudgeted)
        and not locked
        and all(c.check.status in ("ok", "warn") for c in checks)
    )
    policy = autopilot.policy_in_force(db, on)
    spend = "capex" if req["type"] == "capex" else "opex"
    categories = rules.request_categories(db, no)
    category = categories[0] if len(categories) == 1 else None
    value = Decimal(req["total_value"])
    scope = {
        "spend_type": spend,
        "categories": categories,
        "department": req["department_code"],
        "location": req["ship_to_location"],
    }
    route_facts: list[dict[str, Any]]
    # a system-made request needs no approval when the company says so (unless the budget needs a person): no limit
    # applies to it and no human chain has to resolve for it
    no_approval = system_requests.waived_origin(db, no) is not None and not budget_needs_person(db, no, checks)
    limit = Decimal(0)  # the approval rule's automatic limit, the only one a request has; no rule, no limit
    try:
        rule = rules.find_rule(db, "request", value, on, **scope)
        limit = rule.max_value if rule.is_automatic else rules.automatic_limit(db, "request", value, on, **scope)
        if source_facts.get("source_kind") == "erp_pr" and not rule.is_automatic and not no_approval:
            # A matrix row alone is not a usable human route. Hold the imported request if
            # its configured chain cannot be resolved, so the ERP load can still complete.
            rules.resolve_chain(
                db,
                rule.roles,
                requester=req["requester"],
                department=req["department_code"],
                location=req["ship_to_location"],
                on_date=on,
                sources=rule.sources,
            )
        route_facts = [{"resolved": True, "version": rule.version, "ref": rule.code}]
    except rules.ApprovalRuleError:
        route_facts = [{"resolved": False, "ref": "request_approval"}]
    budget_facts = [
        {
            "ref": c.holder,
            "gl_code": c.gl_code,
            "level": c.level,
            "cost_centres": list(c.cost_centres),
            "location": c.location,
            "department": c.department,
            "available": c.check.available,
            "taxable": c.check.requested,
            "locked": locked,
        }
        for c in checks
    ] or (
        [{"ref": "not budgeted", "level": "none", "available": taxable, "taxable": taxable, "locked": False}]
        if unbudgeted
        else []
    )
    facts = {
        **source_facts,
        "request_taxable": taxable,
        "request_limit": limit,
        "no_approval": no_approval,
        "requester": req["requester"],
        "department": req["department_code"],
        "category": category,
        "spend_type": spend,
        "approval_value": value,
        "rules": route_facts,
        "budget": budget_facts
        if budget_facts and taxable_row.priced
        else {"available": None, "taxable": taxable, "locked": locked},
    }
    decision = autopilot.may_do(
        db,
        tenant,
        "request.approve",
        f"request:{no}",
        subject={
            "type": "request",
            "ref": no,
            "version": int(req["approval_round"]) + 1,
            "location": req["ship_to_location"],
        },
        facts=facts,
        now=now,
        attempt_key=f"{attempt_key}:{req['approval_round']}:{policy.revision}:{workflows.hash_of(facts)}",
    )
    policy_actor = Actor("rule", "autopilot.request")
    if decision.reason_code == "over_limit_request":  # above the approval rule's automatic band: its approvers decide
        submit(db, tenant, no, policy_actor, today=on, require_human=True, now=now)
        return None
    if decision.allowed and covered:
        # a system-made request is approved by the system's own path (no approval needed), not under the policy
        revision = None if no_approval else decision.policy_revision
        submit(db, tenant, no, policy_actor, today=on, policy_revision=revision, taxable=taxable, now=now)
        return None
    return decision


def queue_forward_buy(db: Session, tenant: str | None, no: str) -> None:
    """A request with stocked items was submitted: each item and place is evaluated for forward buying (task 13.5),
    once however many requests ask for it before the worker gets to it."""
    if not tenant:
        return
    for item, place in db.execute(
        text(
            "select distinct l.item_code, coalesce(l.delivery_location, r.ship_to_location) from request_line l "
            "join request r on r.no = l.request_no join item i on i.code = l.item_code where l.request_no = :n "
            "and i.stocked and l.status <> 'cancelled'"
        ),
        {"n": no},
    ):
        worker.enqueue_unique(
            tenant, "forward_buy_item", {"item": item, "location": place}, datetime.now(UTC), same_payload=True
        )


def _deputy_of(db: Session, no: str, round_no: int, step: int, approver: str, requester: str | None) -> str | None:
    """Who stands in for the approver of this step today (a delegation for approvals in force), never the requester nor
    a person who holds or decided another step of the round."""
    deputy = rules.deputy_on(db, approver, business_today(), cover="approvals")
    others = db.execute(
        text("select approver, acted_by from approval_step where request_no = :n and round = :r and step <> :s"),
        {"n": no, "r": round_no, "s": step},
    ).all()
    taken = {p for pair in others for p in pair if p}  # one person never decides two steps of a round
    return deputy if deputy != requester and deputy not in taken else None


def bind_deputy(db: Session, tenant: str, approver: str) -> list[str]:
    """A deputy named for this approver takes the steps already waiting with them (the steps that open from now on find
    the deputy themselves). The step is opened again for the deputy: their task and email, the approver's task is
    cancelled. Returns the requests that moved."""
    moved: list[str] = []
    waiting = (
        db.execute(
            text(
                "select s.request_no, s.round, s.step, s.task_id, r.total_value from approval_step s "
                "join request r on r.no = s.request_no where s.approver = :a and s.status = 'pending' "
                "and s.delegate is null and r.status = 'submitted' and s.round = r.approval_round order by s.request_no"
            ),
            {"a": approver},
        )
        .mappings()
        .all()
    )
    for row in waiting:
        requester = db.execute(text("select requester from request where no = :n"), {"n": row["request_no"]}).scalar()
        if _deputy_of(db, row["request_no"], int(row["round"]), int(row["step"]), approver, requester) is None:
            continue
        if row["task_id"]:
            tasks.cancel_task(db, int(row["task_id"]), reason="a deputy takes the step")
        _open_step(db, tenant, row["request_no"], row["total_value"], int(row["step"]), int(row["round"]))
        moved.append(str(row["request_no"]))
    return moved


def _open_step(db: Session, tenant: str, no: str, value: Decimal, step: int, round_no: int) -> None:
    """Hand the step to the person whose turn it is: the approval email with its links, a task that escalates after
    `approval_escalation_days` working days, and one reminder after `approval_reminder_days` (approvals/chasing.py)."""
    from p2p.approvals import approval_email, chasing  # noqa: PLC0415 - both use this module

    row = (
        db.execute(
            text(
                "select s.approver, s.delegate, r.requester from approval_step s join request r on r.no = s.request_no "
                "where s.request_no = :n and s.round = :r and s.step = :s"
            ),
            {"n": no, "r": round_no, "s": step},
        )
        .mappings()
        .one()
    )
    delegate = row["delegate"]
    if delegate is None:  # a deputy named after the request was submitted takes the step too
        delegate = _deputy_of(db, no, round_no, step, row["approver"], row["requester"])
    now = datetime.now(UTC)
    db.execute(
        text(
            "update approval_step set delegate = :d, opened_at = :t, "
            "request_version = coalesce(request_version, (select version from request where no = :n)) "
            "where request_no = :n and round = :r and step = :s"
        ),
        {"d": delegate, "t": now, "n": no, "r": round_no, "s": step},
    )
    if delegate and row["delegate"] is None:
        audit.record(
            db, audit.SYSTEM, "request.deputy", "request", no,
            after={"step": step, "approver": row["approver"], "deputy": delegate}, reason="the approver named a deputy",
        )  # fmt: skip
    db.commit()
    who = delegate or row["approver"]
    user_id = notifications.login_of(db, tenant, who)
    if user_id is None:
        _hold_no_login(db, tenant, no, row["requester"], who)
        return
    boss = chasing.escalation_target(db, tenant, no, round_no, step, who)
    task_id = tasks.create_task(
        db,
        tenant,
        kind="approval",
        title=f"Approve request {no} ({format_inr(value)})",
        assignee=user_id,
        sla_hours=chasing.escalation_days(db) * chasing.calendar(db).hours_per_day,
        escalation_chain=[boss] if boss else None,
        payload={"request_no": no, "step": step},
        email=False,  # the approval email below carries the request and the links
        now=now,
    )
    db.execute(
        text("update approval_step set task_id = :t where request_no = :n and round = :r and step = :s"),
        {"t": task_id, "n": no, "r": round_no, "s": step},
    )
    db.commit()
    approval_email.send(db, tenant, no, round_no, step, user_id)
    chasing.queue_reminder(db, tenant, no, round_no, step, now)


def _hold_no_login(db: Session, tenant: str, no: str, requester: str | None, who: str) -> None:
    """The person whose turn it is has no working login: the request says so and the requester is told, so it never
    waits silently. The step stays theirs; an administrator gives them a login (or changes the rules) and it goes on."""
    why = f"{name_of(db, who)} has no working login, so nobody can decide the open approval step yet."
    db.execute(  # the budget warning and the rule stay in the reason, after the waiting note
        text(
            "update request set decision_reason = :w || ' ' || regexp_replace(coalesce(decision_reason, ''), "
            "'^Waiting: .*? has no working login, so nobody can decide the open approval step yet[.] ', '') "
            "where no = :n"
        ),
        {"w": f"Waiting: {why}", "n": no},
    )
    audit.record(db, audit.SYSTEM, "request.approver_no_login", "request", no, after={"approver": who}, reason=why)
    db.commit()
    notify_person(
        db, tenant, requester, "request", f"Request {no} is waiting for someone who cannot log in", why,
        link=f"#/requisitions/{no}",
    )  # fmt: skip
    db.commit()


# ---- acting on a step -------------------------------------------------------------------------


def _acting(db: Session, no: str, user_id: int) -> tuple[dict[str, Any], dict[str, Any], str]:
    """The locked request, the step waiting for this person, and their code. Raises if it is not their turn."""
    req = _locked(db, no)
    if req["status"] != "submitted":
        raise ApprovalError(f"request {no} is {req['status']}, not waiting for approval")
    step = (
        db.execute(
            text(
                "select * from approval_step where request_no = :n and round = :r and status = 'pending' order by step limit 1"
            ),
            {"n": no, "r": req["approval_round"]},
        )
        .mappings()
        .first()
    )
    if step is None:
        raise ApprovalError(f"request {no} has no step waiting for a decision")
    me = org_code_of(db, user_id)
    if me is None:
        raise ApprovalError("this login is not linked to a person in the organisation, so it cannot approve")
    if not users.is_active(user_id):
        raise ApprovalError("this login is deactivated, so it cannot approve")
    decider = dict(step)
    if me not in (step["approver"], step["delegate"]):
        decider = _stand_in(db, req, decider, me)
    if me == req["requester"]:
        raise ApprovalError("segregation of duties: the requester cannot approve their own request")
    if _decided_in_round(db, no, int(req["approval_round"]), me):
        raise ApprovalError(
            "segregation of duties: you already approved a step of this request; another person decides this one"
        )
    if not permissions.can_anywhere(db, user_id, "request.approve"):
        raise permissions.PermissionDenied("this role may not approve requests")
    return req, decider, me


def _stand_in(db: Session, req: dict[str, Any], step: dict[str, Any], me: str) -> dict[str, Any]:
    """A deputy named after the step opened, or for a range that started since, may decide it: the step takes them as its
    stand-in (the audit and the trail then say so). Anyone else is told whose turn it is."""
    no = req["no"]
    if (
        step["delegate"] is None
        and _deputy_of(db, no, int(step["round"]), int(step["step"]), step["approver"], req["requester"]) == me
    ):
        db.execute(text("update approval_step set delegate = :d where id = :i"), {"d": me, "i": step["id"]})
        audit.record(
            db, audit.SYSTEM, "request.deputy", "request", no,
            after={"step": step["step"], "approver": step["approver"], "deputy": me}, reason="the approver named a deputy",
        )  # fmt: skip
        return {**step, "delegate": me}
    raise ApprovalError(f"it is not your turn: {no} is waiting for {name_of(db, step['delegate'] or step['approver'])}")


def _decided_in_round(db: Session, no: str, round_no: int, person: str) -> bool:
    """Whether the person already approved a step of this round (as approver, deputy or after an escalation)."""
    return (
        db.execute(
            text(
                "select 1 from approval_step where request_no = :n and round = :r and status = 'approved' "
                "and acted_by = :p limit 1"
            ),
            {"n": no, "r": round_no, "p": person},
        ).first()
        is not None
    )


def _lower_quantities(
    db: Session, req: dict[str, Any], quantities: dict[int, Decimal], actor: Actor, reason: str | None
) -> bool:
    """The approver approves less than was asked: a quantity can only go down (a higher one would need the rules asked again),
    never to nothing (that is a rejection), and the reason is kept. The request's value follows, and a line that was
    split keeps each part's share of it. True when a quantity moved."""
    policy = input_policy.load(db)
    no = req["no"]
    updates: list[tuple[int, Decimal, Decimal, Decimal | None]] = []
    for line_no, wanted in sorted(quantities.items()):
        line = (
            db.execute(
                text(
                    "select l.qty, l.base_qty, l.uom, i.base_uom, i.attributes from request_line l "
                    "left join item i on i.code = l.item_code where l.request_no = :n and l.line_no = :l "
                    "and l.status <> 'cancelled' for update of l"
                ),
                {"n": no, "l": line_no},
            )
            .mappings()
            .first()
        )
        if line is None:
            raise ApprovalError(f"{no} has no line {line_no}")
        old = Decimal(line["qty"])
        field = f"Line {line_no} quantity"
        attrs = line["attributes"] if line["uom"] == line["base_uom"] else None
        new = policy.quantity(wanted, line["uom"], field, attributes=attrs).quantize(Decimal("0.0001"))
        if new > old:
            raise ValueError(f"{field} can be at most {old:f}, the quantity requested.")
        if new == old:
            continue
        base = None if line["base_qty"] is None else Decimal(line["base_qty"]) * new / old
        if base is not None:
            if not policy.whole(line["base_uom"], line["attributes"]):
                base = base.quantize(Decimal("0.0001"))
            policy.quantity(base, line["base_uom"], f"Line {line_no} stock quantity", attributes=line["attributes"])
        updates.append((line_no, old, new, base))
    if not updates:
        return False
    if not (reason or "").strip():
        raise ApprovalError("a reason is needed when you change a quantity")
    changed: list[dict[str, Any]] = []
    for line_no, old, new, base in updates:
        db.execute(
            text("update request_line set qty = :q, base_qty = :b where request_no = :n and line_no = :l"),
            {"q": new, "b": base, "n": no, "l": line_no},
        )
        structure.rescale(db, no, line_no, old, new)  # a split line keeps each part's share of the smaller line
        changed.append({"line": line_no, "from": str(old), "to": str(new)})
    total = request_total(
        db.execute(
            text("select qty, est_price from request_line where request_no = :n and status <> 'cancelled'"), {"n": no}
        ).tuples()
    )
    db.execute(text("update request set total_value = :t where no = :n"), {"t": total, "n": no})
    audit.record(
        db, actor, "request.quantity_edit", "request", no,
        before={"total_value": str(req["total_value"])}, after={"lines": changed, "total_value": str(total)}, reason=reason,
    )  # fmt: skip
    req["total_value"] = total
    return True


def _stale(db: Session, tenant: str, req: dict[str, Any], step: dict[str, Any], me: str, user_id: int) -> str | None:
    """If the request changed after this step was given its version, send it back and say why.

    The step was opened on a version; the request as it is now is compared with it. A difference means the approver
    would be approving lines they never saw (G8: an ERP demand change can move a need-by after submission), so the
    request goes back to its requester to be submitted again: a new version, a fresh chain. Returns the message when
    it happened, None when the approval is still good. Commits what it changed."""
    changed = versions.stale_for(db, req["no"], step["request_version"])
    if not changed:
        return None
    no = req["no"]
    versions.close(db, no, step["request_version"], "superseded", by=me, reason="the request changed")
    db.execute(
        text(
            "update approval_step set status = 'cancelled' where request_no = :n and round = :r and status = 'waiting'"
        ),
        {"n": no, "r": req["approval_round"]},
    )
    db.execute(
        text("update approval_step set status = 'cancelled', acted_by = :me, acted_at = now() where id = :i"),
        {"me": me, "i": step["id"]},
    )
    why = (
        "It changed after it was given to you: " + "; ".join(changed) + ". It has gone back to be submitted again, so "
        "that whoever approves it approves what it now says."
    )
    db.execute(
        text("update request set status = 'returned', decided_at = now(), decision_reason = :why where no = :n"),
        {"why": why, "n": no},
    )
    audit.record(
        db, Actor("user", str(user_id)), "request.approval_stale", "request", no,
        before={"version": step["request_version"]},
        after={"changes": changed, "status": "returned"}, reason=why,
    )  # fmt: skip
    db.commit()
    if step["task_id"]:
        tasks.complete_task(db, int(step["task_id"]), user_id)
    _tell_requesters(db, tenant, req, f"Request {no} came back for changes", why, decision="returned for changes")
    return why


def approve(
    db: Session,
    tenant: str,
    no: str,
    user_id: int,
    comment: str | None = None,
    *,
    quantities: dict[int, Decimal] | None = None,
    via: str | None = None,
) -> str:
    """Approve the current step, optionally with lower quantities (a reason is then needed). `via` says how the decision
    came in when it was not the screen (an emailed link). Returns the request's status afterwards (submitted if more steps
    follow, else approved)."""
    req, step, me = _acting(db, no, user_id)
    actor = Actor("user", str(user_id))
    # before anything else: is this still the request this approver was given?
    stale = _stale(db, tenant, req, step, me, user_id)
    if stale is not None:
        raise ApprovalError(f"request {no} cannot be approved now. {stale}")
    version = step["request_version"] or int(req["version"])
    if quantities:
        try:
            lowered = _lower_quantities(db, req, quantities, actor, comment)
        except ValueError as exc:
            raise ApprovalInputError(str(exc)) from None
        if lowered:  # the approver decided on less than they were given: that is the version the chain now approves
            version = versions.record(db, no, actor, reason="the approver lowered a quantity", round_no=int(req["approval_round"]), rule_code=req["rule_code"], rule_version=req["rule_version"])  # fmt: skip

    # the budget again: other requests may have used it since this one was submitted
    checks = budget.check_request(db, no, business_today())
    if budget.blocked(checks):
        db.rollback()
        raise ApprovalError(
            f"request {no} cannot be approved now: {budget.summary(checks)} The budget policy blocks it."
        )
    over = [c for c in checks if c.check.status == "over"]
    if over and not (comment or "").strip() and step["approver"] in budget_owner.owners_of(db, over, req):
        db.rollback()
        raise ApprovalError(
            f"request {no} is over budget: you are its budget owner, so write the reason you approve it"
        )
    db.execute(
        text("update request set budget_check = cast(:b as jsonb) where no = :n"),
        {"b": json.dumps([c.as_json() for c in checks]), "n": no},
    )
    db.execute(
        text(
            "update approval_step set status = 'approved', acted_by = :me, acted_at = now(), comment = :c where id = :i"
        ),
        {"me": me, "c": comment, "i": step["id"]},
    )
    if version != step["request_version"]:
        db.execute(text("update approval_step set request_version = :v where id = :i"), {"v": version, "i": step["id"]})
    audit.record(
        db,
        actor,
        "request.approve",
        "request",
        no,
        after={
            "step": step["step"],
            "role": step["role"],
            "approver": me,
            "on_behalf_of": step["approver"] if me != step["approver"] else None,
            "via": via,
            "budget": budget.request_note(db, no, checks),
            "version": version,
        },
        reason=comment,
        rule_version=f"{req['rule_code']}:v{req['rule_version']}",
    )
    if over:  # the budget turned over after submission: its owner decides before the request is approved
        budget_owner.add_missing(db, req, over)
    following = db.execute(
        text(
            "update approval_step set status = 'pending' where id = (select id from approval_step where request_no = :n "
            "and round = :r and status = 'waiting' order by step limit 1) returning step"
        ),
        {"n": no, "r": req["approval_round"]},
    ).first()
    if following is not None:
        nxt = db.execute(
            text("select approver, delegate from approval_step where request_no = :n and round = :r and step = :s"),
            {"n": no, "r": req["approval_round"], "s": following[0]},
        ).one()
        db.execute(
            text("update request set decision_reason = :why where no = :n"),
            {
                "n": no,
                "why": f"Waiting for approval by {name_of(db, nxt[1] or nxt[0])} under rule {req['rule_code']} v{req['rule_version']}",
            },
        )
    if following is None:
        who = ", ".join(
            name_of(db, r[0])
            for r in db.execute(
                text("select acted_by from approval_step where request_no = :n and round = :r order by step"),
                {"n": no, "r": req["approval_round"]},
            )
        )
        db.execute(
            text("update request set status = 'approved', decided_at = now(), decision_reason = :why where no = :n"),
            {"n": no, "why": f"Approved by {who} under rule {req['rule_code']} v{req['rule_version']}"},
        )
        versions.close(db, no, version, "approved", by=me, reason=comment or "")
        audit.record(
            db, actor, "request.approved", "request", no, before={"status": "submitted"}, after={"status": "approved", "version": version}
        )  # fmt: skip
    task_lifecycle.reconcile(db, actor, subject_type="request", ref=no)
    db.commit()
    if step["task_id"]:
        tasks.complete_task(db, int(step["task_id"]), user_id)
    if following is None:
        worker.enqueue(tenant, "source_request", {"request_no": no})
        _tell_requesters(
            db, tenant, req, f"Request {no} approved", f"{who}. The buyer takes it from here.", decision="approved"
        )
    if following is not None:
        _open_step(db, tenant, no, req["total_value"], int(following[0]), int(req["approval_round"]))
    return "submitted" if following is not None else "approved"


def on_escalated(db: Session, tenant: str, task_id: int, new_assignee: int) -> None:
    """An approval task moved on (to the approver's manager, else the next approver): that person may decide the step too
    (on the approver's behalf, and the audit says so) and is sent the approval email. The approver can still decide it.
    Nothing happens if the step is no longer waiting."""
    step = (
        db.execute(
            text(
                "select s.id, s.request_no, s.round, s.step, s.approver, r.requester from approval_step s join request r on r.no = s.request_no "
                "where s.task_id = :t and s.status = 'pending' and s.delegate is null for update of s"
            ),
            {"t": task_id},
        )
        .mappings()
        .first()
    )
    me = org_code_of(db, new_assignee)
    if step is None or me is None or me == step["requester"] or me == step["approver"]:
        return
    if _decided_in_round(db, step["request_no"], int(step["round"]), me):
        return  # they decided an earlier step: the task waits with them, but they cannot decide this one too
    db.execute(text("update approval_step set delegate = :m where id = :i"), {"m": me, "i": step["id"]})
    audit.record(
        db, Actor("service", "escalation"), "request.escalate", "request", step["request_no"],
        after={"step_approver": step["approver"], "may_also_decide": me}, reason="the approval waited past its time",
    )  # fmt: skip
    from p2p.approvals import approval_email  # noqa: PLC0415 - the email module reads this one

    approval_email.send(
        db, tenant, step["request_no"], int(step["round"]), int(step["step"]), new_assignee, "escalated"
    )


def bulk_approve(
    db: Session, tenant: str, nos: list[str], user_id: int, comment: str | None = None
) -> dict[str, dict[str, str]]:
    """Approve several requests at once from the inbox. Each is decided on its own: the ones that are not this person's turn
    (or are otherwise refused) are left alone and come back with the reason."""
    out: dict[str, dict[str, str]] = {}
    for no in dict.fromkeys(nos):
        try:
            out[no] = {"status": approve(db, tenant, no, user_id, comment)}
        except (ApprovalError, permissions.PermissionDenied) as exc:
            db.rollback()
            out[no] = {"error": str(exc)}
    return out


REMIND_GAP_HOURS = 4


def remind_approver(db: Session, tenant: str, no: str, user_id: int) -> str:
    """The requester nudges whoever has their request. Allowed to the requester (or anyone who may see every request), only
    while the request waits for approval, and not more than once every few hours. Returns the name that was reminded."""
    req = _locked(db, no)
    me = org_code_of(db, user_id)
    if me != req["requester"] and not permissions.can_anywhere(db, user_id, "request.view"):
        raise permissions.PermissionDenied("only the requester can remind the approver")
    if req["status"] != "submitted":
        raise ApprovalError(f"request {no} is {req['status']}: nobody is deciding it now")
    step = (
        db.execute(
            text(
                "select approver, delegate from approval_step where request_no = :n and round = :r and status = 'pending' "
                "order by step limit 1"
            ),
            {"n": no, "r": req["approval_round"]},
        )
        .mappings()
        .first()
    )
    if step is None:
        raise ApprovalError(f"request {no} has no step waiting for a decision")
    recent = db.execute(
        text(
            "select 1 from audit_event where action = 'request.remind' and entity_id = :n "
            "and at > now() - make_interval(hours => :h) limit 1"
        ),
        {"n": no, "h": REMIND_GAP_HOURS},
    ).first()
    if recent is not None:
        raise ApprovalError(f"the approver was reminded in the last {REMIND_GAP_HOURS} hours; give it time")
    whom = step["delegate"] or step["approver"]
    told = notify_person(
        db, tenant, whom, "approval", f"Reminder: request {no} is waiting for you",
        f"{name_of(db, req['requester'])} asks you to look at request {no}.", link=f"#/requisitions/{no}",
    )  # fmt: skip
    audit.record(
        db, Actor("user", str(user_id)), "request.remind", "request", no,
        after={"approver": whom, "told": told}, reason="reminder from the requester",
    )  # fmt: skip
    db.commit()
    return name_of(db, whom)


def _stop(
    db: Session,
    no: str,
    user_id: int,
    reason: str | None,
    *,
    status: str,
    action: str,
    tenant: str | None = None,
    via: str | None = None,
) -> str:
    if not reason or not reason.strip():
        raise ApprovalError("a reason is required")
    req, step, me = _acting(db, no, user_id)
    db.execute(
        text("update approval_step set status = :s, acted_by = :me, acted_at = now(), comment = :c where id = :i"),
        {"s": status, "me": me, "c": reason, "i": step["id"]},
    )
    db.execute(
        text(
            "update approval_step set status = 'cancelled' where request_no = :n and round = :r and status = 'waiting'"
        ),
        {"n": no, "r": req["approval_round"]},
    )
    db.execute(
        text("update request set status = :s, decided_at = now(), decision_reason = :why where no = :n"),
        {"n": no, "s": status, "why": f"{name_of(db, me)}: {reason}"},
    )
    versions.close(db, no, int(req["version"]) or None, status, by=me, reason=reason)
    audit.record(
        db,
        Actor("user", str(user_id)),
        action,
        "request",
        no,
        before={"status": "submitted"},
        after={"status": status, "step": step["step"], "approver": me, "via": via},
        reason=reason,
        rule_version=f"{req['rule_code']}:v{req['rule_version']}",
    )
    db.commit()
    if step["task_id"]:
        tasks.complete_task(db, int(step["task_id"]), user_id)
    verb = "rejected" if status == "rejected" else "returned to you for changes"
    decision = "rejected" if status == "rejected" else "returned for changes"
    _tell_requesters(db, tenant, req, f"Request {no} {verb}", f"{name_of(db, me)}: {reason}", decision=decision)
    return status


def reject(
    db: Session, no: str, user_id: int, reason: str | None, *, tenant: str | None = None, via: str | None = None
) -> str:
    """Refuse the request for good. Its lines stop counting as stock on the way. With the company's slug, the requester is
    told, and the store check runs again for what it bought for material requests (it buys none of it again by itself)."""
    status = _stop(db, no, user_id, reason, status="rejected", action="request.reject", tenant=tenant, via=via)
    from p2p.requests import material  # noqa: PLC0415 - material requests sit above approvals

    material.after_event(db, tenant, request_no=no, why=f"{no} was rejected")
    return status


def return_for_changes(
    db: Session, no: str, user_id: int, reason: str | None, *, tenant: str | None = None, via: str | None = None
) -> str:
    """Send the request back to be changed and submitted again (a new round). With the company's slug, the requester is told."""
    return _stop(db, no, user_id, reason, status="returned", action="request.return", tenant=tenant, via=via)


def steps_of(db: Session, no: str) -> list[dict[str, Any]]:
    """The steps of the latest round, with names, for the screen."""
    return [
        dict(r)
        for r in db.execute(
            text(
                "select s.step, s.role, s.approver, a.name as approver_name, a.designation, s.delegate, d.name as delegate_name, "
                "s.status, s.acted_by, s.acted_at, s.comment, s.route_reason, s.rule_code, s.rule_version, s.reminded_at "
                "from approval_step s "
                "join request r on r.no = s.request_no and r.approval_round = s.round "
                "left join org_user a on a.code = s.approver left join org_user d on d.code = s.delegate "
                "where s.request_no = :n order by s.step"
            ),
            {"n": no},
        ).mappings()
    ]


def current_route(db: Session, steps: list[dict[str, Any]], code: str | None, version: int | None) -> str | None:
    """Explain the pending step using the rule it was given, even for older rounds."""
    step = next((step for step in steps if step["status"] == "pending"), None)
    if step is None:
        return None
    name = step["delegate_name"] or step["approver_name"] or step["approver"]
    reason = step["route_reason"]
    if not reason or reason.startswith("rule "):
        code, version = step["rule_code"] or code, step["rule_version"] or version
        band = rules.band_label(db, "request", code, version)
        source = (
            f"company approval rule {code} v{version}" if code and version is not None else "the company approval chain"
        )
        reason = f"{source} set this approval step" + (f" for purchase requests ({band})" if band else "")
    return f"With {name} because {reason.rstrip('.')}."


def can_act(db: Session, no: str, user_id: int) -> bool:
    """True when it is this login's turn to decide on the request (the screen shows the buttons only then)."""
    try:
        _acting(db, no, user_id)
    except (ApprovalError, permissions.PermissionDenied):
        return False
    return True
