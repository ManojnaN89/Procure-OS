"""Apply an effective supplier split to quantities using live eligibility provided by sourcing."""

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from p2p.formulas.mrp import split_qty
from p2p.mrp import policy


def allocation_for(
    db: Session,
    item: str,
    location: str,
    qty: Decimal,
    on: date,
    eligible: Callable[[str, Decimal], bool],
) -> dict[str, Any]:
    """The selector supplies its existing qualification and Autopilot checks for each part."""
    policy.lock(db)
    rule = policy.get_shares(db, item, location, on)
    shares, revision = rule["shares"], rule["revision"]
    if not shares:
        return {"revision": revision, "status": "no_rule", "parts": [], "reason_code": None}
    quantum = policy.get(db, item, location, on)["policy"]["qty_quantum"]
    try:
        parts = split_qty(qty, shares, quantum)
    except ValueError:
        return {"revision": revision, "status": "stop", "parts": shares, "reason_code": "invalid_split_quantity"}
    if any(not eligible(part["supplier_code"], part["qty"]) for part in parts):
        return {"revision": revision, "status": "stop", "parts": shares, "reason_code": "supplier_ineligible"}
    return {"revision": revision, "status": "ready", "parts": parts, "reason_code": None}
