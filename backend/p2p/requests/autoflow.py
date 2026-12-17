"""The demand chain run by itself under Autopilot: whichever input arrives, the next step follows with no click.

The one switch is the company's Autopilot policy (`autopilot_policy_version`): enabled, not in trial, and the kill switch
off. Off, every input stays as it was (the store check is a proposal a person confirms, MRP is run by the planner).

What runs, after the input's own commit:

- demand that needs planning here (a production order with no component lines from the ERP, one a sales order made, a
  changed one): MRP for its place, released through the release guard (`mrp/service.run(release_by_autopilot=True)`).
  The release makes the material requests and the store check, which Autopilot confirms
  (`stock_check.confirm_by_autopilot`); what is short becomes purchase requests that go into approval. A company whose
  ERP plans material (operating profile, `mrp_mode` erp) never runs MRP here: its MRP results are the demand.
- stock that fell at a place (an issue): the reorder-point run for that place, its requests submitted into approval.

Each step is an event recorded once by its key (`platform/events.py`), routed by the job `event_route`: the same import or
the same issue delivered twice plans and buys once. Every step keeps the existing caps: the Autopilot gate on `mrp.run`
(and the company's `person_actions`), the release guard, the stock check's own Autopilot checks, the approval rules, the
buying route and the PO limits. A step a cap refuses stops with an `autopilot_stop` task that says why.
"""

import logging
from datetime import date, datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autonomy, autopilot, autopilot_policy
from p2p.formulas.calendar import IST, business_now
from p2p.platform import audit, events, routing

log = logging.getLogger(__name__)
PLAN = "autoflow.plan"  # demand arrived that MRP plans here: payload {"places": [...]}
RESTOCK = "autoflow.restock"  # stock fell at a place: payload {"location": ...}
HELD = "mrp_held"  # a stop code: the release guard held the run


def running(db: Session, on: date) -> bool:
    """Autopilot runs the chain: the policy in force is enabled and live (not a trial), and the kill switch is off."""
    policy = autopilot_policy.policy_in_force(db, on)
    return policy.enabled and not policy.trial_mode and not autonomy.switch_is_on(db)


def plans_here(db: Session, on: date) -> bool:
    """MRP runs on this platform (the operating profile's `mrp_mode`): not when the ERP sends its own MRP results."""
    return autopilot_policy.stage_mode(db, "mrp", on) == "local"


def _emit(db: Session, kind: str, key: str, payload: dict[str, object]) -> bool:
    got = events.emit(db, kind, key, source="autoflow", payload=payload)
    db.commit()
    return got.new


# ---- what an input hands on ------------------------------------------------------------------------------------------


def import_places(db: Session, import_id: int, changed_docs: list[str]) -> list[str]:
    """The places with an open production order this import made or changed that MRP must plan here: its components did
    not come from the ERP (no component line loaded for it)."""
    rows = db.execute(
        text("""
        select distinct p.location_code from production_order p
        where p.status = 'open' and p.location_code is not null
          and (p.import_id = :i or p.order_no = any(:docs) or p.sales_order_no = any(:docs))
          and not exists (select 1 from material_requirement r where r.production_order_id = p.id
                          and r.status in ('open', 'raised', 'fulfilled'))
        order by 1
        """),
        {"i": import_id, "docs": changed_docs},
    ).scalars()
    return [str(r) for r in rows]


def after_import(db: Session, tenant: str | None, import_id: int | None, changed_docs: list[str]) -> bool:
    """A demand import committed: with Autopilot running and MRP planned here, plan its places. Returns whether a plan
    step was queued (an import seen before queues nothing)."""
    if not tenant or import_id is None:
        return False
    today = business_now().astimezone(IST).date()
    if not running(db, today) or not plans_here(db, today):
        return False
    places = import_places(db, import_id, changed_docs)
    if not places:
        return False
    return _emit(db, PLAN, f"import:{import_id}", {"places": places, "import_id": import_id})


