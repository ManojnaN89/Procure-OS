"""Freshness: is the data an automatic step is about to act on still current? (WP12 12.3, G10)

Each entity the ERP sends has a row: when it last arrived and the company's own threshold in hours. An entity that has
never synced is not tracked, so a company without an ERP connection is never held up by this. An entity past its
threshold is stale, and `paused` says so in one sentence naming the entity and its age — which is what a touchless order
or an automatic set-aside reads before it acts on the figure.

The clock decides here, not the business date: freshness is a measurement of age, not a rule of the working calendar.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import audit
from p2p.platform.sod import Actor

ENTITIES = ("item_master", "bom", "stock", "open_po", "production_plan")
DEFAULTS = {"item_master": 168, "bom": 168, "stock": 24, "open_po": 24, "production_plan": 48}
LABELS = {
    "item_master": "the item master",
    "bom": "the bills of materials",
    "stock": "stock on hand",
    "open_po": "the open orders",
    "production_plan": "the production plan",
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


def _row(db: Session, entity: str) -> dict[str, Any] | None:
    found = (
        db.execute(
            text("select entity, last_synced_at, threshold_hours from erp_freshness where entity = :e"),
            {"e": entity},
        )
        .mappings()
        .first()
    )
    return dict(found) if found is not None else None


def state(db: Session, entity: str, now: datetime | None = None) -> State:
    now = now or datetime.now(UTC)
    row = _row(db, entity)
    if row is None:
        return State(entity, None, Decimal(DEFAULTS.get(entity, 24)), None, False)
    last = row["last_synced_at"]
    threshold = Decimal(row["threshold_hours"])
    if last is None:
        return State(entity, None, threshold, None, False)
    age = Decimal((now - last).total_seconds()) / Decimal(3600)
    return State(entity, last, threshold, age.quantize(Decimal("0.0001")), age > threshold)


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


def record(db: Session, entity: str, *, run_id: int | None = None, at: datetime | None = None) -> None:
    """One entity arrived whole at this moment: the sync's own write, in the run's transaction."""
    when = at or datetime.now(UTC)
    db.execute(
        text(
            "insert into erp_freshness (entity, last_synced_at, last_run_id, threshold_hours, updated_at) "
            "values (:e, :at, :r, :t, now()) on conflict (entity) do update set last_synced_at = :at, "
            "last_run_id = :r, updated_at = now()"
        ),
        {"e": entity, "at": when, "r": run_id, "t": DEFAULTS.get(entity, 24)},
    )


def set_threshold(db: Session, actor: Actor, entity: str, hours: Decimal | int | str, *, reason: str) -> None:
    """The company's own threshold for one entity; a value that is not a positive number of hours is refused."""
    if entity not in ENTITIES:
        raise FreshnessError(f"the ERP sends {', '.join(ENTITIES)}; there is no {entity} to time")
    try:
        value = Decimal(str(hours))
    except Exception:  # noqa: BLE001 - any unreadable value is the same refusal
        raise FreshnessError("the threshold must be a number of hours") from None
    if value <= 0:
        raise FreshnessError("the threshold must be above zero hours")
    before = db.execute(text("select threshold_hours from erp_freshness where entity = :e"), {"e": entity}).scalar()
    db.execute(
        text(
            "insert into erp_freshness (entity, threshold_hours, updated_at) values (:e, :h, now()) "
            "on conflict (entity) do update set threshold_hours = :h, updated_at = now()"
        ),
        {"e": entity, "h": value},
    )
    audit.record(
        db, actor, "erp.freshness", "erp_freshness", entity,
        before={"threshold_hours": str(before)} if before is not None else None,
        after={"threshold_hours": str(value)}, reason=reason,
    )  # fmt: skip
    db.commit()


def listing(db: Session, now: datetime | None = None) -> list[dict[str, Any]]:
    """What the ERP screen shows: each entity, when it last came, how old it is and the threshold it is judged by."""
    return [
        {
            "entity": s.entity,
            "label": s.label,
            "last_synced_at": s.last_synced_at.isoformat() if s.last_synced_at else None,
            "hours_old": None if s.hours_old is None else float(s.hours_old),
            "threshold_hours": float(s.threshold_hours),
            "stale": s.stale,
            "tracked": s.last_synced_at is not None,
            "reason": None if s.last_synced_at is None else s.reason,
        }
        for s in states(db, now=now)
    ]
