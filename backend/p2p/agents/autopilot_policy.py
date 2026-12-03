"""Effective company policy for automatic business transitions."""

from datetime import date, datetime
from decimal import Decimal, DecimalException
from typing import Annotated, Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST
from p2p.formulas.money import round_money, to_decimal
from p2p.platform import setting_changes, tenants
from p2p.platform.sod import Actor

Mode = Literal["erp", "local", "off"]
Stage = Literal["mrp", "request", "po", "receipt", "invoice"]
Nonnegative = Annotated[int, Field(strict=True, ge=0, le=2_147_483_647)]


def business_date(now: datetime) -> date:
    if now.utcoffset() is None:
        raise ValueError("Autopilot requires a timezone-aware timestamp")
    return now.astimezone(IST).date()


def require_tenant(db: Session, tenant: str) -> None:
    if not tenant or tenants.slug_of(str(db.get_bind().engine.url.database or "")) != tenant:
        raise ValueError("Autopilot requires a session for the named company")


def money(value: Any) -> Decimal:
    """Require a finite, nonnegative amount representable in the policy's paise columns."""
    amount = to_decimal(value)
    if not amount.is_finite() or not 0 <= amount < Decimal("10000000000000000") or round_money(amount) != amount:
        raise ValueError("use a nonnegative amount in whole paise")
    return round_money(amount)


