"""Loaded by the API process in browser tests, for test actions and the optional fixture clock."""

import os
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from p2p.formulas.calendar import pin_today
from p2p.platform import proposals
from p2p.platform.sod import Actor

if day := os.environ.get("P2P_WEB_TEST_DAY"):
    pin_today(date.fromisoformat(day))


@proposals.executor("test.web_release")
def release(db: Session, payload: dict[str, Any], approver: Actor) -> dict[str, Any]:
    return {"released": payload["invoice"]}
