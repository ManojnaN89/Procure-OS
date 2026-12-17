"""Freshness: is the data an automatic step is about to act on still current? (WP12 12.3, G10)

Connected exports and demand file imports record when each entity last arrived. An entity past its
threshold is stale, and `paused` says so in one sentence naming the entity and its age — which is what a touchless order
or an automatic set-aside reads before it acts on the figure.

The clock decides here, not the business date: freshness is a measurement of age, not a rule of the working calendar.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.erp import ownership
from p2p.erp.base import DEMAND_FILE_KINDS, ENTITIES, LEGACY_ENTITIES
from p2p.formulas.calendar import business_now, business_today
from p2p.platform import audit
from p2p.platform.sod import Actor

# How old a feed may be before it is stale (WP12): the item master and bills change rarely, the production plan moves
# daily, everything else comes with one nightly sync plus two hours. A company's own saved limit wins.
DEFAULT_HOURS = {"item_master": 168, "bom": 168, "production_plan": 48}
OTHER_HOURS = 26
INITIAL_REASON = "Initial ERP freshness policy"
NEW_DEFAULT_REASON = "New default for this kind of feed"
LABELS = {
    "item_master": "the item master",
    "bom": "the bills of materials",
    "stock": "stock on hand",
    "open_po": "the open orders",
    "production_plan": "the production plan",
    "production_order_line": "production order components",
    "mrp_results": "MRP results",
    "sales_orders": "sales orders",
    "demand_plan": "the demand plan",
    "erp_purchase_requests": "ERP purchase requisitions",
}


class FreshnessError(Exception):
    pass


@dataclass(frozen=True)
class State:
    entity: str
    last_synced_at: datetime | None
    threshold_hours: Decimal
    hours_old: Decimal | None  # None: never synced, so not tracked
    stale: bool
    revision: int | None = None
    connection_id: int | None = None

    @property
    def label(self) -> str:
        return LABELS.get(self.entity, self.entity)

    @property
    def reason(self) -> str:
        if self.last_synced_at is None:
            return f"{self.label} has not come from the ERP yet"
        age = (self.hours_old or Decimal(0)).quantize(Decimal("0.1"))
        return (
            f"{self.label} last came from the ERP {age} hours ago, past the "
            f"{self.threshold_hours.normalize():f} hours this company allows"
        )


def default_hours(entity: str) -> int:
    return DEFAULT_HOURS.get(entity, OTHER_HOURS)


def seed(db: Session, actor: Actor) -> None:
    """Install the company's defaults while preserving explicit migrated values. A limit still on the untouched first
    default of an older release moves to today's default for its kind as the next revision (audited); a limit anyone
    has saved is never changed."""
    hours = [default_hours(e) for e in ENTITIES]
    entities = list(ENTITIES)
    made = (
        db.execute(
            text(
                "insert into erp_freshness_policy_version "
                "(entity, revision, effective_from, threshold_hours, actor, reason) "
                "select e, 1, :effective, h, :actor, :reason "
                "from unnest(cast(:entities as text[]), cast(:hours as numeric[])) as t(e, h) "
                "on conflict do nothing returning entity"
            ),
            {
                "entities": entities,
                "hours": hours,
                "effective": date.min,
                "actor": actor.identity,
                "reason": INITIAL_REASON,
            },
        )
        .scalars()
        .all()
    )
    if made:
        audit.record(
            db, actor, "erp.freshness_defaults", "erp_freshness_policy_version", "initial",
            after={"hours": dict(zip(entities, hours, strict=True))},
        )  # fmt: skip
    moved = db.execute(
        text(
            "insert into erp_freshness_policy_version "
            "(entity, revision, effective_from, threshold_hours, actor, reason) "
            "select p.entity, 2, :day, t.h, :actor, :reason "
            "from unnest(cast(:entities as text[]), cast(:hours as numeric[])) as t(e, h) "
            "join erp_freshness_policy_version p on p.entity = t.e and p.connection_id is null "
            "where p.revision = 1 and p.reason = :initial and p.threshold_hours <> t.h "
            "and not exists (select 1 from erp_freshness_policy_version q "
            "where q.entity = t.e and q.connection_id is null and q.revision > 1) "
            "on conflict do nothing returning entity, threshold_hours"
        ),
        {
            "entities": entities, "hours": hours, "day": business_today(), "actor": actor.identity,
            "reason": NEW_DEFAULT_REASON, "initial": INITIAL_REASON,
        },
    ).all()  # fmt: skip
    if moved:
        audit.record(
            db, actor, "erp.freshness_defaults", "erp_freshness_policy_version", "new_defaults",
            after={"hours": {str(r[0]): int(r[1]) for r in moved}},
        )  # fmt: skip


def _policy(db: Session, entity: str, connection_id: int | None) -> Any:
    return (
        db.execute(
            text(
                "select threshold_hours, revision from erp_freshness_policy_version where entity = :e "
                "and (connection_id is null or connection_id = :c) and effective_from <= :day "
                "order by connection_id desc nulls last, effective_from desc, revision desc limit 1"
            ),
            {"e": entity, "c": connection_id, "day": business_today()},
        )
        .mappings()
        .first()
    )


def _file_stamp(db: Session, entity: str) -> datetime | None:
    kind = DEMAND_FILE_KINDS.get(entity)
    if kind is None:
        return None
    # Uploads record per-file validation counts. Connector loads use a different shape in this same history.
    stamp: datetime | None = db.execute(
        text("""
        select max(imported_at) from demand_import
        cross join lateral (select files -> cast(:kind as text) as summary) f
        where summary ? 'mapping_version'
          and (summary ->> 'rejected' = '0' or summary ->> 'loaded' <> '0'
               or summary ->> 'already_loaded' <> '0' or summary ->> 'changed' <> '0')
    """),
        {"kind": kind},
    ).scalar_one()
    return stamp


def required_entities(db: Session, entities: list[str] | tuple[str, ...]) -> list[str]:
    """Which of this company's feeds the step reads, including configured feeds yet to arrive."""
    from p2p.erp.sync import configured_entities  # noqa: PLC0415 - the sync service also uses freshness

    connections = db.execute(text("select kind, config from erp_connection where status = 'connected'")).mappings()
    expected = {entity for connection in connections for entity in configured_entities(dict(connection))}
    observed = db.execute(
        text("""
        select distinct o.entity from erp_sync_observation o join erp_connection c on c.id = o.connection_id
        where c.status = 'connected' and o.entity = any(:entities)
    """),
        {"entities": list(entities)},
    ).scalars()
    expected.update(observed)
    return [entity for entity in entities if entity in expected or _file_stamp(db, entity) is not None]


