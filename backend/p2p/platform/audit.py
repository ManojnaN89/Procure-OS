"""The one place that writes the audit log.

Every service that changes data calls record() in the same transaction.
"""

import json
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import today_is_pinned
from p2p.platform.rows import rows
from p2p.platform.sod import Actor

SYSTEM = Actor("service", "system")
# Who switched in to act as the actor (the development super admin, platform/dev_switch.py); added to every row's `after`.
VIA: ContextVar[str | None] = ContextVar("audit_via", default=None)
# While a demo replays an earlier day (platform/demo_cases.py) its audit rows carry that day's time, not the wall clock.
# A plain module value, like the pinned business date, so the request threads of the demo see it too.
_clock: Callable[[], datetime] | None = None


def set_clock(clock: Callable[[], datetime] | None) -> None:
    global _clock
    _clock = clock


def _json(value: Any) -> str | None:
    return None if value is None else json.dumps(value, default=str, sort_keys=True)


def record(
    db: Session,
    actor: Actor,
    action: str,
    entity: str,
    entity_id: object,
    *,
    before: Any = None,
    after: Any = None,
    reason: str | None = None,
    rule_version: str | None = None,
    model: str | None = None,
    prompt_version: str | None = None,
) -> None:
    """Add an audit row to the caller's transaction; it commits or rolls back with the write it describes."""
    if via := VIA.get():
        after = {**after, "via": via} if isinstance(after, dict) else {"value": after, "via": via}
    db.execute(
        text(
            "insert into audit_event (at, actor_type, actor_id, action, entity, entity_id, before, after, reason, "
            "rule_version, model, prompt_version) values (coalesce(cast(:at as timestamptz), now()), :t, :i, :a, :e, "
            ":eid, cast(:b as jsonb), cast(:af as jsonb), :r, :rv, :m, :pv)"
        ),
        {
            # Only on a pinned demo day: a live company's audit rows always carry the real time.
            "at": _clock() if _clock and today_is_pinned() else None,
            "t": actor.kind,
            "i": actor.id,
            "a": action,
            "e": entity,
            "eid": str(entity_id),
            "b": _json(before),
            "af": _json(after),
            "r": reason,
            "rv": rule_version,
            "m": model,
            "pv": prompt_version,
        },
    )


_ACTIVITY_FIELDS = (
    "status",
    "state",
    "from_status",
    "to_status",
    "version",
    "round",
    "step",
    "line",
    "lines",
    "qty",
    "quantity",
    "new_qty",
    "unit_price",
    "value",
    "taxable",
    "total",
    "new_total",
    "amount",
    "net",
    "accepted",
    "rejected",
    "excess",
    "pending_inspection",
    "po_status",
    "due_date",
    "promised_date",
    "need_by",
    "run_date",
    "complete",
    "queued",
    "available_at",
    "result",
    "outcome",
    "action",
    "policy_revision",
)


def _display_value(value: Any) -> Any:
    if isinstance(value, dict) and all(str(key).isdigit() for key in value):
        return {key: item for key, item in value.items() if isinstance(item, (str, int, bool))}
    return value if isinstance(value, (str, int, bool)) else None


def _changes(before: Any, after: Any, action: str = "") -> list[dict[str, Any]]:
    old = before if isinstance(before, dict) else {}
    new = after if isinstance(after, dict) else {}
    changes = []
    fields = (*_ACTIVITY_FIELDS, "supplier", "number") if action == "rfq.remind" else _ACTIVITY_FIELDS
    for field in fields:
        if field not in new:
            continue
        previous, current = _display_value(old.get(field)), _display_value(new.get(field))
        if previous != current:
            changes.append({"field": field, "before": previous, "after": current})
    return changes


def _activity_actor(row: dict[str, Any]) -> str:
    kind, actor_id = row["actor_type"], row["actor_id"]
    if kind == "user":
        return row["person_name"] or "Former user"
    if kind in {"service", "rule"} and actor_id.split(".")[0] == "autopilot":
        return "Autopilot"
    return "Supplier" if kind == "service" and actor_id.startswith("supplier-link:") else "System"


