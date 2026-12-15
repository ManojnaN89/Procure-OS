"""FR37: the autonomy gate. May an action happen without a person?

Yes only if all hold: the decision type is set to 'auto', the value is within its cap, the model's confidence is high
enough, the 30-day rate of wrong automatic decisions is within its limit, and the kill switch is off. Anything else
becomes a proposal for a person. The settings are data, changed by an administrator, and the check reads them every
time, so flipping the kill switch stops automatic action on the next decision.
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_now, business_today
from p2p.formulas.money import format_inr
from p2p.platform import audit, routing, setting_changes, tenants, worker
from p2p.platform.sod import Actor

WINDOW = timedelta(days=30)
PENDING_STOP = "autonomy_pending_stop"
STOP_JOB = "autonomy_finish_stop"
STOP_LOCK_TIMEOUT = text("set local lock_timeout = '150ms'")

# These transitions require an audited, subject-specific decision from agents.autopilot.
AUTOPILOT_ONLY = frozenset({"rfq.send", "stock_check.confirm"})

# Decisions that a person always makes (rule 5).
HUMAN_ONLY = frozenset(
    {
        "payment_run.approve",
        "payment_run.cancel_file",
        "payment.approve",
        "payment.record",
        "payment.fail",
        "advance.approve",
        "tds.confirm",
        "supplier.set_status",
        "supplier.activate",
        "supplier.verify_bank",
        "invoice.release_block",
        "invoice.read",
    }
)
LOCKED = HUMAN_ONLY | AUTOPILOT_ONLY

# What each decision is called on the Automation screen, so a reason names it the way a person sees it.
LABELS = {
    "rfq.send": "Send a request for quotation",
    "rfq.award": "Award to the recommended supplier",
    "quote.read": "Accept a quote read from an email",
    "po.send": "Send an approved purchase order",
    "po.issue": "Issue a touchless purchase order",
    "invoice.read": "Enter an invoice read from a document",
    "supplier.change": "Apply a delivery date or quantity change a supplier asks for (every price change waits for the buyer)",
    "supplier.remind": "Chase a supplier by email",
    "planning.explain": "Explain a material request's shortages",
    "stock_check.confirm": "Confirm a stock check without a person",
    "planning.trigger": "Raise a planning signal (a late order, a plan change, an item below its level, a date at risk)",
    "payment_run.approve": "Approve a payment run",
    "payment_run.cancel_file": "Take back a payment run's bank file",
    "supplier.set_status": "Activate or block a supplier",
    "invoice.release_block": "Release a payment block on an invoice",
    # the other permissions a proposal can wait for, named for the admin's home page
    "payment.approve": "Approve a payment run",
    "invoice.approve": "Release a payment block on an invoice",
    "po.approve": "Approve a purchase order or its price",
    "supplier.activate": "Activate or block a supplier",
}
LEVEL_WORDS = {"propose": "a person confirms it first", "off": "it is done by hand"}


def label(decision_type: str) -> str:
    return LABELS.get(decision_type, decision_type.replace(".", " ").replace("_", " "))


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    reason: str


def _requires_autopilot(db: Session, decision_type: str, now: datetime | None = None) -> bool:
    if decision_type in AUTOPILOT_ONLY:
        return True
    if decision_type != "rfq.award":
        return False

    from p2p.agents import autopilot_policy

    on = autopilot_policy.business_date(now) if now is not None else business_today()
    policy = autopilot_policy.policy_in_force(db, on)
    # Keep the legacy award controls until the company publishes its own policy. A later stop must still hold awards.
    return policy.enabled or policy.created_by != "service:migration"


def switch_is_on(db: Session) -> bool:
    active = db.execute(
        text(
            "select kill_switch or exists (select 1 from app_setting where key = :key) "
            "from autonomy_global where id = 1"
        ),
        {"key": PENDING_STOP},
    ).scalar_one()
    return bool(active)


def gate(
    db: Session,
    decision_type: str,
    *,
    value: Decimal | None,
    confidence: float | None,
    now: datetime | None = None,
) -> GateDecision:
    name = label(decision_type)
    if decision_type in HUMAN_ONLY:
        return GateDecision(False, f"“{name}” is always decided by a person")
    if switch_is_on(db):
        return GateDecision(False, "the kill switch is on")
    from p2p.agents import capabilities  # noqa: PLC0415 - the switch's module reads the automation settings

    cap = capabilities.of_decision(decision_type)
    if cap is not None and not capabilities.is_on(db, cap.code):
        return GateDecision(False, f"the {cap.label} capability is switched off")
    if _requires_autopilot(db, decision_type, now):
        if decision_type == "rfq.send":
            return GateDecision(False, f"“{name}” is always decided by a person")
        return GateDecision(False, f"{name} requires a live Autopilot decision")
    row = db.execute(
        text("select level, value_cap, min_confidence, max_wrong_rate from autonomy_setting where decision_type = :d"),
        {"d": decision_type},
    ).first()
    if row is None or row[0] != "auto":
        level = row[0] if row else "propose"
        return GateDecision(
            False, f"{LEVEL_WORDS.get(level, 'a person decides')} (automation setting “{name}”: {level})"
        )
    level, cap, min_conf, max_wrong = row
    if cap is not None and (value is None or value > cap):
        shown = format_inr(value) if value is not None else "an unknown value"
        return GateDecision(False, f"{shown} is above the automatic limit of {format_inr(cap)} for “{name}”")
    if confidence is None or Decimal(str(confidence)) < min_conf:
        return GateDecision(False, f"the reading's confidence {confidence} is below the {min_conf} needed")
    n, wrong = db.execute(
        text(
            "select count(*), count(*) filter (where wrong) from autonomy_outcome "
            "where decision_type = :d and auto and at >= :since"
        ),
        {"d": decision_type, "since": (now or datetime.now(UTC)) - WINDOW},
    ).one()
    if n and Decimal(wrong) / Decimal(n) > max_wrong:
        allowed = f"{(Decimal(max_wrong) * 100).normalize():f}%"
        return GateDecision(
            False, f"{wrong} of {n} automatic decisions in 30 days were wrong, more than the {allowed} allowed"
        )
    if switch_is_on(db):
        return GateDecision(False, "the kill switch is on")
    return GateDecision(True, "allowed by the automation settings")


def record_outcome(
    db: Session,
    decision_type: str,
    *,
    auto: bool,
    ref: str | None = None,
    now: datetime | None = None,
    recommendation_id: int | None = None,
) -> int:
    row = db.execute(
        text(
            "insert into autonomy_outcome (decision_type, auto, ref, at, recommendation_id) "
            "values (:d, :a, :r, :n, :rec) returning id"
        ),
        {"d": decision_type, "a": auto, "r": ref, "n": now or datetime.now(UTC), "rec": recommendation_id},
    ).scalar_one()
    db.commit()
    return int(row)


def mark_wrong(db: Session, outcome_id: int, actor: Actor, reason: str) -> None:
    """A person says an automatic decision was wrong. It counts against the track record."""
    db.execute(text("update autonomy_outcome set wrong = true where id = :i"), {"i": outcome_id})
    audit.record(db, actor, "autonomy.marked_wrong", "autonomy_outcome", outcome_id, reason=reason)
    db.commit()


def configure(
    db: Session,
    actor: Actor,
    decision_type: str,
    *,
    level: str,
    value_cap: Decimal | None = None,
    min_confidence: Decimal = Decimal("0.9"),
    max_wrong_rate: Decimal = Decimal("0.02"),
) -> None:
    if level == "auto" and _requires_autopilot(db, decision_type):
        if decision_type in AUTOPILOT_ONLY:
            raise ValueError(f"Without a live Autopilot decision, '{decision_type}' is always decided by a person")
        raise ValueError(f"'{decision_type}' requires a live Autopilot decision")
    if decision_type in LOCKED and level != "propose":
        raise ValueError(f"'{decision_type}' is always decided by a person and cannot be set to '{level}'")
    db.execute(
        text(
            "insert into autonomy_setting (decision_type, level, value_cap, min_confidence, max_wrong_rate) "
            "values (:d, :l, :c, :m, :w) on conflict (decision_type) do update set level = :l, value_cap = :c, "
            "min_confidence = :m, max_wrong_rate = :w, updated_at = now()"
        ),
        {"d": decision_type, "l": level, "c": value_cap, "m": min_confidence, "w": max_wrong_rate},
    )
    audit.record(
        db,
        actor,
        "autonomy.configure",
        "autonomy_setting",
        decision_type,
        after={
            "level": level,
            "value_cap": value_cap,
            "min_confidence": min_confidence,
            "max_wrong_rate": max_wrong_rate,
        },
    )
    db.commit()


def _audit_switch(db: Session, tenant: str, actor: Actor, on: bool, reason: str, *, before: bool, setup: bool) -> None:
    audit.record(db, actor, "autonomy.kill_switch", "autonomy_global", 1, after={"on": on}, reason=reason)
    if setup:
        setting_changes.record_applied(
            db, actor, tenant=tenant, area="automation", key="kill_switch", old={"on": before}, new={"on": on},
            reason=reason,
        )  # fmt: skip


def _finish_stop(db: Session, tenant: str) -> bool:
    from p2p.agents import autopilot

    db.execute(text("select id from autonomy_global where id = 1 for update"))
    pending = db.execute(
        text("select value from app_setting where key = :key"), {"key": PENDING_STOP}
    ).scalar_one_or_none()
    if pending is None:
        return False
    stop = json.loads(pending)
    db.execute(text("update autonomy_global set kill_switch = true where id = 1"))
    via = audit.VIA.set(stop["via"])
    try:
        autopilot.handover(db, tenant, reason=stop["reason"], now=business_now())
        _audit_switch(
            db, tenant, Actor(stop["actor_kind"], stop["actor_id"]), True, stop["reason"],
            before=stop["before"], setup=stop["setup"],
        )  # fmt: skip
    finally:
        audit.VIA.reset(via)
    return True


def _clear_pending_stop(db: Session) -> None:
    db.execute(text("delete from app_setting where key = :key"), {"key": PENDING_STOP})


@worker.register(STOP_JOB)
def _finish_stop_job(ctx: worker.JobContext) -> None:
    with Session(routing.engine_for(ctx.tenant)) as db, db.begin():
        db.execute(STOP_LOCK_TIMEOUT)
        if _finish_stop(db, ctx.tenant):
            _clear_pending_stop(db)


def set_kill_switch(db: Session, actor: Actor, on: bool, reason: str, *, setup: bool = False) -> None:
    tenant = tenants.slug_of(str(db.get_bind().engine.url.database or ""))
    if tenant is None:
        raise ValueError("The kill switch requires a company session")
    before = switch_is_on(db)
    if on:
        # Commit the stop and its audit details before touching any row held by live automation.
        # Gates treat this pending stop as on until handover and the audit log commit together.
        pending = {
            "actor_kind": actor.kind,
            "actor_id": actor.id,
            "reason": reason,
            "before": before,
            "setup": setup,
            "via": audit.VIA.get(),
        }
        db.execute(STOP_LOCK_TIMEOUT)
        db.execute(
            text("insert into app_setting (key, value) values (:key, :value) on conflict (key) do nothing"),
            {"key": PENDING_STOP, "value": json.dumps(pending)},
        )
        db.commit()
        try:
            db.execute(STOP_LOCK_TIMEOUT)
            if _finish_stop(db, tenant):
                _clear_pending_stop(db)
            db.commit()
        except OperationalError as exc:
            db.rollback()
            if getattr(exc.orig, "sqlstate", None) not in {"55P03", "40P01"}:
                raise
            worker.enqueue(tenant, STOP_JOB, {}, run_at=business_now())
        return

    db.execute(STOP_LOCK_TIMEOUT)
    finished_stop = _finish_stop(db, tenant)
    db.execute(text("update autonomy_global set kill_switch = false where id = 1"))
    _audit_switch(db, tenant, actor, False, reason, before=before, setup=setup)
    if finished_stop:
        _clear_pending_stop(db)
    db.commit()
