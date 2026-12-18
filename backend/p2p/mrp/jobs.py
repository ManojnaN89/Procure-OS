"""The daily MRP sweep: every place with open production orders planned once a day at `mrp_run_hour` India time, when
the setting `auto_mrp_run` is on (off by default). It is the planner's all-places run done by the system: its release
follows the automatic-release setting and the release guard as any run does. A company whose ERP plans material does not
run MRP here, so the job records the refusal and does nothing. The job queues the next morning's run only while the
setting is on; switching it on (or changing the hour) queues it again."""

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST
from p2p.mrp import service
from p2p.platform import audit, company_state, routing, settings, tenants, worker

JOB = "mrp_sweep"
SETTING = "auto_mrp_run"
HOUR = "mrp_run_hour"
DEFAULT_HOUR = "5"  # 05:00, before the store check at 05:30 takes up what the run released
STATES = ("setup", "live")  # not while a company is being cut over or is suspended

# The settings registry rows (merged into the company policies in setup_api), stored like any app setting.
POLICIES: dict[str, tuple[str, str, str, str, str, int | Decimal | None, int | Decimal | None, tuple[str, ...]]] = {
    SETTING: (
        "app",
        "bool",
        "Daily MRP run",
        "Plan every place with open production orders each morning. The release follows the MRP release settings.",
        "false",
        None,
        None,
        (),
    ),
    HOUR: (
        "app",
        "int",
        "Daily MRP run hour (India time)",
        "The hour the daily MRP run starts, 0 to 23. Keep it before the store check at 05:30.",
        DEFAULT_HOUR,
        0,
        23,
        (),
    ),
}


def is_on(db: Session) -> bool:
    return settings.value(db, SETTING, "false") == "true"


def next_run(db: Session, now: datetime) -> datetime:
    """The next `mrp_run_hour` India time after `now`: today if that hour is still to come, else tomorrow."""
    hour = int(settings.number(db, HOUR, DEFAULT_HOUR))
    local = now.astimezone(IST)
    at = datetime.combine(local.date(), time(min(max(hour, 0), 23)), tzinfo=IST)
    if at <= local:
        at += timedelta(days=1)
    return at.astimezone(UTC)


def schedule(db: Session, tenant: str, now: datetime | None = None) -> int | None:
    """Queue the next daily run when the setting is on, replacing one queued for another time; off, none is queued."""
    _drop_queued(tenant)
    if not is_on(db):
        return None
    return worker.enqueue_unique(tenant, JOB, {}, next_run(db, now or datetime.now(UTC)))


def _drop_queued(tenant: str, keep: int | None = None) -> None:
    with tenants.control_engine().begin() as c:
        c.execute(
            text(
                "update job set status = 'done', finished_at = now(), last_error = 'replaced by the next run' "
                "where tenant_slug = :t and kind = :k and status = 'queued' and id <> coalesce(:i, -1)"
            ),
            {"t": tenant, "k": JOB, "i": keep},
        )


def run_daily(db: Session, tenant: str, *, now: datetime) -> dict[str, Any] | None:
    """The day's sweep as the system, or None when the setting is off. Refused (and recorded) when the ERP plans MRP;
    a day with nothing to plan is recorded as such. Never raises for the data: the next morning still runs."""
    if not is_on(db):
        return None
    day = now.astimezone(IST).date()
    try:
        return service.sweep(db, audit.SYSTEM, today=day)
    except service.MrpError as exc:
        db.rollback()
        code = exc.code if isinstance(exc, service.Conflict) else "nothing_planned"
        audit.record(db, audit.SYSTEM, "mrp.sweep_skipped", "mrp_run", day.isoformat(), after={"code": code},
                     reason=str(exc))  # fmt: skip
        db.commit()
        return {"skipped": code, "detail": str(exc)}


@worker.register(JOB)
def _sweep(ctx: worker.JobContext) -> None:
    with Session(routing.engine_for(ctx.tenant)) as db:
        if company_state.state_of(ctx.tenant) in STATES:
            run_daily(db, ctx.tenant, now=ctx.now)
        on = is_on(db)
        when = next_run(db, ctx.now)
    if on:  # the morning after: one queued for another time is replaced, not kept beside it
        _drop_queued(ctx.tenant, keep=ctx.id)
        worker.enqueue_unique(ctx.tenant, JOB, {}, when, exclude_id=ctx.id)