class PolicyValues(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: StrictBool
    trial_mode: StrictBool
    autopilot_limit: Decimal
    daily_cap_count: Nonnegative
    daily_cap_value: Decimal
    undo_minutes: Nonnegative
    price_check_pct: Annotated[Decimal, Field(ge=0, le=100, allow_inf_nan=False)]
    duplicate_window_days: Nonnegative
    mrp_mode: Mode
    request_mode: Mode
    po_mode: Mode
    receipt_mode: Mode
    invoice_mode: Mode
    # steps of a local stage the company keeps with a person (None on an edit: keep the published list)
    person_actions: tuple[str, ...] | None = None

    @field_validator("autopilot_limit", "daily_cap_value", mode="before")
    @classmethod
    def _amount(cls, value: Any) -> Decimal:
        try:
            return money(value)
        except (TypeError, ValueError, DecimalException) as exc:
            raise ValueError("use a nonnegative decimal amount in whole paise") from exc

    @field_validator("price_check_pct", mode="before")
    @classmethod
    def _percent(cls, value: Any) -> Decimal:
        try:
            return to_decimal(value)
        except (TypeError, ValueError, DecimalException) as exc:
            raise ValueError("use an exact decimal percentage") from exc


class PolicyEdit(PolicyValues):
    expected_revision: Annotated[int, Field(strict=True, gt=0)]
    effective_from: date
    reason: str

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("give a reason for the policy change")
        return value.strip()


class Policy(PolicyValues):
    person_actions: tuple[str, ...] = ()
    id: int
    revision: int
    effective_from: date
    created_at: datetime
    created_by: str
    reason: str


def lock_switch(db: Session, *, exclusive: bool = False) -> None:
    """Serialize Autopilot business writes with policy publication and switch handover."""
    query = (
        "select id from autonomy_global where id = 1 for update"
        if exclusive
        else "select id from autonomy_global where id = 1 for share"
    )
    db.execute(text(query))


def policy_in_force(db: Session, on: date) -> Policy:
    row = (
        db.execute(
            text("""
            select * from autopilot_policy_version
            where effective_from <= :on and revision >= coalesce((
                select max(revision) from autopilot_policy_version
                where effective_from <= :on and not enabled
            ), 0)
            order by effective_from desc, revision desc limit 1
        """),
            {"on": on},
        )
        .mappings()
        .one()
    )
    return Policy.model_validate(dict(row))


def stage_mode(db: Session, stage: Stage, on: date) -> Mode:
    return mode_for(policy_in_force(db, on), stage)


def mode_for(policy: Policy, stage: Stage) -> Mode:
    return {
        "mrp": policy.mrp_mode,
        "request": policy.request_mode,
        "po": policy.po_mode,
        "receipt": policy.receipt_mode,
        "invoice": policy.invoice_mode,
    }[stage]


def listing(db: Session, on: date) -> dict[str, Any]:
    policy = policy_in_force(db, on)
    versions = db.execute(
        text(
            "select revision, effective_from, created_at, created_by, reason from autopilot_policy_version order by revision desc"
        )
    ).mappings()
    return {
        "policy": policy.model_dump(mode="json"),
        "effective_from": policy.effective_from,
        "revision": policy.revision,
        "configured_at": policy.created_at,
        "versions": [dict(row) for row in versions],
    }


def _person_actions(db: Session, given: tuple[str, ...] | None, latest: int) -> list[str]:
    """The steps kept with a person: as given (each one an Autopilot step), or as the latest revision has them."""
    if given is None:
        kept = db.execute(
            text("select person_actions from autopilot_policy_version where revision = :r"), {"r": latest}
        ).scalar_one()
        return list(kept or [])
    from p2p.agents.autopilot import STAGES  # noqa: PLC0415 - the steps live with the Autopilot gate

    unknown = sorted(set(given) - STAGES.keys())
    if unknown:
        raise HTTPException(422, f"these are not Autopilot steps: {', '.join(unknown)}")
    return sorted(set(given))


def publish(db: Session, tenant: str, actor: Actor, edit: PolicyEdit, *, now: datetime) -> dict[str, Any]:
    """Validate and publish a complete version in the caller's transaction."""
    require_tenant(db, tenant)
    today = business_date(now)
    if edit.effective_from < today or (not edit.enabled and edit.effective_from != today):
        raise HTTPException(422, "use today or a future effective date. Switching off requires today")
    lock_switch(db, exclusive=True)
    latest = int(db.execute(text("select max(revision) from autopilot_policy_version")).scalar_one())
    if edit.expected_revision != latest:
        raise HTTPException(409, "reload the latest Autopilot policy revision before editing")
    previous = policy_in_force(db, edit.effective_from)
    values = edit.model_dump(exclude={"expected_revision", "effective_from", "reason"})
    values["person_actions"] = _person_actions(db, edit.person_actions, latest)
    revision = latest + 1
    db.execute(
        text("""
            insert into autopilot_policy_version (
                revision, effective_from, created_at, created_by, reason, enabled, trial_mode, autopilot_limit,
                daily_cap_count, daily_cap_value, undo_minutes, price_check_pct, duplicate_window_days,
                mrp_mode, request_mode, po_mode, receipt_mode, invoice_mode, person_actions
            ) values (
                :revision, :effective_from, :created_at, :created_by, :reason, :enabled, :trial_mode, :autopilot_limit,
                :daily_cap_count, :daily_cap_value, :undo_minutes, :price_check_pct, :duplicate_window_days,
                :mrp_mode, :request_mode, :po_mode, :receipt_mode, :invoice_mode, :person_actions
            )
        """),
        {
            **values,
            "revision": revision,
            "effective_from": edit.effective_from,
            "created_at": now,
            "created_by": actor.identity,
            "reason": edit.reason,
        },
    )
    task_ids: list[int] = []
    if not edit.enabled:
        from p2p.agents import autopilot

        task_ids = autopilot.handover(db, tenant, reason=edit.reason, now=now)["task_ids"]
    # Step 3 provides this hook. The parallel worktree tests supply its documented test double.
    change_id: int = getattr(setting_changes, "record_applied")(  # noqa: B009 - Step 3 supplies this hook
        db,
        actor,
        tenant=tenant,
        area="autopilot",
        key="policy",
        old=previous.model_dump(mode="json"),
        new=policy_in_force(db, edit.effective_from).model_dump(mode="json"),
        reason=edit.reason,
    )
    return {
        "status": "applied",
        "revision": revision,
        "effective_from": edit.effective_from,
        "change_id": change_id,
        "task_ids": task_ids,
    }
