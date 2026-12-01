"""Read models for the Autopilot dashboard and record decision evidence."""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from p2p.agents import ai_feed, autonomy, autopilot, autopilot_policy
from p2p.formulas.calendar import IST
from p2p.formulas.money import round_money
from p2p.orders import autopilot_release
from p2p.platform import permissions, sod
from p2p.platform.rows import rows

DASHBOARD_PERMISSIONS = (
    "admin.settings",
    "po.create",
    "po.approve",
    "rfq.send",
    "sourcing.route_approve",
    "budget.manage",
)
DONE_ACTIONS = ("request.approve", "rfq.send", "rfq.award", "po.issue")
PREVIEW_SIZE = 4

_COMPLETED = """
    select l.*, case l.action
        when 'request.approve' then a.after->>'taxable'
        when 'po.issue' then (
            select c->'evidence'->>'taxable' from jsonb_array_elements(l.checks) c
            where c->>'code' = 'over_limit_po'
        )
    end as recorded_value, a.after->'awards' as award_lines, a.at as audited_at,
    phase.occurred_at as completed_at
    from autopilot_log l
    left join lateral (
        select a.at, a.after from audit_event a
        where a.entity_id = l.subject_ref and a.at >= :start and a.at < :end
          and (
            (l.action = 'request.approve' and a.entity = 'request' and a.action = 'request.approved'
             and a.actor_type = 'rule' and a.actor_id = 'autopilot.request'
             and a.after->>'policy_revision' = l.policy_revision::text
             and exists (
                 select 1 from request_version v where v.request_no = l.subject_ref
                   and v.version::text = a.after->>'version' and v.round::text = l.subject_version
             ))
            or (l.action = 'rfq.award' and a.entity = 'rfq' and a.action = 'rfq.award'
                and a.actor_type = 'service' and a.actor_id = 'autopilot')
          )
        order by a.id desc limit 1
    ) a on true
    left join lateral (
        select p.occurred_at from autopilot_log p
        where p.case_key = l.case_key and p.action = l.action
          and p.attempt_key = 'phase:' || l.id::text || ':' || p.phase
          and p.business_date = :day
          and p.phase = 'sent' and l.action in ('rfq.send', 'po.issue')
        limit 1
    ) phase on true
    where l.phase = 'decision' and l.decision = 'allow' and l.action = any(:actions)
      and (a.at is not null or phase.occurred_at is not null)
    order by coalesce(phase.occurred_at, a.at) desc, l.id desc
"""


def _in_scope(db: Session, uid: int, row: dict[str, Any]) -> bool:
    if autopilot._can_review(db, uid, row):
        return True
    subject = {"type": row["subject_type"], "ref": row["subject_ref"]}
    if subject["type"] in {"po", "request", "rfq"}:
        scope = ai_feed.scope_of(db, subject)
        if scope:
            loc, dep = scope["location"], scope["department"]
            return any(permissions.can(db, uid, right, location=loc, department=dep) for right in DASHBOARD_PERMISSIONS)
    return False


def _subject(row: dict[str, Any]) -> dict[str, Any]:
    return {"kind": row["subject_type"], "ref": row["subject_ref"], "version": row["subject_version"]}


def _done_value(db: Session, row: dict[str, Any]) -> str | None:
    recorded_value = row["recorded_value"]
    if recorded_value is not None:
        return str(recorded_value)
    if awards := row["award_lines"]:
        return str(
            sum(
                (
                    round_money(Decimal(pick["qty"]) * Decimal(pick["price"]))
                    for line in awards.values()
                    for pick in line
                ),
                Decimal("0.00"),
            )
        )
    if row["action"] == "rfq.send":
        estimate = rows(
            db,
            """
            select sum(round(l.qty * r.est_price, 2)) as value
            from rfq_line l left join request_line r on r.request_no = l.request_no and r.line_no = l.request_line_no
            where l.rfq_no = :ref having bool_and(r.est_price is not null)
            """,
            ref=row["subject_ref"],
        )
        if estimate and estimate[0]["value"] is not None:
            return str(estimate[0]["value"])
    return None


def _outgoing(db: Session, uid: int, now: datetime, admin: bool, plant: str | None) -> list[dict[str, Any]]:
    waiting = rows(
        db,
        """select r.*, p.ship_to_location, p.taxable from autopilot_po_release r
           join po p on p.no = r.po_no and p.version = r.version
           where r.state = 'held' and r.available_at > :now and p.sent_at is null and p.status = 'draft'
           order by r.available_at, r.po_no""",
        now=now,
    )
    actor = sod.user(uid)
    outgoing = []
    for row in waiting:
        loc = row["ship_to_location"]
        if plant and loc != plant:
            continue
        subject = {"type": "po", "ref": row["po_no"]}
        if not admin and not any(ai_feed.can_act_on(db, uid, subject, right) for right in DASHBOARD_PERMISSIONS):
            continue
        release = autopilot_release.present(db, row, now)
        if release.can_undo:
            outgoing.append(
                {
                    "subject": {"kind": "po", "ref": release.po_no, "version": release.version},
                    "expires_at": release.available_at,
                    "value": str(row["taxable"]),
                    "can_undo": autopilot_release.undo_refusal(db, row["po_no"], actor, loc) is None,
                }
            )
    return outgoing