def _row(db: Session, entity: str, *, connection_id: int | None = None) -> dict[str, Any]:
    """Read the observation and its threshold before calculating the age."""
    observation = (
        db.execute(
            text(
                "select connection_id, last_synced_at from erp_sync_observation o "
                "join erp_connection c on c.id = o.connection_id where entity = :e "
                "and (connection_id = :c or (cast(:c as bigint) is null and c.status = 'connected')) "
                "order by last_synced_at desc, connection_id limit 1"
            ),
            {"e": entity, "c": connection_id},
        )
        .mappings()
        .first()
    )
    last = observation["last_synced_at"] if observation else None
    uploaded = _file_stamp(db, entity) if connection_id is None else None
    if uploaded is not None and (last is None or uploaded > last):
        last = uploaded
    elif observation is not None:
        connection_id = observation["connection_id"]
    elif connection_id is None:
        connection_id = db.execute(text("select min(id) from erp_connection where status = 'connected'")).scalar()
    policy = _policy(db, entity, connection_id)
    return {
        "connection_id": connection_id,
        "last_synced_at": last,
        "threshold_hours": policy["threshold_hours"] if policy else default_hours(entity),
        "revision": policy["revision"] if policy else None,
    }


def state(
    db: Session,
    entity: str,
    now: datetime | None = None,
    *,
    connection_id: int | None = None,
    required: bool = False,
) -> State:
    now = now or business_now()
    row = _row(db, entity) if connection_id is None else _row(db, entity, connection_id=connection_id)
    threshold = Decimal(row["threshold_hours"])
    revision = row.get("revision")
    connection_id = row.get("connection_id", connection_id)
    last = row["last_synced_at"]
    if last is None:
        return State(entity, None, threshold, None, required, revision, connection_id)
    elapsed = now - last
    seconds = Decimal(elapsed.days * 86400 + elapsed.seconds) + Decimal(elapsed.microseconds).scaleb(-6)
    age = seconds / Decimal(3600)
    return State(
        entity, last, threshold, age.quantize(Decimal("0.0001")), seconds > threshold * 3600, revision, connection_id
    )


def states(
    db: Session, entities: list[str] | tuple[str, ...] | None = None, now: datetime | None = None
) -> list[State]:
    wanted = list(entities) if entities is not None else list(ENTITIES)
    return [state(db, e, now) for e in wanted]


def stale(db: Session, entities: list[str] | tuple[str, ...] | None = None, now: datetime | None = None) -> list[State]:
    """Only the tracked entities past their threshold; a company with no ERP connection has none."""
    return [s for s in states(db, entities, now) if s.stale]


