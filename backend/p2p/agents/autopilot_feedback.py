"""In-app Autopilot notices for people who can open the linked record."""

from collections import defaultdict
from datetime import datetime
from math import ceil
from urllib.parse import quote

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autopilot, capabilities
from p2p.agents.autopilot_policy import require_tenant
from p2p.formulas.words import count
from p2p.platform import audit, notifications
from p2p.platform.rows import rows
from p2p.platform.sod import Actor

ACTOR = Actor("service", "autopilot")
QUEUES = {
    "material_request": ("material.manage", "mrp.run"),
    "request": ("rfq.create",),
    "rfq": ("rfq.create", "rfq.send"),
    "po": ("po.create", "po.send"),
}
DemandState = tuple[str, str | None, int | None]


def _user(identity: str | None) -> int | None:
    value = (identity or "").removeprefix("user:")
    return int(value) if value.isdecimal() else None


def _publish(
    db: Session,
    tenant: str,
    kind: str,
    no: str,
    title: str,
    *,
    people: set[int | None],
    stopped: bool = False,
    task_id: int | None = None,
) -> None:
    from p2p.invoices.track import Reader

    actions = QUEUES[kind]
    candidates = set(people)
    if actions:
        candidates.update(
            db.execute(
                text(
                    "select distinct r.user_id from user_role r join role_permission p on p.role = r.role "
                    "where p.action = any(:actions)"
                ),
                {"actions": list(actions)},
            ).scalars()
        )
    notice = "autopilot_stop" if stopped else "autopilot_progress"
    for user_id in sorted(set(capabilities.active_people(tenant)).intersection(candidates)):
        reader = Reader(db, user_id)
        if user_id not in people and not reader.has(kind, no, *actions):
            continue
        if "track.view" not in reader.grants or not reader.can_read(kind, no):
            continue
        nid = notifications.notify(
            db,
            tenant,
            user_id,
            notice,
            title,
            link=f"#/track/{quote(no, safe='')}",
            task_id=task_id,
            email=False,
            commit=False,
        )
        audit.record(db, ACTOR, "notification.create", "notification", nid, after={"user_id": user_id, "kind": notice})


def demand(db: Session, tenant: str, before: dict[int, DemandState]) -> None:
    """One notice per order and outcome, from lines changed by this evaluation."""
    if not before:
        return
    require_tenant(db, tenant)
    grouped: dict[tuple[str, str, str, str], set[int]] = defaultdict(set)
    people: dict[tuple[str, str, str, str], set[int | None]] = defaultdict(set)
    task_ids: dict[tuple[str, str, str, str], set[int | None]] = defaultdict(set)
    for line in rows(
        db,
        """
        select distinct d.id, d.status, d.disposition, d.task_id, d.requester, t.assignee,
               m.no, m.order_no, i.imported_by, m.requested_by, m.created_by,
               ml.reserved_qty + ml.issued_qty >= ml.need_qty as covered,
               last_stop.reason_code, last_stop.reason_text
        from autopilot_demand_line d join autopilot_demand_link l on l.demand_id = d.id
        join material_request_line ml on ml.mr_no = l.document_ref and ml.line_no::text = l.document_line
        join material_request m on m.no = ml.mr_no
        join material_requirement q on q.id = ml.requirement_id
        join demand_import i on i.id = q.import_id
        left join task t on t.id = d.task_id
        left join lateral (
            select reason_code, reason_text from autopilot_log a where a.decision = 'stop'
              and a.task_id is not distinct from d.task_id
              and ((a.subject_type = 'autopilot_demand_line' and a.subject_ref = d.id::text)
                   or (a.subject_type = 'request' and a.task_id is not null))
            order by a.id desc limit 1
        ) last_stop on true
        where d.id = any(:ids) and l.document_type = 'material_request' and l.role = 'origin'
          and d.status in ('submitted', 'held') and ml.status <> 'cancelled'
          and (exists (select 1 from autopilot_demand_link origin where origin.demand_id = d.id
                       and origin.document_type = 'requirement' and origin.document_ref = q.id::text
                       and origin.role = 'origin')
               or (d.source_kind in ('manual', 'plain_words') and d.first_seen_at >= m.created_at))
        """,
        ids=list(before),
    ):
        state = line["status"], line["disposition"], line["task_id"]
        if state == before[line["id"]]:
            continue
        if state[0] == "held":
            if line["reason_text"] is None and line["task_id"] is None:
                continue
            reason = autopilot.STALE_ERP_REASON if line["reason_code"] == "stale_data" else line["reason_text"]
            verb, reason = "held", reason or "Needs review"
        elif state[1] == "automatic_request":
            verb, reason = "is buying", ""
        else:
            verb, reason = ("covered" if line["covered"] else "checked"), ""
        key = line["no"], line["order_no"], verb, reason
        grouped[key].add(line["id"])
        task_ids[key].add(line["task_id"])
        people[key].update(
            {
                _user(line["imported_by"]),
                _user(line["created_by"]),
                line["assignee"],
                notifications.login_of(db, tenant, line["requester"] or line["requested_by"]),
            }
        )
    for key, ids in grouped.items():
        no, order, verb, reason = key
        title = f"Automated action {verb} {count(len(ids), 'line')} of {order}"
        if verb == "covered":
            title += " from stock"
        if reason:
            title += f": {reason}"
        task_id = next(iter(task_ids[key])) if verb == "held" and len(task_ids[key]) == 1 else None
        _publish(db, tenant, "material_request", no, title, people=people[key], stopped=verb == "held", task_id=task_id)


def record(
    db: Session,
    tenant: str,
    kind: str,
    no: str,
    title: str,
    *,
    assignee: int | None = None,
    stopped: bool = False,
    task_id: int | None = None,
) -> None:
    require_tenant(db, tenant)
    if kind == "request":
        found = rows(db, "select coalesce(requester, owner_code) as person from request where no = :no", no=no)
    elif kind == "rfq":
        found = rows(db, "select null as person from rfq where no = :no", no=no)
    elif kind == "po":
        found = rows(db, "select null as person from po where no = :no", no=no)
    else:
        return
    if not found:
        return
    requester = notifications.login_of(db, tenant, found[0]["person"])
    makers = db.execute(
        text(
            "select distinct actor_id from audit_event where entity = :kind and entity_id = :no and actor_type = 'user'"
            " and action = any(:actions)"
        ),
        {"kind": kind, "no": no, "actions": [f"{kind}.create", f"{kind}.submit"]},
    ).scalars()
    _publish(
        db,
        tenant,
        kind,
        no,
        title,
        people={assignee, requester, *(_user(actor) for actor in makers)},
        stopped=stopped,
        task_id=task_id,
    )


def po_queued(db: Session, tenant: str, no: str, supplier_code: str, now: datetime, available_at: datetime) -> None:
    require_tenant(db, tenant)
    supplier = db.execute(
        text("select coalesce(trade_name, legal_name) from supplier where code = :code"), {"code": supplier_code}
    ).scalar_one()
    minutes = ceil((available_at - now).total_seconds() / 60)
    when = f"in {minutes} min (undo)" if minutes > 0 else "now"
    record(db, tenant, "po", no, f"{no} goes to {supplier} {when}")
