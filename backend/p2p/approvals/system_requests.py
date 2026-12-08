"""Requests the system writes (not typed in by a person) and the company setting that lets them skip approval.

The plan behind a shortfall, a reorder point or an ERP requisition was approved already; the control sits at the order.
When `system_requests_need_approval` is false such a request approves itself at any value. A request a person typed in
(the form, an email, plain words, a person's own material request or restock, an assistant draft) always follows the
approval rules. Only these sources count as the system's; any other, or a person's line combined into the request,
keeps the rules.
"""

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import settings

SETTING = "system_requests_need_approval"

# the sources the system acts on by itself, in words (a material request's kind, a demand line's kind)
MATERIAL_SOURCES = {
    "production_order": "a production order's material shortfall",
    "mrp": "MRP",
    "joiner": "a joiner plan",
    "erp_pr": "an ERP purchase requisition",
}
DEMAND_SOURCES = {
    "erp_pr": "an ERP purchase requisition",
    "erp_mrp": "MRP",
    "joiner_plan": "a joiner plan",
    "reorder_point": "reorder-point replenishment",
}


def need_approval(db: Session) -> bool:
    """Whether system-made requests follow the approval rules like any other (the default)."""
    return settings.value(db, SETTING, "true") != "false"


def origin(db: Session, no: str) -> str | None:
    """Where a system-made request came from, in words; None when a person had a hand in it or the source is unknown."""
    head: Any = db.execute(text("select channel, requester, source_ref from request where no = :n"), {"n": no}).first()
    if head is None or head.channel != "planning" or head.requester is not None:
        return None
    material = db.scalars(
        text(
            "select distinct m.source_kind from material_request_buy b "
            "join material_request_line l on l.id = b.mr_line_id join material_request m on m.no = l.mr_no "
            "where b.request_no = :n and b.qty > 0 and l.status <> 'cancelled' and m.status <> 'cancelled'"
        ),
        {"n": no},
    ).all()
    demand = db.scalars(
        text(
            "select distinct d.source_kind from autopilot_demand_link k join autopilot_demand_line d on d.id = k.demand_id "
            "where k.document_type = 'request' and k.role = 'request' and k.document_ref = :n and k.qty > 0"
        ),
        {"n": no},
    ).all()
    found = {MATERIAL_SOURCES.get(kind) for kind in material} | {DEMAND_SOURCES.get(kind) for kind in demand}
    if str(head.source_ref or "").startswith("replenishment:"):
        found.add("reorder-point replenishment")
    if None in found or not found:  # a source that is not the system's (a person's manual need) keeps the rules
        return None
    return ", ".join(sorted(str(f) for f in found))


def waived_origin(db: Session, no: str) -> str | None:
    """The request's source when the company setting lets it skip approval, else None."""
    return None if need_approval(db) else origin(db, no)
