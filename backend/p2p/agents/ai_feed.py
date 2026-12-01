"""Scoped projections of Autopilot decisions and agent actions."""

import json
from collections.abc import Mapping
from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import ai_jobs, capabilities
from p2p.formulas.calendar import IST
from p2p.orders import autopilot_release
from p2p.platform import audit, permissions, routing, worker
from p2p.platform.routing import TenantContext
from p2p.platform.rows import rows
from p2p.platform.sod import user

FeedEntry = dict[str, Any]


def fact(id_: str, label: str, value: Any, subject: Mapping[str, Any], unit: str | None = None) -> dict[str, Any]:
    if isinstance(value, Decimal):
        value = format(value, "f")
    elif hasattr(value, "isoformat"):
        value = value.isoformat()
    if value is not None and not isinstance(value, (str, int, bool)):
        raise ValueError("A fact needs a scalar value")
    return {"id": id_, "label": label, "value": value, "unit": unit, "source": dict(subject)}


_SCOPE = {
    "po": "select p.ship_to_location as location, r.department_code as department from po p "
    "left join request r on r.no = p.request_no where p.no = :ref",
    "request": "select ship_to_location as location, department_code as department, requester, owner_code "
    "from request where no = :ref",
    "rfq": "select f.delivery_location as location, r.department_code as department from rfq f "
    "left join request r on r.no = f.request_no where f.no = :ref",
    "mrp_run": "select parameters->>'location' as location, null as department from mrp_run where no = :ref",
    "material_request": "select location_code as location, department_code as department "
    "from material_request where no = :ref",
}
_PERMISSIONS = {
    "po": permissions.ORDERS,
    "request": ("request.view", "request.approve"),
    "rfq": permissions.QUOTATIONS,
    "material_request": ("material.manage", "mrp.run", "stock.view"),
    "mrp_run": ("mrp.run",),
    "forecast": ("mrp.run",),
}

SUBJECT_READ_PERMISSIONS = tuple(dict.fromkeys(action for actions in _PERMISSIONS.values() for action in actions))


def scope_of(db: Session, subject: Mapping[str, Any]) -> dict[str, Any] | None:
    kind = subject["type"]
    if kind == "forecast":
        parts = str(subject["ref"]).split("|")
        return {"location": parts[1], "department": None} if len(parts) == 3 else None
    sql = _SCOPE.get(kind)
    if sql is None:
        return None
    found = rows(db, sql, ref=str(subject["ref"]))
    return found[0] if found else None


def can_read(db: Session, user_id: int, subject: Mapping[str, Any]) -> bool:
    found = scope_of(db, subject)
    if found is None:
        return False
    loc, dep = found.get("location"), found.get("department")
    if subject["type"] == "request":
        from p2p.approvals.workflow import org_code_of  # noqa: PLC0415

        code = org_code_of(db, user_id)
        if code and code in (found.get("requester"), found.get("owner_code")):
            if any(
                permissions.can(db, user_id, action, location=loc, department=dep)
                for action in ("request.view_own", "request.create")
            ):
                return True
    return any(can_act_on(db, user_id, subject, action) for action in _PERMISSIONS[subject["type"]])


def can_act_on(db: Session, uid: int, subject: Mapping[str, Any], action: str) -> bool:
    scope = scope_of(db, subject)
    if not scope:
        return False
    loc, dep = scope.get("location"), scope.get("department")
    if not permissions.can(db, uid, action, location=loc, department=dep):
        return False
    refs = {
        "po": "select r.department_code from po_request l join request r on r.no = l.request_no where l.po_no = :n",
        "rfq": "select r.department_code from rfq_line l join request r on r.no = l.request_no where l.rfq_no = :n",
    }.get(subject["type"])
    if refs is None:
        return True
    return all(
        permissions.can(db, uid, action, location=loc, department=department)
        for department in set(db.execute(text(refs), {"n": subject["ref"]}).scalars())
    )


def _subject(row: Mapping[str, Any]) -> dict[str, Any]:
    return {"type": row["subject_type"], "ref": row["subject_ref"], "version": row["subject_version"]}


