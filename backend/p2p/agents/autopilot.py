"""stub until step 4 merges"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session


def policy_in_force(db: Session, on: date) -> Any:
    raise NotImplementedError("stub until step 4 merges")


def stage_mode(db: Session, stage: str, on: date) -> str:
    return "off"


def may_do(
    db: Session,
    tenant: str,
    action: str,
    case_key: str,
    *,
    subject: dict[str, Any],
    facts: dict[str, Any],
    now: datetime,
    attempt_key: str,
) -> Any:
    return {"allowed": False, "reason_code": "autopilot_off", "reason": "stub until step 4 merges"}


def reserve_po_capacity(
    db: Session,
    tenant: str,
    po_no: str,
    version: int,
    taxable: Decimal,
    *,
    now: datetime,
) -> Any:
    raise NotImplementedError("stub until step 4 merges")


def finish_po_capacity(
    db: Session,
    po_no: str,
    version: int,
    *,
    disposition: str,
    now: datetime,
) -> Any:
    raise NotImplementedError("stub until step 4 merges")


def handover(db: Session, tenant: str, *, reason: str, now: datetime) -> Any:
    raise NotImplementedError("stub until step 4 merges")
