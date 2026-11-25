"""The scheduled ERP sync: one job per connection, at the connection's own hour.

An `sftp` (folder drop) or `api` connection is pulled every morning at 05:00 India time, before the store check, so the
day's plan is in before anything is planned on it. A `simulated` connection is never pulled by the worker: the demo
company syncs when the administrator presses Sync now, so a reset stays repeatable.

One job key per connection (`connection:<id>`) and the next morning's run is queued when this one finishes, so the
schedule is idempotent: queueing it again while a run waits or runs does nothing.
"""

from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.erp import sync as syncing
from p2p.formulas.calendar import IST
from p2p.platform import audit, routing, tenants, worker

JOB = "erp_sync"
AT = time(5, 0)  # India time, after the night's export and before the 05:30 store check
KINDS = ("sftp", "api")
POST_JOB = "erp_post"


def next_run(now: datetime, at: time = AT) -> datetime:
    """`at` India time on the next calendar day (an ERP export does not take weekends off)."""
    tomorrow: date = now.astimezone(IST).date() + timedelta(days=1)
    return datetime.combine(tomorrow, at, tzinfo=IST).astimezone(UTC)


def _queue(tenant: str, connection_id: int, run_at: datetime, *, exclude_id: int | None = None) -> int | None:
    if exclude_id is not None:  # the running job releases its own key first, so the next morning can be queued
        with tenants.control_engine().begin() as c:
            c.execute(text("update job set dedupe_key = null where id = :i"), {"i": exclude_id})
    return worker.enqueue(tenant, JOB, {"connection_id": connection_id}, run_at, key=f"connection:{connection_id}")


def schedule(db: Session, tenant: str, connection_id: int, now: datetime | None = None) -> int | None:
    """Queue this connection's next run unless it already waits; a simulated connection queues nothing."""
    kind = db.execute(text("select kind from erp_connection where id = :i"), {"i": connection_id}).scalar()
    if kind not in KINDS:
        return None
    return _queue(tenant, connection_id, next_run(now or datetime.now(UTC)))


@worker.register(JOB)
def _run(ctx: worker.JobContext) -> None:
    """Pull the connection once, as the system, and queue the next morning's run."""
    connection_id = int(ctx.payload["connection_id"])
    with Session(routing.engine_for(ctx.tenant)) as db:
        kind = db.execute(text("select kind from erp_connection where id = :i"), {"i": connection_id}).scalar()
        if kind not in KINDS:  # the connection was deleted, or turned back to the simulated ERP
            return
        try:
            syncing.sync(db, audit.SYSTEM, connection_id=connection_id, trigger="schedule")
        except syncing.ErpError:
            db.rollback()  # nothing could be read this morning; the log is the sync's to keep, not the job's
    _queue(ctx.tenant, connection_id, next_run(ctx.now), exclude_id=ctx.id)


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