def activity(
    db: Session, entity: str, ref: str, *, after_id: int, limit: int, include_reason: bool = False
) -> dict[str, Any]:
    """Chronological, record-only audit projection. The route checks read access before calling."""
    events = rows(
        db,
        """
        with target as (
            select cast(:entity as text) as entity, cast(:ref as text) as ref, cast(:after as bigint) as cursor_id
        ), related(entity, entity_id) as (
            select entity, ref from target
            union all select 'quote', q.no from target t join quote q on q.rfq_no = t.ref where t.entity = 'rfq'
            union all select 'payment', p.no from target t join payment p on p.run_no = t.ref
                where t.entity = 'payment_run'
            union all select 'receipt_excess', x.id::text from target t join receipt_excess x on x.gr_no = t.ref
                where t.entity = 'goods_receipt'
            union all select 'autopilot_log', l.id::text from target t
                join autopilot_log l on l.subject_type = t.entity and l.subject_ref = t.ref
        ), record_events as (
            select a.id, a.at, a.action, a.actor_type, a.actor_id, a.before, a.after, a.reason
            from audit_event a join related r using (entity, entity_id)
            union all
            select a.id, a.at, a.action, a.actor_type, a.actor_id, a.before, a.after, a.reason
            from target t join audit_event a on a.entity = t.entity and starts_with(a.entity_id, t.ref || '/')
            where t.entity in ('request', 'po', 'rfq')
        )
        select a.*, coalesce(u.display_name, o.name) as person_name
        from record_events a
        cross join target t
        left join user_profile u on a.actor_type = 'user' and u.user_id::text = replace(a.actor_id, 'user:', '')
        left join org_user o on a.actor_type = 'user' and o.code = a.actor_id
        left join record_events cursor_event on cursor_event.id = t.cursor_id
        where a.action <> 'demo.history_date'
          and (t.cursor_id = 0 or (a.at, a.id) > (cursor_event.at, cursor_event.id))
        order by a.at, a.id limit :limit
        """,
        entity=entity,
        ref=ref,
        after=after_id,
        limit=limit + 1,
    )
    return {
        "items": [
            {
                "id": row["id"],
                "at": row["at"],
                "action": row["action"],
                "actor": _activity_actor(row),
                "changes": _changes(row["before"], row["after"], row["action"]),
                **({"reason": row["reason"]} if include_reason else {}),
            }
            for row in events[:limit]
        ],
        "next_after_id": events[limit - 1]["id"] if len(events) > limit else None,
    }


CHAINED = ("audit_event", "setup_change")


@dataclass(frozen=True)
class ChainBreak:
    """Where a chain breaks, for diagnosis without the rows' contents: the first failing id, its neighbours, and the
    hash the row should have against the one stored."""

    table: str
    id: int
    reason: str
    previous_id: int | None = None
    next_id: int | None = None
    expected_hash: str | None = None
    stored_hash: str | None = None


def verify_chain(db: Session, table: str = "audit_event") -> ChainBreak | None:
    """Walk a hash-chained table (migration 0059) in id order; the first row that does not link, or None when whole.

    A row whose content was changed no longer matches its own hash; a row taken out leaves the next one pointing at a
    hash that is not before it. Rows taken off the end leave no trace here: that needs the last hash kept elsewhere
    (a company's archive keeps it, `tenant_archive`).
    """
    if table not in CHAINED:
        raise ValueError(f"{table} has no hash chain")
    found = db.execute(
        text(
            "select id, altered, prev_id, next_id, expected, stored from (select id, "  # noqa: S608
            "row_hash is distinct from chain_row_hash(prev_hash, t) as altered, "
            "prev_hash is distinct from coalesce(lag(row_hash) over (order by id), repeat('0', 64)) as unlinked, "
            "lag(id) over (order by id) as prev_id, lead(id) over (order by id) as next_id, "
            "chain_row_hash(prev_hash, t) as expected, row_hash as stored "
            f"from {table} t) x where altered or unlinked order by id limit 1"  # the table is one of CHAINED
        )
    ).first()
    if found is None:
        return None
    reason = (
        "the row was changed after it was written" if found.altered else "the row before it is missing or was changed"
    )
    return ChainBreak(table, found.id, reason, found.prev_id, found.next_id, found.expected, found.stored)
