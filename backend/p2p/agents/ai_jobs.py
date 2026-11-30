"""Schedule Step 10 jobs on the company calendar."""

from datetime import date, datetime, time, timedelta

from sqlalchemy.orm import Session

from p2p.agents import capabilities
from p2p.formulas.calendar import IST, business_now
from p2p.platform import reference, tenants, worker

FEED = "ai_feed_project"
DIGEST = "ai_daily_digest"
MONITOR = "ai_monitor_stuck"


def schedule_initial(db: Session, tenant: str, now: datetime) -> None:
    from p2p.agents.ai_digest import _send_at

    day = now.astimezone(IST).date()
    policy = capabilities.policy_at(db, "digest.daily", day)
    schedule_digest(tenant, day, _send_at(policy["parameters"]), recurring=True)
    queue_monitor(tenant, now, recurring=True)
    worker.enqueue(tenant, FEED, {"daily": day}, now, key=f"daily:{day}")


def schedule_digest(tenant: str, day: date, at: time, *, recurring: bool = False) -> None:
    payload = {"capability": "digest.daily", "business_date": day, "recurring": recurring}
    key = f"{'daily' if recurring else 'event'}:{day}:{at}"
    worker.enqueue(tenant, DIGEST, payload, datetime.combine(day, at, tzinfo=IST), key=key)


def schedule_next(db: Session, ctx: worker.JobContext) -> None:
    """Each daily chain advances its own job, including after worker downtime."""
    from p2p.agents.ai_digest import _send_at

    day = ctx.now.astimezone(IST).date() + timedelta(days=1)
    capability = ctx.payload["capability"]
    if capability == "digest.daily":
        policy = capabilities.policy_at(db, capability, day)
        schedule_digest(ctx.tenant, day, _send_at(policy["parameters"]), recurring=True)
    else:
        queue_monitor(ctx.tenant, datetime.combine(day, time.min, tzinfo=IST), recurring=True)


def queue_monitor(tenant: str, at: datetime, *, recurring: bool = False) -> None:
    day = at.astimezone(IST).date()
    payload = {"capability": "monitor.stuck", "business_date": day, "recurring": recurring}
    worker.enqueue(tenant, MONITOR, payload, at, key=f"{'daily' if recurring else 'event'}:{day}")


def monitor_after(db: Session, since: date, *, discrepancy: bool = False) -> None:
    now = business_now()
    try:
        policy = capabilities.require_policy(db, "monitor.stuck", now.date())
    except capabilities.AIError as exc:
        if exc.code != "disabled":
            raise
        return
    tenant = tenants.slug_of(str(db.get_bind().engine.url.database or ""))
    if tenant is None:
        return
    wait = 0 if discrepancy else capabilities.int_param(policy["parameters"], "wait_days", minimum=0)
    due = reference.calendar_for(db).add_working_days(since, wait)
    queue_monitor(tenant, max(now + timedelta(seconds=5), datetime.combine(due, time.min, tzinfo=IST)))


def project_after(db: Session, tenant: str, source: str, ref: int, now: datetime) -> None:
    if not capabilities.policy_at(db, "feed.read", now.astimezone(IST).date())["enabled"]:
        return
    # An Autopilot log can be written inside a larger tenant transaction. A daily sweep
    # also picks up records which were still uncommitted when the wake-up ran.
    worker.enqueue(tenant, FEED, {}, now + timedelta(seconds=5), key=f"{source}:{ref}")