def after_stock_fell(db: Session, tenant: str | None, item: str, location: str, movement: int | str) -> bool:
    """Stock of an item fell at a place (an issue): with Autopilot running, the reorder-point run for that place, once
    per movement."""
    from p2p.receiving.stock import stock_levels  # noqa: PLC0415 - the stock services call this module
    from p2p.requests import replenishment  # noqa: PLC0415

    if not tenant or not running(db, business_now().astimezone(IST).date()):
        return False
    if not any(line.status in replenishment.NEEDS_ORDER for line in stock_levels(db, location=location, item=item)):
        return False
    return _emit(db, RESTOCK, f"{location}:{movement}", {"location": location, "item": item})


# ---- the steps -------------------------------------------------------------------------------------------------------


def _held(db: Session, tenant: str, run: dict[str, object], now: datetime) -> None:
    """The release guard held an Autopilot run: Operations gets a stop with the guard's reason."""
    guard = run.get("release_guard")
    if not isinstance(guard, dict) or guard.get("status") != "held":
        return
    no, place = str(run["no"]), str(run["location"])
    reason = str(guard["reason"])
    autopilot._stop_task(  # noqa: SLF001 - the one way an Autopilot stop becomes a task
        db, tenant, "mrp.run", f"run:{no}", {"type": "mrp_run", "ref": no, "version": 1, "location": place},
        {"location": place}, HELD, reason, now,
    )  # fmt: skip
    audit.record(db, autopilot.ACTOR, "autoflow.stop", "mrp_run", no, reason=reason, after={"location": place})
    db.commit()


def plan(db: Session, tenant: str, places: list[str], *, now: datetime | None = None) -> list[dict[str, object]]:
    """MRP for each place as Autopilot (gate `mrp.run`), released by the guard, then the store check and its Autopilot
    confirmation (inside the release). A place the gate stops keeps the gate's task; one that cannot be planned is
    recorded with the reason."""
    from p2p.mrp import service  # noqa: PLC0415 - MRP reaches back into the request services

    now = now or business_now()
    day = now.astimezone(IST).date()
    done: list[dict[str, object]] = []
    for place in places:
        if not running(db, day) or not plans_here(db, day):
            break
        try:
            run = service.run(db, audit.SYSTEM, location=place, today=day, automatic=True, release_by_autopilot=True)
        except service.MrpError as exc:
            db.rollback()
            audit.record(
                db, autopilot.ACTOR, "autoflow.skipped", "location", place, reason=str(exc),
                after={"step": "mrp.run", "code": getattr(exc, "code", None)},
            )  # fmt: skip
            db.commit()
            done.append({"location": place, "skipped": str(exc)})
            continue
        _held(db, tenant, run, now)
        done.append({"location": place, "no": run["no"], "status": run["status"]})
    return done


def restock(db: Session, tenant: str, location: str, *, now: datetime | None = None) -> list[str]:
    """The reorder-point run for one place as the system, its requests submitted into approval (Autopilot's checks and
    the approval rules decide what goes on by itself)."""
    from p2p.requests import replenishment  # noqa: PLC0415 - replenishment reads the stock services

    now = now or business_now()
    day = now.astimezone(IST).date()
    if not running(db, day):
        return []
    result = replenishment.run(db, as_of=day, tenant=tenant, location=location, submit=True, now=now)
    return [str(r.no) for r in result.requests if r.no]


@events.route(PLAN)
def _route_plan(db: Session, tenant: str, ev: events.EventRow) -> None:
    # the plan commits its own work in its own session; this one only marks the event routed
    with Session(routing.engine_for(tenant)) as work:
        plan(work, tenant, [str(p) for p in ev.payload.get("places", [])])


@events.route(RESTOCK)
def _route_restock(db: Session, tenant: str, ev: events.EventRow) -> None:
    with Session(routing.engine_for(tenant)) as work:
        restock(work, tenant, str(ev.payload["location"]))
