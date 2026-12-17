"""Check for automatic payment runs at 06:00 and lapse unfiled runs at 18:30 India time."""

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy.orm import Session

from p2p.agents import autonomy
from p2p.formulas.calendar import IST, business_today
from p2p.formulas.payment import DEFAULT_PAYMENT_RUN_DAY, PAYMENT_RUN_DAYS
from p2p.invoices import runs
from p2p.platform import company_state, reference, routing, settings, worker

JOB = "payment_run_lapse"
AT = time(18, 30)
PROPOSE_JOB = "payment_run_propose"
PROPOSE_AT = time(6)


def next_run(now: datetime, at: time = AT) -> datetime:
    tomorrow: date = now.astimezone(IST).date() + timedelta(days=1)
    return datetime.combine(tomorrow, at, tzinfo=IST).astimezone(UTC)


def schedule(tenant: str, run_at: datetime | None = None) -> int | None:
    """Queue the daily lapse check for a company unless one is already waiting."""
    return worker.enqueue_unique(tenant, JOB, {}, run_at or datetime.now(UTC))


@worker.register(JOB)
def _run(ctx: worker.JobContext) -> None:
    with Session(routing.engine_for(ctx.tenant)) as db:
        runs.lapse(db, business_today())
    worker.enqueue_unique(ctx.tenant, JOB, {}, next_run(ctx.now), exclude_id=ctx.id)


def schedule_proposals(tenant: str, now: datetime | None = None) -> int | None:
    """Start the daily check, including for companies which currently have the switch off."""
    local = (now or datetime.now(UTC)).astimezone(IST)
    morning = datetime.combine(local.date(), PROPOSE_AT, tzinfo=IST)
    first = max(local, morning) if local.time() < AT else next_run(local, PROPOSE_AT)
    return worker.enqueue_unique(tenant, PROPOSE_JOB, {}, first.astimezone(UTC))


def propose_on(db: Session, tenant: str, on: date) -> dict[str, Any] | None:
    """Prepare the automatic run for the business date. A closed bank moves the run to its next working day."""
    if settings.value(db, "auto_payment_run", "false") != "true" or autonomy.switch_is_on(db):
        return None
    day = settings.value(db, "payment_run_day", DEFAULT_PAYMENT_RUN_DAY)
    if PAYMENT_RUN_DAYS[on.weekday()] != day:
        return None
    calendar = reference.company_calendar(db)
    run_date = on if calendar.is_working_day(on) else calendar.next_working_day(on)
    try:
        return runs.propose_run(db, run_date, None, tenant=tenant, automatic_on=on) or None
    except runs.NothingDue:
        db.rollback()
        return None


@worker.register(PROPOSE_JOB)
def _propose(ctx: worker.JobContext) -> None:
    worker.enqueue_unique(ctx.tenant, PROPOSE_JOB, {}, next_run(ctx.now, PROPOSE_AT), exclude_id=ctx.id)
    if company_state.state_of(ctx.tenant) != "live" or ctx.now.astimezone(IST).time() >= AT:
        return
    with Session(routing.engine_for(ctx.tenant)) as db:
        propose_on(db, ctx.tenant, business_today())