def paused(db: Session, entities: list[str] | tuple[str, ...] | None = None, now: datetime | None = None) -> str | None:
    """Why the automatic steps that read these entities must wait, or None when they may go ahead."""
    late = stale(db, entities, now)
    if not late:
        return None
    return "the ERP data is stale: " + "; ".join(s.reason for s in late) + ". Sync it before this runs by itself"


def record(db: Session, entity: str, *, connection_id: int, run_id: int, at: datetime) -> None:
    """Advance a feed's watermark when its clean export is newer."""
    db.execute(
        text(
            "insert into erp_sync_observation (connection_id, entity, last_synced_at, last_run_id) "
            "values (:c, :e, :at, :r) on conflict (connection_id, entity) do update "
            "set last_synced_at = excluded.last_synced_at, last_run_id = excluded.last_run_id "
            "where erp_sync_observation.last_synced_at < excluded.last_synced_at"
        ),
        {"c": connection_id, "e": entity, "at": at, "r": run_id},
    )


def set_threshold(
    db: Session,
    actor: Actor,
    entity: str,
    hours: Decimal | int | str,
    *,
    reason: str,
    connection_id: int | None = None,
    expected_revision: int | None = None,
    tenant: str | None = None,
) -> None:
    if entity not in ENTITIES:
        raise FreshnessError(f"there is no {entity} to time")
    try:
        value = Decimal(str(hours))
    except ArithmeticError:
        raise FreshnessError("the threshold must be a number of hours") from None
    if not value.is_finite() or value <= 0:
        raise FreshnessError("the threshold must be above zero hours")
    if not reason.strip():
        raise FreshnessError("give a reason for changing the threshold")
    db.execute(text("select pg_advisory_xact_lock(hashtext('erp_freshness_policy'))"))
    seed(db, actor)
    old = _policy(db, entity, connection_id)
    if expected_revision is not None and (old["revision"] if old else 0) != expected_revision:
        raise FreshnessError("freshness revision changed")
    revision = db.execute(
        text(
            "select coalesce(max(revision), :fallback) + 1 from erp_freshness_policy_version "
            "where entity = :e and connection_id is not distinct from cast(:c as bigint)"
        ),
        {"e": entity, "c": connection_id, "fallback": old["revision"] if old else 0},
    ).scalar_one()
    db.execute(
        text(
            "insert into erp_freshness_policy_version "
            "(entity, connection_id, revision, effective_from, threshold_hours, actor, reason) "
            "values (:e, :c, :revision, :day, :hours, :actor, :reason)"
        ),
        {
            "e": entity,
            "c": connection_id,
            "revision": revision,
            "day": business_today(),
            "hours": value,
            "actor": actor.identity,
            "reason": reason,
        },
    )
    ownership.record_settings(
        db,
        actor,
        tenant=tenant,
        area="freshness",
        key=f"{connection_id or 'company'}:{entity}",
        old=dict(old) if old else None,
        new={"threshold_hours": value, "revision": revision},
        reason=reason,
    )
    db.commit()


def listing(db: Session, now: datetime | None = None, *, connection_id: int | None = None) -> list[dict[str, Any]]:
    """What the ERP screen shows: each entity, when it last came, how old it is and the threshold it is judged by."""
    if connection_id is None:
        configured = set(
            db.execute(
                text(
                    "select entity from erp_sync_observation union "
                    "select entity from erp_freshness_policy_version "
                    "where (revision > 1 and reason <> :moved) or reason = 'Existing explicit threshold'"
                ),
                {"moved": NEW_DEFAULT_REASON},
            ).scalars()
        )
        configured.update(entity for entity in DEMAND_FILE_KINDS if _file_stamp(db, entity) is not None)
        entities = (*LEGACY_ENTITIES, *(e for e in ENTITIES if e in configured and e not in LEGACY_ENTITIES))
    else:
        entities = (*LEGACY_ENTITIES, *(e for e in ENTITIES if e not in LEGACY_ENTITIES))
    return [
        {
            "entity": s.entity,
            "connection_id": s.connection_id,
            "revision": s.revision,
            "label": s.label,
            "last_synced_at": s.last_synced_at.isoformat() if s.last_synced_at else None,
            "hours_old": None if s.hours_old is None else float(s.hours_old),
            "threshold_hours": float(s.threshold_hours),
            "stale": s.stale,
            "tracked": s.last_synced_at is not None,
            "reason": None if s.last_synced_at is None else s.reason,
        }
        for s in (state(db, entity, now, connection_id=connection_id) for entity in entities)
    ]
