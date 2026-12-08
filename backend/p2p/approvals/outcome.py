"""How a purchase request was approved, for the trail on its order and quotation request: a person (who, when), the value
rule or Autopilot (automatically, when), or not at all (the request needed no approval, so the trail has no Approved step)."""

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

APPROVED = ("request.approved", "request.auto_approve")


def of_request(db: Session, request_no: str | None) -> dict[str, Any] | None:
    """{"kind": "person" | "automatic", "name": ..., "at": ...}, or None when the request was never approved by anyone or
    anything (a request made by the system that needed no approval). The day comes from the audit row of the approval, which
    carries the day a demo replays; a person is named by the steps they approved."""
    if not request_no:
        return None
    approved = db.execute(
        text(
            "select at, actor_type from audit_event where entity = 'request' and entity_id = :n and action = any(:a) "
            "order by id desc limit 1"
        ),
        {"n": request_no, "a": list(APPROVED)},
    ).first()
    people = db.execute(
        text(
            "select max(s.acted_at), string_agg(distinct coalesce(o.name, s.acted_by), ', ') from approval_step s "
            "left join org_user o on o.code = s.acted_by where s.request_no = :n and s.status = 'approved' "
            "and s.acted_by is not null"
        ),
        {"n": request_no},
    ).first()
    named = people is not None and people[0] is not None
    if approved is not None and approved[1] != "user" and not named:
        return {"kind": "automatic", "name": None, "at": approved[0].isoformat()}
    if named and people is not None:
        when = approved[0] if approved is not None else people[0]
        return {"kind": "person", "name": people[1], "at": when.isoformat()}
    return None
