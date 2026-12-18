"""Versioned ERP schedules and the local planning follow-up."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autopilot
from p2p.erp import freshness, ownership
from p2p.erp import sync as syncing
from p2p.formulas.calendar import business_now, business_today
from p2p.mrp import service as mrp
from p2p.platform import audit, routing, worker
from p2p.platform.sod import Actor

JOB = "erp_sync"
POST_JOB = "erp_post"
MRP_JOB = "mrp.run"
DEFAULT_TIME = time(5)
DEFAULT_ZONE = "Asia/Kolkata"
MRP_INPUTS = ("item_master", "bom", "stock", "open_po", "production_plan")
DEMAND_INPUTS = {"production_order_line", "sales_orders", "demand_plan", "erp_purchase_requests"}


@dataclass(frozen=True)
class Schedule:
    connection_id: int
    cadence: str
    local_time: time
    time_zone: str
    revision: int
    effective_from: date

    def response(self) -> dict[str, Any]:
        return {
            "connection_id": self.connection_id,
            "cadence": self.cadence,
            "local_time": self.local_time.isoformat(timespec="minutes"),
            "time_zone": self.time_zone,
            "revision": self.revision,
            "effective_from": self.effective_from.isoformat(),
        }


def seed(db: Session, actor: Actor, connection_id: int) -> None:
    made = db.execute(
        text(
            "insert into erp_sync_policy_version "
            "(connection_id, revision, effective_from, cadence, local_time, time_zone, actor, reason) "
            "values (:c, 1, :day, 'daily', :at, :zone, :actor, 'Initial ERP schedule') "
            "on conflict do nothing returning revision"
        ),
        {"c": connection_id, "day": date.min, "at": DEFAULT_TIME, "zone": DEFAULT_ZONE, "actor": actor.identity},
    ).scalar()
    if made:
        audit.record(
            db,
            actor,
            "erp.schedule_default",
            "erp_connection",
            connection_id,
            after={"cadence": "daily", "local_time": DEFAULT_TIME.isoformat(), "time_zone": DEFAULT_ZONE},
        )
    freshness.seed(db, actor)


def policy(db: Session, connection_id: int) -> Schedule:
    syncing._connection(db, connection_id)
    row = (
        db.execute(
            text(
                "select connection_id, cadence, local_time, time_zone, revision, effective_from "
                "from erp_sync_policy_version where connection_id = :c and effective_from <= :day "
                "order by effective_from desc, revision desc limit 1"
            ),
            {"c": connection_id, "day": business_today()},
        )
        .mappings()
        .first()
    )
    if row is None:
        return Schedule(connection_id, "daily", DEFAULT_TIME, DEFAULT_ZONE, 0, date.min)
    return Schedule(**row)


def set_schedule(
    db: Session,
    actor: Actor,
    connection_id: int,
    *,
    tenant: str,
    cadence: str,
    local_time: str,
    time_zone: str,
    expected_revision: int,
    reason: str,
) -> Schedule:
    try:
        at = time.fromisoformat(local_time)
        ZoneInfo(time_zone)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError("use a valid local time and IANA time zone") from None
    if cadence not in {"daily", "hourly"} or at.tzinfo or at.second or at.microsecond or not reason.strip():
        raise ValueError("give a daily or hourly cadence, a local time to the minute and a reason")
    if (
        db.execute(text("select id from erp_connection where id = :c for update"), {"c": connection_id}).scalar()
        is None
    ):
        raise syncing.ErpError("there is no such ERP connection")
    old = policy(db, connection_id)
    if old.revision != expected_revision:
        raise syncing.ErpError("schedule revision changed")
    new = Schedule(connection_id, cadence, at, time_zone, old.revision + 1, business_today())
    db.execute(
        text(
            "insert into erp_sync_policy_version "
            "(connection_id, revision, effective_from, cadence, local_time, time_zone, actor, reason) "
            "values (:connection_id, :revision, :effective_from, :cadence, :local_time, :time_zone, :actor, :reason)"
        ),
        {
            **new.response(),
            "local_time": at,
            "effective_from": new.effective_from,
            "actor": actor.identity,
            "reason": reason,
        },
    )
    ownership.record_settings(
        db,
        actor,
        tenant=tenant,
        area="schedule",
        key=str(connection_id),
        old=old.response(),
        new=new.response(),
        reason=reason,
    )
    db.commit()
    schedule(db, tenant, connection_id)
    return new


def _slot(now: datetime, policy: Schedule, *, inclusive: bool) -> datetime:
    zone = ZoneInfo(policy.time_zone)
    local = now.astimezone(zone)
    if policy.cadence == "hourly":
        hours = local.replace(minute=policy.local_time.minute, second=0, microsecond=0)
        slot = hours
        interval = timedelta(hours=1)
    else:
        slot = datetime.combine(local.date(), policy.local_time, tzinfo=zone)
        interval = timedelta(days=1)
    if slot < local or (slot == local and not inclusive):
        slot += interval
    return slot.astimezone(UTC)


def next_run(now: datetime, at: time = DEFAULT_TIME) -> datetime:
    return _slot(now, Schedule(0, "daily", at, DEFAULT_ZONE, 0, date.min), inclusive=False)


def _queue(tenant: str, policy: Schedule, slot: datetime) -> int | None:
    return worker.enqueue(
        tenant,
        JOB,
        {"connection_id": policy.connection_id, "slot": slot.isoformat(), "revision": policy.revision},
        slot,
        key=f"connection:{policy.connection_id}:{policy.revision}:{slot.isoformat()}",
    )


def _enabled(connection: dict[str, Any]) -> bool:
    return connection["kind"] in {"sftp", "api"} or bool(connection["config"].get("scheduled_simulation"))


def schedule(db: Session, tenant: str, connection_id: int, now: datetime | None = None) -> int | None:
    connection = syncing._connection(db, connection_id)
    if not _enabled(connection):
        return None
    active = policy(db, connection_id)
    return _queue(tenant, active, _slot(now or business_now(), active, inclusive=True))


@worker.register(JOB)
def _run(ctx: worker.JobContext) -> None:
    connection_id = int(ctx.payload["connection_id"])
    with Session(routing.engine_for(ctx.tenant)) as db:
        try:
            connection = syncing._connection(db, connection_id)
        except syncing.ErpError:
            return
        if not _enabled(connection):
            return
        active = policy(db, connection_id)
        if ctx.payload.get("revision", active.revision) != active.revision:
            return
        scheduled = datetime.fromisoformat(str(ctx.payload["slot"])) if "slot" in ctx.payload else ctx.now
        # The delivered slot can be ahead of a pinned worker clock.
        _queue(ctx.tenant, active, _slot(max(ctx.now, scheduled), active, inclusive=False))
        if scheduled > ctx.now:
            return
        syncing.sync(
            db,
            audit.SYSTEM,
            connection_id=connection_id,
            trigger="schedule",
            tenant=ctx.tenant,
            now=ctx.now,
            scheduled_for=scheduled,
        )


def mrp_inputs(connection: dict[str, Any]) -> tuple[str, ...]:
    extra = connection["config"].get("mrp_demand_entities") or []
    return (*MRP_INPUTS, *(entity for entity in extra if entity in DEMAND_INPUTS))


def enqueue_mrp(tenant: str, run_id: int, connection_id: int, *, now: datetime) -> None:
    worker.enqueue(tenant, MRP_JOB, {"run_id": run_id, "connection_id": connection_id}, now, key=f"erp-sync:{run_id}")


@worker.register(MRP_JOB)
def _run_mrp(ctx: worker.JobContext) -> None:
    run_id, connection_id = int(ctx.payload["run_id"]), int(ctx.payload["connection_id"])
    with Session(routing.engine_for(ctx.tenant)) as db:
        run = (
            db.execute(
                text(
                    "select status, mrp_completed, entities from erp_sync_run "
                    "where id = :r and connection_id = :c for update"
                ),
                {"r": run_id, "c": connection_id},
            )
            .mappings()
            .first()
        )
        day = business_today()
        if run is None or run["mrp_completed"] or autopilot.stage_mode(db, "mrp", day) != "local":
            return
        connection = syncing._connection(db, connection_id)
        inputs = mrp_inputs(connection)
        if run["status"] != "complete" or any(run["entities"].get(e, {}).get("status") != "complete" for e in inputs):
            return
        source = syncing.external_system(connection)
        if source.startswith("sap:") and any(run["entities"][e].get("source_system") != source for e in inputs):
            return
        facts = [
            {
                "entity": state.entity,
                "required": True,
                "stale": state.stale,
                "last_synced_at": state.last_synced_at,
                "threshold_hours": state.threshold_hours,
            }
            for state in (freshness.state(db, e, ctx.now, connection_id=connection_id, required=True) for e in inputs)
        ]
        decision = autopilot.may_do(
            db,
            ctx.tenant,
            MRP_JOB,
            f"erp-sync:{run_id}",
            subject={"type": "erp_sync_run", "ref": str(run_id), "version": run_id, "location": None},
            facts={"freshness": facts, "rules": [{"resolved": True, "version": mrp.RULE_VERSION, "ref": "mrp"}]},
            now=ctx.now,
            attempt_key=f"erp-sync:{run_id}",
        )
        allowed = decision["allowed"] if isinstance(decision, dict) else decision.allowed
        if allowed:
            # The existing MRP service commits its own work. Hold that commit under the run marker.
            with Session(bind=db.connection(), join_transaction_mode="create_savepoint") as writer:
                mrp.run(writer, audit.SYSTEM, today=day, release_by_autopilot=True)
            db.execute(text("update erp_sync_run set mrp_completed = true where id = :r"), {"r": run_id})
            audit.record(db, audit.SYSTEM, "erp.local_mrp", "erp_sync_run", run_id)
        db.commit()


@worker.register(POST_JOB)
def _post(ctx: worker.JobContext) -> None:
    """One document's next attempt; a failure waits its back-off and is queued again, the last one leaves a case."""
    from p2p.erp import outbound  # noqa: PLC0415 - only this job needs the posting service

    posting_id = int(ctx.payload["posting_id"])
    with Session(routing.engine_for(ctx.tenant)) as db:
        try:
            posted = outbound.attempt(db, audit.SYSTEM, posting_id, tenant=ctx.tenant)
        except outbound.PostingError:
            return  # already posted, or given up: nothing left to queue
    if posted["status"] == "pending" and posted["next_attempt_at"]:
        queue_attempt(ctx.tenant, posting_id, datetime.fromisoformat(str(posted["next_attempt_at"])))


def queue_attempt(tenant: str, posting_id: int, when: datetime) -> int | None:
    """Queue the next attempt of a posting for the moment its back-off allows, one at a time."""
    return worker.enqueue(tenant, POST_JOB, {"posting_id": posting_id}, when, key=f"posting:{posting_id}")
