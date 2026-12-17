"""The tenant business-day ledger for reserved and externally released automatic POs."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, DecimalException
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autonomy, autopilot
from p2p.agents.autopilot_policy import Policy, business_date, lock_switch, money, policy_in_force, require_tenant
from p2p.formulas import words
from p2p.formulas.money import format_inr
from p2p.platform import audit
from p2p.platform.rows import rows

CapacityState = Literal["reserved", "committed", "released"]


@dataclass(frozen=True)
class Capacity:
    po_no: str
    version: int
    business_date: date
    taxable: Decimal
    state: CapacityState


def _lock(db: Session, key: str) -> None:
    db.execute(text("select pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key})


def _capacity(db: Session, po_no: str, version: int) -> Capacity | None:
    _lock(db, f"autopilot-capacity:{po_no}:{version}")
    found = rows(db, "select * from autopilot_po_capacity where po_no = :po and version = :v", po=po_no, v=version)
    return Capacity(**found[0]) if found else None


def _lock_days(db: Session, day: date, capacity: Capacity | None) -> None:
    days = {day}
    if capacity and capacity.state == "reserved":
        days.add(capacity.business_date)
    for on in sorted(days):
        _lock(db, f"autopilot-day:{on.isoformat()}")


def _usage(db: Session, day: date) -> tuple[int, Decimal]:
    row = db.execute(
        text("select count, taxable from autopilot_day_usage where business_date = :day"),
        {"day": day},
    ).first()
    return (int(row[0]), Decimal(row[1])) if row else (0, Decimal("0.00"))


def check(
    db: Session,
    policy: Policy,
    day: date,
    value: Any,
    *,
    subject: autopilot.Facts | None = None,
) -> autopilot.Check:
    try:
        taxable = money(value)
    except (ValueError, TypeError, DecimalException):
        return autopilot.Check("daily_cap", "fail", "The full taxable PO value is required", {})
    # A human approval is required above the company limit. This order will consume no automatic capacity.
    if taxable > policy.autopilot_limit and subject is not None:
        return autopilot.Check(
            "daily_cap",
            "skip",
            "This PO is above the automatic limit",
            {"taxable": taxable, "limit": policy.autopilot_limit},
        )
    capacity = None
    if subject and subject.get("version") is not None:
        try:
            version = int(subject["version"])
        except (ValueError, TypeError):
            return autopilot.Check("daily_cap", "fail", "A valid PO version is required", {})
        capacity = _capacity(db, str(subject["ref"]), version)
    _lock_days(db, day, capacity)
    return _verdict(policy, day, taxable, _usage(db, day), capacity)


def _full_words(policy: Policy, next_count: int) -> str:
    """Which of the two daily limits stops the order: the number of orders or their value."""
    if not policy.daily_cap_count or next_count > policy.daily_cap_count:
        return f"Today's limit of {words.count(policy.daily_cap_count, 'automatic order')} is reached"
    return f"This order would take today's automatic orders above {format_inr(policy.daily_cap_value)}"


def _verdict(
    policy: Policy,
    day: date,
    taxable: Decimal,
    usage: tuple[int, Decimal],
    capacity: Capacity | None,
) -> autopilot.Check:
    count, value = usage
    held_today = capacity is not None and capacity.state == "reserved" and capacity.business_date == day
    next_count, next_value = (count, value) if held_today else (count + 1, value + taxable)
    fits = bool(
        policy.daily_cap_count
        and policy.daily_cap_value
        and next_count <= policy.daily_cap_count
        and next_value <= policy.daily_cap_value
    )
    return autopilot.Check(
        "daily_cap",
        "pass" if fits else "fail",
        "The PO fits the daily automatic capacity" if fits else _full_words(policy, next_count),
        {
            "business_date": day,
            "count": count,
            "taxable": value,
            "po_taxable": taxable,
            "daily_cap_count": policy.daily_cap_count,
            "daily_cap_value": policy.daily_cap_value,
            "next_count": next_count,
            "next_taxable": next_value,
        },
    )


def _adjust(db: Session, day: date, count: int, value: Decimal) -> None:
    # Initialise separately so a negative adjustment never reaches an INSERT constraint.
    db.execute(
        text("insert into autopilot_day_usage (business_date) values (:day) on conflict do nothing"), {"day": day}
    )
    db.execute(
        text(
            "update autopilot_day_usage set count = count + :count, taxable = taxable + :value where business_date = :day"
        ),
        {"count": count, "value": value, "day": day},
    )


def reserve_po_capacity(
    db: Session,
    tenant: str,
    po_no: str,
    version: int,
    taxable: Decimal,
    *,
    now: datetime,
) -> autopilot.Decision:
    """Claim one slot on the actual release day, in the caller's release transaction."""
    require_tenant(db, tenant)
    taxable = money(taxable)
    today = business_date(now)
    lock_switch(db)
    policy = policy_in_force(db, today)
    subject = {"type": "po", "ref": po_no, "version": version}
    action = "po.issue"
    autopilot._lock_subject(db, action, subject)
    capacity = _capacity(db, po_no, version)
    _lock_days(db, today, capacity)
    usage = _usage(db, today)
    cap = _verdict(policy, today, taxable, usage, capacity)
    limit = autopilot._limit(policy.autopilot_limit, taxable, "over_limit_po")
    outcome: autopilot.Outcome = "allow"
    code, reason = "capacity_reserved", "Automatic PO capacity is reserved"
    live = autopilot._prerequisite(action, policy, autonomy.switch_is_on(db), {})
    if live:
        outcome, code, reason = live
    elif policy.trial_mode:
        outcome, code, reason = "trial", "trial_mode", "Trial uses no automatic PO capacity"
    elif capacity and (capacity.state != "reserved" or capacity.taxable != taxable):
        outcome, code, reason = (
            "stop",
            "capacity_unavailable",
            "This PO version already has a different capacity disposition",
        )
    elif limit.status == "fail":
        outcome, code, reason = "stop", limit.code, limit.detail
    elif cap.status == "fail":
        outcome, code, reason = "stop", cap.code, cap.detail

    case = f"po:{po_no}:{version}"
    if outcome == "allow":
        key = f"capacity:reserve:{today.isoformat()}"
        if found := autopilot._prior(db, action, case, key):
            return autopilot._decision(found)
        if capacity and capacity.business_date != today:
            _adjust(db, capacity.business_date, -1, -capacity.taxable)
        _adjust(db, today, 1, taxable)
        db.execute(
            text("""
                insert into autopilot_po_capacity (po_no, version, business_date, taxable, state)
                values (:po, :v, :day, :value, 'reserved')
                on conflict (po_no, version) do update set business_date = excluded.business_date
            """),
            {"po": po_no, "v": version, "day": today, "value": taxable},
        )
    else:
        key = f"capacity:refused:{today.isoformat()}:{policy.revision}:{code}:{usage[0]}:{usage[1]}:{taxable}"
        if found := autopilot._prior(db, action, case, key):
            return autopilot._decision(found)
    return autopilot._write(
        db,
        action,
        case,
        key,
        subject,
        now,
        policy,
        outcome,
        code,
        reason,
        [cap, limit],
        phase="capacity_reserved" if outcome == "allow" else "capacity_refused",
    )


