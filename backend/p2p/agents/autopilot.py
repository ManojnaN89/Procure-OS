"""stub until step 4 merges"""

from datetime import date, datetime
from typing import Any, Literal

from sqlalchemy.orm import Session


def policy_in_force(db: Session, on: date) -> Any:
    raise NotImplementedError("stub until step 4 merges")


def stage_mode(db: Session, stage: str, on: date) -> Literal["erp", "local", "off"]:
    raise NotImplementedError("stub until step 4 merges")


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
    raise NotImplementedError("stub until step 4 merges")


def handover(db: Session, tenant: str, *, reason: str, now: datetime) -> Any:
    raise NotImplementedError("stub until step 4 merges")
