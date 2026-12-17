"""Apply an effective supplier split to quantities using live eligibility provided by sourcing."""

from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.mrp import split_qty
from p2p.mrp import policy
from p2p.platform import permissions, tasks


def is_mrp_buy(db: Session, request_no: str | None, line_no: int | None) -> bool:
    if request_no is None or line_no is None:
        return False
    return bool(
        db.scalar(
            text("""
            select exists (
                select 1 from material_request_buy b
                join material_request_line ml on ml.id = b.mr_line_id
                join material_requirement q on q.id = ml.requirement_id
                join item i on i.code = q.item_code
                where b.request_no = :no and b.request_line_no = :line and b.qty > 0
                  and q.source_kind = 'mrp' and coalesce(i.make_or_buy, 'buy') = 'buy'
            )
            """),
            {"no": request_no, "line": line_no},
        )
    )


def hold(
    db: Session, tenant: str, ref: str, item: str, location: str | None, allocation: dict[str, Any], *, now: datetime
) -> None:
    from p2p.sourcing.price_review import buyer_for  # noqa: PLC0415 - price reviews import the sourcing service

    buyer = buyer_for(db, tenant, item)
    if not buyer or not permissions.can(db, buyer, "po.create", location=location):
        buyer = next(
            (
                user_id
                for user_id in db.scalars(text("select user_id from user_profile order by user_id"))
                if permissions.can(db, user_id, "po.create", location=location)
            ),
            0,
        )
    if buyer:
        tasks.create_task(
            db,
            tenant,
            kind="mrp_supplier_shares",
            title=f"Review supplier shares for {ref}",
            assignee=buyer,
            sla_hours=9,
            now=now,
            case_key=f"mrp_supplier_shares:{ref}",
            payload={"ref": ref, "item_code": item, "location": location, "allocation": allocation},
        )


def allocation_for(
    db: Session,
    item: str,
    location: str | None,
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