def finish_po_capacity(
    db: Session,
    po_no: str,
    version: int,
    *,
    disposition: Literal["commit", "release"],
    now: datetime,
) -> Capacity:
    """Commit externally released usage or free unsent capacity. A settled version is immutable."""
    if disposition not in ("commit", "release"):
        raise ValueError("Use commit or release for the capacity disposition")
    today = business_date(now)
    lock_switch(db)
    subject = {"type": "po", "ref": po_no, "version": version}
    action = "po.issue"
    autopilot._lock_subject(db, action, subject)
    capacity = _capacity(db, po_no, version)
    if capacity is None:
        raise ValueError("This PO version has no automatic capacity reservation")
    if capacity.state != "reserved":
        return capacity
    policy = policy_in_force(db, today)
    _lock_days(db, today, capacity)
    if disposition == "commit":
        if (
            capacity.business_date != today
            or autopilot._prerequisite(action, policy, autonomy.switch_is_on(db), {})
            or policy.trial_mode
            or capacity.taxable > policy.autopilot_limit
            or _verdict(policy, today, capacity.taxable, _usage(db, today), capacity).status == "fail"
        ):
            raise ValueError("Automatic PO release requires live capacity for this business day")
        state: CapacityState = "committed"
    else:
        state = "released"
        _adjust(db, capacity.business_date, -1, -capacity.taxable)
    db.execute(
        text("update autopilot_po_capacity set state = :state where po_no = :po and version = :version"),
        {"state": state, "po": po_no, "version": version},
    )
    audit.record(
        db,
        autopilot.ACTOR,
        f"autopilot.capacity_{state}",
        "autopilot_po_capacity",
        f"{po_no}:{version}",
        after={"business_date": capacity.business_date, "taxable": capacity.taxable},
    )
    autopilot._write(
        db,
        action,
        f"po:{po_no}:{version}",
        f"capacity:{state}",
        subject,
        now,
        policy,
        "allow",
        f"capacity_{state}",
        f"Automatic capacity is {state}",
        [],
        phase=f"capacity_{state}",
    )
    return Capacity(po_no, version, capacity.business_date, capacity.taxable, state)
