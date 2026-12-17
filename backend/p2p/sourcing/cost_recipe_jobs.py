"""The daily look at open RFQs: for an item whose last price paid is old, find its cost drivers' market moves so the
buyer finds the suggestion ready (owner, 14 Dec). Needs the sourcing capability; a model that cannot be reached leaves
the driver with no data and the next day tries again."""

import logging
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST
from p2p.platform import routing, worker
from p2p.sourcing import cost_suggestion, reminders

log = logging.getLogger(__name__)
JOB = "cost_recipe_daily"


def schedule(tenant: str) -> int | None:
    """Queue the daily job for a company unless one is already waiting."""
    return worker.enqueue_unique(tenant, JOB, {}, datetime.now(UTC))


@worker.register(JOB)
def _run(ctx: worker.JobContext) -> None:
    from p2p.ai_steps.gateway import Gateway  # noqa: PLC0415 - only the worker needs a gateway of its own

    with Session(routing.engine_for(ctx.tenant)) as db:
        try:
            looked = cost_suggestion.refresh_open_rfqs(db, Gateway(), ctx.now.astimezone(IST).date())
            log.info("cost recipe: %s items looked at", looked)
        except Exception:  # noqa: BLE001 - tomorrow's run tries again; the day's other jobs go on
            db.rollback()
            log.exception("cost recipe daily job failed")
    worker.enqueue_unique(ctx.tenant, JOB, {}, reminders.next_run(ctx.now), exclude_id=ctx.id)