def _source_scope(db: Session, source: Mapping[str, Any]) -> tuple[dict[str, Any], Any, Any]:
    if source["kind"] == "autopilot":
        row = (
            db.execute(
                text("select * from autopilot_log where id::text = :id"),
                {"id": str(source["key"]).removeprefix("autopilot:")},
            )
            .mappings()
            .first()
        )
        if row is not None:
            resolved = _subject(dict(row))
            if any(str(resolved[key]) != str(source["subject"].get(key)) for key in ("type", "ref", "version")):
                raise ValueError("The feed source refers to a different Autopilot subject")
            evidence = row["evidence"]
            expires = evidence.get("undo_deadline") or evidence.get("undo_until") or evidence.get("available_at")
            if isinstance(expires, str):
                expires = datetime.fromisoformat(expires)
            undoable_phase = row["phase"] in ("queued", "committed")
            version = str(row["subject_version"])
            if (
                row["action"] == "po.draft"
                and row["decision"] == "allow"
                and row["phase"] == "decision"
                and version.isdecimal()
            ):
                release = autopilot_release.find(db, row["subject_ref"], int(version))
                if release is not None and release["state"] == "held":
                    expires = release["available_at"]
                    undoable_phase = True
            return (
                {"location": row["location_code"], "department": evidence.get("department")},
                row["id"] if expires and undoable_phase else None,
                expires if undoable_phase else None,
            )
    return scope_of(db, source["subject"]) or {}, None, None


def publish(db: Session, source: Mapping[str, Any], *, now: datetime) -> FeedEntry:
    kind = source["kind"]
    if kind not in {"autopilot", "agent"}:
        raise ValueError("Unknown feed source")
    subject = source["subject"]
    scope, undo_ref, deadline = _source_scope(db, source)
    if source.get("recipient") is not None:
        scope = {**scope, "recipient": source["recipient"]}
    facts = [fact(str(f["id"]), str(f["label"]), f["value"], f["source"], f.get("unit")) for f in source["facts"]]
    key = str(source["key"])
    if not key.startswith(f"{kind}:"):
        key = f"{kind}:{key}"
    data = {
        "key": key,
        "kind": kind,
        "cap": source["capability"],
        "case": source["case_key"],
        "type": subject["type"],
        "ref": str(subject["ref"]),
        "version": subject.get("version"),
        "at": source["occurred_at"],
        "outcome": source["outcome"],
        "scope": json.dumps(scope),
        "why": source["reason_code"],
        "facts": json.dumps(facts),
        "rec": source.get("recommendation_id"),
        "run": source.get("run_id"),
        "undo": str(undo_ref) if undo_ref else None,
        "deadline": deadline,
    }
    found = rows(
        db,
        """insert into ai_feed_entry
           (source_key, source_kind, capability, case_key, subject_type, subject_ref, subject_version, occurred_at,
            outcome, scope_refs, why, fact_refs, recommendation_id, run_id, undo_ref, undo_deadline)
           values (:key, :kind, :cap, :case, :type, :ref, :version, :at, :outcome,
                   cast(:scope as jsonb), :why, cast(:facts as jsonb), :rec, :run, :undo, :deadline)
           on conflict (source_key) do nothing returning *""",
        **data,
    )
    if found:
        audit.record(
            db,
            audit.SYSTEM,
            "ai.feed.publish",
            "ai_feed_entry",
            found[0]["id"],
            after={"source_key": key, "outcome": source["outcome"]},
        )
    else:
        found = rows(db, "select * from ai_feed_entry where source_key = :key", key=key)
    return render(found[0], now, can_undo=False)


