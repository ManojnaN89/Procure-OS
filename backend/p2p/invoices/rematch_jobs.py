"""The nightly check of held invoices at 05:30 India time, before the 06:00 payment run is prepared: every invoice held
for quantity, service or price is matched again, and the ones whose hold no longer applies are cleared (`rematch.sweep`)."""

from datetime import UTC, datetime, time, timedelta

from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST
from p2p.invoices import rematch
from p2p.platform import routing, worker

JOB = "invoice_rematch"
AT = time(5, 30)


def next_run(now: datetime) -> datetime:
    """The next 05:30 India time after `now`."""
    at = datetime.combine(now.astimezone(IST).date(), AT, tzinfo=IST)
    if at <= now:
        at += timedelta(days=1)
    return at.astimezone(UTC)


def schedule(tenant: str, run_at: datetime | None = None) -> int | None:
    """Queue the nightly check for a company unless one is already waiting."""
    now = datetime.now(UTC)
    return worker.enqueue_unique(tenant, JOB, {}, run_at or next_run(now))


@worker.register(JOB)
def _run(ctx: worker.JobContext) -> None:
    worker.enqueue_unique(ctx.tenant, JOB, {}, next_run(ctx.now), exclude_id=ctx.id)  # tomorrow's, whatever happens now
    with Session(routing.engine_for(ctx.tenant)) as db:
        rematch.sweep(db)
