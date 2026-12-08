"""Requests that come from the ERP, and the company setting that lets them skip approval.

The owner's rule (8 Dec 2026): a requisition the ERP raised (an ERP purchase requisition, an MRP result) was approved
upstream, so when `system_requests_need_approval` is false it approves itself at any value. Everything else follows the
approval rules: a request a person typed in, the platform's own shortfalls (a production order's stock check, a reorder
point, a joiner plan) and forward buying. A request mixing an ERP line with any other source keeps the rules.
"""

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import settings

SETTING = "system_requests_need_approval"

# the ERP sources whose requests need no approval here, in words (a material request's kind, a demand line's kind)
MATERIAL_SOURCES = {
    "mrp": "the ERP's MRP",
    "erp_pr": "an ERP purchase requisition",
}
DEMAND_SOURCES = {
    "erp_pr": "an ERP purchase requisition",
    "erp_mrp": "the ERP's MRP",
}


def need_approval(db: Session) -> bool:
    """Whether system-made requests follow the approval rules like any other (the default)."""
    return settings.value(db, SETTING, "true") != "false"


def origin(db: Session, no: str) -> str | None:
    """Which ERP source a request came from, in words; None when any other source (or a person) is in it."""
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
    if str(head.source_ref or "").startswith("replenishment:"):  # a reorder point is the platform's own shortfall
        return None
    found = {MATERIAL_SOURCES.get(kind) for kind in material} | {DEMAND_SOURCES.get(kind) for kind in demand}
    if None in found or not found:  # any source that is not the ERP's keeps the rules
        return None
    return ", ".join(sorted(str(f) for f in found))


def waived_origin(db: Session, no: str) -> str | None:
    """The request's source when the company setting lets it skip approval, else None."""
    return None if need_approval(db) else origin(db, no)
