"""Requests the system makes, and the company setting that lets them skip approval.

The owner's rule (9 Dec 2026): a requisition the system makes (the ERP's MRP, a stock check or a material request's
shortfall, a reorder point, a joiner plan, an ERP purchase requisition) needs no approval when
`system_requests_need_approval` is false: it is approved when it is made, at any value. Which sources count is the
company setting `system_request_sources`. A request a person made follows the approval rules (what they say about its
value), and so do forward buying and the assistant's drafts. A request mixing a listed source with any other keeps the
rules.
"""

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import settings

SETTING = "system_requests_need_approval"
SOURCES_SETTING = "system_request_sources"

# The kinds `sources` finds behind a request, in words: a material request's kind (production_order, joiner, mrp,
# erp_pr, and material_request for one a person raised: its shortfall is still made by the system), a demand line's
# kind (erp_mrp, erp_pr, joiner_plan) or `replenishment` (a reorder point).
SOURCE_WORDS = {
    "mrp": "the ERP's MRP",
    "erp_mrp": "the ERP's MRP",
    "erp_pr": "an ERP purchase requisition",
    "production_order": "a stock check",
    "joiner": "a stock check",
    "material_request": "a stock check",
    "joiner_plan": "a joiner plan",
    "replenishment": "a reorder point",
}
DEFAULT_SOURCES = ",".join(SOURCE_WORDS)


def need_approval(db: Session) -> bool:
    """Whether system-made requests follow the approval rules like any other (the default)."""
    return settings.value(db, SETTING, "true") != "false"


def listed(db: Session) -> set[str]:
    """The source kinds the company counts as the system's own (the setting `system_request_sources`)."""
    return {kind.strip() for kind in settings.value(db, SOURCES_SETTING, DEFAULT_SOURCES).split(",") if kind.strip()}


def sources(db: Session, no: str) -> set[str]:
    """The kinds of source behind a request, see `SOURCE_WORDS`. Empty for a request a person made."""
    head: Any = db.execute(text("select channel, requester, source_ref from request where no = :n"), {"n": no}).first()
    if head is None:
        return set()
    if str(head.source_ref or "").startswith("replenishment:"):  # a reorder point, also when a person restocks
        return {"replenishment"}
    if head.channel != "planning" or head.requester is not None:
        return set()
    material = db.scalars(
        text(
            "select distinct case m.source_kind when 'manual' then 'material_request' else m.source_kind end "
            "from material_request_buy b "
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
    return {str(kind) for kind in (*material, *demand)}


def origin(db: Session, no: str) -> str | None:
    """Which listed source a request came from, in words; None when a person made it or any source in it is not listed."""
    found = sources(db, no)
    if not found or not found <= listed(db):  # one source that is not listed keeps the rules
        return None
    return ", ".join(sorted({SOURCE_WORDS.get(kind, kind.replace("_", " ")) for kind in found}))


def waived_origin(db: Session, no: str) -> str | None:
    """The request's source when the company setting lets it skip approval, else None."""
    return None if need_approval(db) else origin(db, no)
