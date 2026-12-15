"""The job that sources a request as soon as it is approved, the daily strategic review detectors (task 12.5) and the
sourcing notes' rewording (block 6)."""

import logging
from datetime import timedelta

from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST
from p2p.platform import routing, settings, worker
from p2p.sourcing import (  # noqa: F401 - their event routes
    autopilot_buying,
    award_approval,
    cost_recipe_jobs,
    notes,
    price_review,
    reminders,
    service,
)

log = logging.getLogger(__name__)
JOB = "source_request"


@worker.register(JOB)
def _run(ctx: worker.JobContext) -> None:
    with Session(routing.engine_for(ctx.tenant)) as db:
        # the setting is for a company where a buyer chooses when to source; Autopilot, when it is on, does the sourcing
        manual = settings.value(db, "auto_source_requests", "true").lower() == "false"
        if manual and not autopilot_buying.autopilot_sources(db, ctx.now.astimezone(IST).date()):
            return
        try:
            autopilot_buying.advance_buying(
                db, ctx.tenant, str(ctx.payload["request_no"]), now=ctx.now, attempt_key=f"job:{ctx.id}"
            )
            db.commit()  # keep whatever buying left open; a failure above leaves the Session to roll back
        except service.SourcingError as exc:
            # not approved (any more) or gone: nothing to do, and trying again later would not change that
            db.rollback()
            log.info("sourcing skipped for %s: %s", ctx.payload.get("request_no"), exc)
    start_daily_jobs(ctx.tenant)


def start_daily_jobs(tenant: str) -> None:
    """Sourcing has started: the daily jobs begin, and each keeps itself going. Also called when a buyer sources an
    approved request by hand, which is how a company that does not source by itself starts them."""
    reminders.schedule(tenant)  # the daily reminder job
    schedule_reviews(tenant)  # the strategic review detectors and the lapse of conditional awards
    schedule_expiry(tenant)  # the daily lapse of consolidation proposals
    cost_recipe_jobs.schedule(tenant)  # the daily look at the cost drivers of open RFQs


@worker.register("award_note")
def _award_note(ctx: worker.JobContext) -> None:
    """The AI step rewords a new award's note for its approver; the template stays on any failure (block 5)."""
    from p2p.ai_steps import award_note  # noqa: PLC0415
    from p2p.ai_steps.gateway import Gateway  # noqa: PLC0415 - only the worker needs a gateway of its own

    with Session(routing.engine_for(ctx.tenant)) as db:
        award_note.explain(db, int(ctx.payload["decision_id"]), Gateway())


@worker.register(notes.JOB)
def _sourcing_note(ctx: worker.JobContext) -> None:
    """The AI step rewords a sourcing record's fixed words; the template stays on any failure (block 6). A job of a
    switched-off capability is dropped with no task: the record keeps its template."""
    from p2p.agents import capabilities  # noqa: PLC0415 - the switch imports the agents
    from p2p.ai_steps import sourcing_note  # noqa: PLC0415
    from p2p.ai_steps.gateway import Gateway  # noqa: PLC0415

    with Session(routing.engine_for(ctx.tenant)) as db:
        if capabilities.job_allowed(db, ctx.tenant, notes.JOB, ctx.payload):
            sourcing_note.explain(db, int(ctx.payload["recommendation_id"]), Gateway())


@worker.register("read_counter_offer_reply")
def _read_counter_reply(ctx: worker.JobContext) -> None:
    from p2p.sourcing import replies

    with Session(routing.engine_for(ctx.tenant)) as db:
        replies.read_reply(db, ctx.tenant, int(ctx.payload["email_id"]), None, as_of=ctx.now.astimezone(IST).date())


@worker.register("read_supplier_reply")
def _read_reply(ctx: worker.JobContext) -> None:
    from p2p.agents import capabilities  # noqa: PLC0415 - the switch imports the agents
    from p2p.ai_steps.gateway import Gateway
    from p2p.sourcing import replies

    with Session(routing.engine_for(ctx.tenant)) as db:
        if capabilities.job_allowed(db, ctx.tenant, "read_supplier_reply", ctx.payload):  # else handed to a person
            replies.read_reply(
                db, ctx.tenant, int(ctx.payload["email_id"]), Gateway(), as_of=ctx.now.astimezone(IST).date()
            )


REVIEW_JOB = "price_review_daily"
REVIEW_ITEM_JOB = "price_review_item"


@worker.register(REVIEW_JOB)
def _reviews(ctx: worker.JobContext) -> None:
    """Every contract price in force against the counting benchmarks, and contracts near their end, once a day."""
    with Session(routing.engine_for(ctx.tenant)) as db:
        price_review.run(db, ctx.tenant, ctx.now.astimezone(IST).date())
    worker.enqueue_unique(ctx.tenant, REVIEW_JOB, {}, reminders.next_run(ctx.now), exclude_id=ctx.id)


LAPSE_JOB = "prospect_lapse_daily"


@worker.register(LAPSE_JOB)
def _lapse(ctx: worker.JobContext) -> None:
    """Conditional awards whose prospect was not activated in time lapse; the buyer decides again (D-03 R10)."""
    from p2p.sourcing import prospects  # noqa: PLC0415 - prospects builds on the sourcing service

    with Session(routing.engine_for(ctx.tenant)) as db:
        prospects.lapse_due(db, ctx.tenant, ctx.now.astimezone(IST).date())
    worker.enqueue_unique(ctx.tenant, LAPSE_JOB, {}, reminders.next_run(ctx.now), exclude_id=ctx.id)


EXPIRY_JOB = "consolidation_expire_daily"


@worker.register(EXPIRY_JOB)
def _expire_consolidations(ctx: worker.JobContext) -> None:
    """A consolidation proposal not confirmed within its rule's working days lapses and its lines are released."""
    from p2p.sourcing import consolidation  # noqa: PLC0415 - the hold's module reads the sourcing world

    with Session(routing.engine_for(ctx.tenant)) as db:
        consolidation.lapse_expired(db, ctx.now.astimezone(IST).date())
    worker.enqueue_unique(ctx.tenant, EXPIRY_JOB, {}, reminders.next_run(ctx.now), exclude_id=ctx.id)


def schedule_expiry(tenant: str) -> int | None:
    from datetime import UTC, datetime

    return worker.enqueue_unique(tenant, EXPIRY_JOB, {}, datetime.now(UTC))


@worker.register(REVIEW_ITEM_JOB)
def _review_item(ctx: worker.JobContext) -> None:
    """A benchmark was just verified: test that item's contract prices now."""
    with Session(routing.engine_for(ctx.tenant)) as db:
        price_review.run(db, ctx.tenant, ctx.now.astimezone(IST).date(), item=str(ctx.payload["item"]))
        notes.rerun_for_item(db, str(ctx.payload["item"]))  # the negotiation briefs of its open RFQs


def schedule_reviews(tenant: str) -> int | None:
    from datetime import UTC, datetime

    worker.enqueue_unique(tenant, LAPSE_JOB, {}, datetime.now(UTC))
    return worker.enqueue_unique(tenant, REVIEW_JOB, {}, datetime.now(UTC))


def queue(tenant: str, request_no: str, *, delay: timedelta | None = None) -> int:
    """Ask the worker to source a request that has just been approved."""
    from datetime import UTC, datetime

    return worker.enqueue(tenant, JOB, {"request_no": request_no}, run_at=datetime.now(UTC) + (delay or timedelta(0)))