def backfill(
    db: Session,
    *,
    now: datetime,
    after_log_id: int,
    after_step_id: int,
    limit: int,
    unprojected_only: bool = False,
) -> tuple[int, int]:
    """Project a bounded batch from each source. The caller commits and persists the returned cursors."""
    for row in rows(
        db,
        """
        select l.* from autopilot_log l where l.id > :i and (not :only_new or not exists (
            select 1 from ai_feed_entry f where f.source_key = 'autopilot:' || l.id
        )) order by l.id limit :n
        """,
        i=after_log_id,
        n=limit,
        only_new=unprojected_only,
    ):
        subject = _subject(row)
        publish(
            db,
            {
                "key": row["id"],
                "kind": "autopilot",
                "capability": row["action"],
                "case_key": row["case_key"],
                "subject": subject,
                "occurred_at": row["occurred_at"],
                "outcome": row["decision"] if row["phase"] == "decision" else row["phase"],
                "reason_code": row["reason_code"],
                "recommendation_id": row["recommendation_id"],
                "run_id": None,
                "facts": [
                    fact(str(i), check["code"], check.get("status"), subject)
                    for i, check in enumerate(row["checks"], start=1)
                ],
            },
            now=now,
        )
        after_log_id = row["id"]

    for row in rows(
        db,
        """
        select s.id, s.run_id, s.at, s.kind, r.capability, r.agent,
               coalesce(rec.business_key, p.document) as ref, rec.id as recommendation_id,
               rec.kind as recommendation_kind, p.action
        from agent_step s join agent_run r on r.id = s.run_id
        left join lateral (select id, kind, business_key, proposal_id from recommendation
                           where run_id = r.id order by id desc limit 1) rec on true
        left join proposal p on p.id = rec.proposal_id
        where s.id > :i and s.kind in ('gate', 'wait', 'resume', 'error', 'tool')
          and (not :only_new or (coalesce(rec.business_key, p.document) is not null and not exists (
              select 1 from ai_feed_entry f where f.source_key = 'agent:' || s.run_id || ':' || s.id
          ))) order by s.id limit :n
        """,
        i=after_step_id,
        n=limit,
        only_new=unprojected_only,
    ):
        after_step_id = row["id"]
        if not row["ref"]:
            continue
        kind, sep, _ = str(row["action"] or "").partition(".")
        if not sep or kind not in _SCOPE:
            kind = "material_request" if row["recommendation_kind"] == "planning" else ""
        subject = {"type": kind, "ref": row["ref"], "version": None}
        if not scope_of(db, subject):
            continue
        publish(
            db,
            {
                "key": f"{row['run_id']}:{row['id']}",
                "kind": "agent",
                "capability": row["capability"] or row["agent"],
                "case_key": row["ref"],
                "subject": subject,
                "occurred_at": row["at"],
                "outcome": row["kind"],
                "reason_code": row["kind"],
                "recommendation_id": row["recommendation_id"],
                "run_id": row["run_id"],
                "facts": [],
            },
            now=now,
        )
    return after_log_id, after_step_id


def render(row: Mapping[str, Any], now: datetime, *, can_undo: bool) -> FeedEntry:
    deadline = row["undo_deadline"]
    return {
        "id": row["id"],
        "capability": row["capability"],
        "case_key": row["case_key"],
        "subject": _subject(row),
        "occurred_at": row["occurred_at"].isoformat(),
        "outcome": row["outcome"],
        "why": row["why"],
        "facts": row["fact_refs"],
        "recommendation_id": row["recommendation_id"],
        "run_id": row["run_id"],
        "undo": (
            {"expires_at": deadline.isoformat(), "path": f"/api/ai/feed/{row['id']}/undo"}
            if can_undo and row["undo_ref"] and deadline and now < deadline
            else None
        ),
    }


def _buyer_can_undo(db: Session, ctx: TenantContext, row: Mapping[str, Any]) -> bool:
    if row["subject_type"] != "po":
        return False
    return can_act_on(db, ctx.user_id, _subject(row), "po.create")


def _is_undoable(db: Session, row: Mapping[str, Any], now: datetime) -> bool:
    order = db.execute(text("select sent_at, status, version from po where no = :n"), {"n": row["subject_ref"]}).first()
    if not order or order.sent_at is not None or str(order.version) != row["subject_version"]:
        return False
    if order.status in {"sent", "cancelled", "closed"}:
        return False
    release = autopilot_release.find(db, row["subject_ref"], order.version)
    if release is not None:
        return autopilot_release.present(db, release, now).can_undo
    return not bool(
        db.execute(
            text("""
        select 1 from autopilot_log
        where subject_type = 'po' and subject_ref = :ref and subject_version = :version
          and id > :source and phase in ('sent', 'undone') limit 1
    """),
            {"ref": row["subject_ref"], "version": row["subject_version"], "source": int(row["undo_ref"])},
        ).scalar()
    )


def page(
    db: Session,
    ctx: TenantContext,
    *,
    case_key: str | None,
    capability: str | None,
    after_id: int,
    limit: int,
    now: datetime,
) -> dict[str, Any]:
    from p2p.agents import advice_cards, recommendations  # noqa: PLC0415

    items: list[FeedEntry] = []
    cursor = after_id
    while len(items) <= limit:
        batch = rows(
            db,
            """
            select * from ai_feed_entry where id > :cursor
            and (cast(:case as text) is null or case_key = :case)
            and (cast(:cap as text) is null or capability = :cap)
            order by id limit :size
            """,
            cursor=cursor,
            case=case_key,
            cap=capability,
            size=limit + 1,
        )
        for row in batch:
            recipient = row["scope_refs"].get("recipient")
            if recipient is None:
                visible = can_read(db, ctx.user_id, _subject(row))
            else:
                rec = recommendations.get(db, row["recommendation_id"]) if recipient == ctx.user_id else None
                visible = bool(rec and advice_cards.can_read(db, ctx, rec, now))
            if visible:
                items.append(
                    render(
                        row,
                        now,
                        can_undo=bool(row["undo_ref"] and _buyer_can_undo(db, ctx, row) and _is_undoable(db, row, now)),
                    )
                )
                if len(items) > limit:
                    break
        if len(batch) <= limit:
            break
        cursor = batch[-1]["id"]
    return {"items": items[:limit], "next_after_id": items[limit - 1]["id"] if len(items) > limit else None}