def _stops(db: Session, uid: int, admin: bool, plant: str | None) -> list[dict[str, Any]]:
    stopped = rows(
        db,
        """
        select l.*, coalesce(t.assignee, l.assignee_id) as current_assignee, owner.display_name as owner_name
        from autopilot_log l
        left join task t on t.id = l.task_id
        left join user_profile owner on owner.user_id = coalesce(t.assignee, l.assignee_id)
        where l.decision = 'stop' and l.phase = 'decision'
          and (l.task_id is null or t.status in ('open', 'overdue'))
          and not exists (
            select 1 from autopilot_log newer where newer.subject_type = l.subject_type
              and newer.subject_ref = l.subject_ref and newer.action = l.action and newer.id > l.id
              and newer.phase = 'decision' and newer.decision in ('allow', 'stop')
          )
        order by l.occurred_at desc, l.id desc
        """,
    )
    return [
        {
            "subject": _subject(row),
            "action": row["action"],
            "reason": row["reason_text"],
            "failed_check": next(
                (
                    check["code"]
                    for check in row["checks"]
                    if check["code"] == row["reason_code"] and check["status"] == "fail"
                ),
                None,
            ),
            "owner": row["owner_name"],
            "at": row["occurred_at"],
        }
        for row in stopped
        if (not plant or row["location_code"] == plant)
        and (admin or _in_scope(db, uid, {**row, "assignee_id": row["current_assignee"]}))
    ]


def dashboard(db: Session, uid: int, now: datetime, plant: str | None) -> dict[str, Any]:
    day = autopilot_policy.business_date(now)
    start = datetime.combine(day, datetime.min.time(), IST)
    policy = autopilot_policy.policy_in_force(db, day)
    mode = "off" if not policy.enabled or autonomy.switch_is_on(db) else "trial" if policy.trial_mode else "live"
    admin = permissions.can(db, uid, "admin.settings")

    def visible(row: dict[str, Any]) -> bool:
        return (not plant or row["location_code"] == plant) and (admin or _in_scope(db, uid, row))

    completed: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in rows(db, _COMPLETED, day=day, start=start, end=start + timedelta(days=1), actions=list(DONE_ACTIONS)):
        key = row["action"], row["subject_type"], row["subject_ref"], row["subject_version"]
        if key not in completed and visible(row):
            completed[key] = row
    # Reserve a place for each kind of completed work before filling spare rows.
    latest_by_action: dict[str, dict[str, Any]] = {}
    for row in completed.values():
        latest_by_action.setdefault(row["action"], row)
    first = list(latest_by_action.values())
    first_ids = {row["id"] for row in first}
    preview = (first + [row for row in completed.values() if row["id"] not in first_ids])[:PREVIEW_SIZE]
    done = [
        {
            "subject": _subject(row),
            "action": row["action"],
            "value": _done_value(db, row),
            "at": row["completed_at"] or row["audited_at"],
        }
        for row in preview
    ]
    outgoing = _outgoing(db, uid, now, admin, plant)
    stopped = _stops(db, uid, admin, plant)
    trial_count = None
    if mode == "trial":
        evaluated = [
            row
            for row in rows(
                db,
                """select * from autopilot_log where business_date = :day and decision = 'trial' and phase = 'decision'
                   and action = 'po.issue' and subject_type = 'po' order by id""",
                day=day,
            )
            if visible(row)
        ]
        if evaluated:
            outcomes = {
                (row["subject_ref"], row["subject_version"]): row["evidence"].get("would_outcome") for row in evaluated
            }
            trial_count = sum(result == "allow" for result in outcomes.values())
    return {
        "mode": mode,
        "trial_po_count": trial_count,
        "now": now,
        "done": {"count": len(completed), "items": done},
        "outgoing": {"count": len(outgoing), "items": outgoing[:PREVIEW_SIZE]},
        "stopped": {"count": len(stopped), "items": stopped[:PREVIEW_SIZE]},
    }


def decisions(db: Session, kind: str, ref: str) -> list[dict[str, Any]]:
    return rows(
        db,
        """
        select l.id, l.action, l.decision, l.subject_version as version, l.occurred_at as at,
               l.policy_revision, l.checks, l.reason_text as reason, l.reason_code,
               l.evidence->>'would_outcome' as trial_outcome, owner.display_name as owner
        from autopilot_log l left join user_profile owner on owner.user_id = l.assignee_id
        where l.subject_type = :kind and l.subject_ref = :ref and l.phase = 'decision'
          and l.decision in ('allow', 'stop', 'trial')
        order by l.occurred_at, l.id
        """,
        kind=kind,
        ref=ref,
    )