def undo_row(db: Session, ctx: TenantContext, id_: int) -> dict[str, Any]:
    found = rows(db, "select * from ai_feed_entry where id = :id", id=id_)
    if not found or not can_read(db, ctx.user_id, _subject(found[0])):
        raise capabilities.AIError(404, "not_found", "Feed entry not found")
    row = found[0]
    if row["subject_type"] != "po" or not _buyer_can_undo(db, ctx, row):
        raise capabilities.AIError(403, "forbidden", "A buyer with access to this order must undo it")
    return row


def undo(db: Session, ctx: TenantContext, id_: int, *, version: str, reason: str, now: datetime) -> dict[str, Any]:
    row = undo_row(db, ctx, id_)
    policy = capabilities.require_policy(db, "feed.read", now.astimezone(IST).date(), lock=True)
    autopilot_release.lock_cases(db, autopilot_release.po_cases(db, row["subject_ref"]))
    order = db.execute(
        text("select sent_at, status, version from po where no = :n for update"), {"n": row["subject_ref"]}
    ).first()
    if (
        not row["undo_ref"]
        or row["subject_version"] != version
        or not row["undo_deadline"]
        or now >= row["undo_deadline"]
        or order is None
        or str(order.version) != version
        or order.sent_at is not None
        or order.status in {"sent", "cancelled", "closed"}
        or not _is_undoable(db, row, now)
    ):
        raise capabilities.AIError(409, "undo_unavailable", "The order can no longer be undone")
    got = undo_pending_po(db, ctx, row["subject_ref"], version, reason=reason, now=now)
    if got["status"] != "undone":
        raise capabilities.AIError(409, "undo_unavailable", "The order can no longer be undone")
    audit.record(
        db,
        user(ctx.user_id),
        "ai.feed.undo",
        "po",
        row["subject_ref"],
        after={"version": version, "status": got["status"]},
        reason=reason,
        rule_version=str(policy["revision"]),
    )
    return {"id": id_, "status": "undone"}


def undo_pending_po(
    db: Session, ctx: TenantContext, po_no: str, version: str, *, reason: str, now: datetime
) -> dict[str, str]:
    try:
        with Session(db.connection(), join_transaction_mode="create_savepoint") as domain:
            result = autopilot_release.undo_release(
                domain, ctx.slug, po_no, int(version), user(ctx.user_id), reason, now=now
            )
    except autopilot_release.ReleaseError as exc:
        raise capabilities.AIError(exc.status, "undo_unavailable", str(exc)) from None
    return {"status": str(result["status"])}


@worker.register(ai_jobs.FEED)
def project_job(ctx: worker.JobContext) -> None:
    """Project new feed entries and periodically catch up on late commits."""
    local_day = ctx.now.astimezone(IST).date()
    if ctx.payload.get("daily"):
        tomorrow = local_day + timedelta(days=1)
        worker.enqueue(
            ctx.tenant,
            ai_jobs.FEED,
            {"daily": tomorrow},
            datetime.combine(tomorrow, time.min, tzinfo=IST),
            key=f"daily:{tomorrow}",
        )
    with Session(routing.engine_for(ctx.tenant)) as db:
        capabilities.policy_lock(db, "feed.read")
        policy = capabilities.policy_at(db, "feed.read", local_day)
        if not policy["enabled"]:
            return
        limit = capabilities.int_param(policy["parameters"], "page_max")
        log_id, step_id = backfill(
            db,
            now=ctx.now,
            after_log_id=int(ctx.payload.get("after_log_id", 0)),
            after_step_id=int(ctx.payload.get("after_step_id", 0)),
            limit=limit,
            unprojected_only=True,
        )
        db.commit()
    if log_id != ctx.payload.get("after_log_id", 0) or step_id != ctx.payload.get("after_step_id", 0):
        worker.enqueue(
            ctx.tenant,
            ai_jobs.FEED,
            {"after_log_id": log_id, "after_step_id": step_id},
            ctx.now,
            key=f"{log_id}:{step_id}",
        )
