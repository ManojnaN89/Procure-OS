"""The chain from a plan line to an RFQ: one read-only service the tracker, the strips and the trace links all read.

Four reads, no writes. Three are open to any signed-in person of the company: the plan-to-RFQ tracker, the trace of one
record (back to its plan line and forward to the RFQ), and what happens next. The fourth is the tree of documents on the
Tracker tab of a purchase request, quotation request or order, shown to whoever may open that document's page. The service
behind the first three is `plan_tracker`; these routes only shape it, and answer a missing record with a plain sentence
(or, for the strip on a record page, with an empty chain: a record raised by hand is not on a plan line, and that is not
a failure).
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.formulas.words import count
from p2p.invoices import doc_tree, track
from p2p.platform import plan_progress, plan_tracker, routing
from p2p.platform.permissions import reads

router = APIRouter(prefix="/api/trace", tags=["trace"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]


@router.get("/plan", dependencies=[reads("plan")])
def plan_tracker_lines(db: Db, ctx: Ctx, plan_no: str | None = None) -> dict[str, Any]:
    """One row per open plan line: the seven stages, the record of each, and who it waits on; `progress` adds where its
    bought parts stand (status, bar, next step; one order adds its trail and parts), and `cards` the four figures for all
    plants and for each plant."""
    today = business_today()
    rows, covers = plan_tracker.lines_and_cover(db, today, plan_no=plan_no)
    progress = plan_progress.orders(db, plan_no=plan_no, today=today)
    coverage = {cover.no: cover for cover in covers}
    for order in progress:
        cover = coverage.get(order["plan_no"])
        order["production_risk"] = bool(cover and cover.at_risk(today))
        if cover and order["production_risk"]:
            if order["status"] == "on_track":
                order.update(status="at_risk", status_label="At risk", status_reason="Parts still need cover")
            if cover.store:
                order["status_reason"] = f"{count(cover.store, 'part')} waiting for the store"
    by_no = {p["plan_no"]: p for p in progress}
    for row in rows:
        row["progress"] = by_no.get(row["plan_no"])
    plants = {p["location_code"]: [q for q in progress if q["location_code"] == p["location_code"]] for p in progress}
    return {
        "lines": rows,
        "count": len(rows),
        "as_of": today.isoformat(),
        "cards": plan_progress.cards(progress),
        "cards_by_plant": {code: plan_progress.cards(orders) for code, orders in plants.items()},
    }


@router.get("/chain/{kind}/{no}", dependencies=[reads("trace")])
def trace_chain(db: Db, ctx: Ctx, kind: str, no: str, soft: bool = False) -> dict[str, Any]:
    """One record's trace: the plan line it came from, every stage it reached, and where it stands.

    `soft` answers a record that is not on a plan line with an empty chain instead of a 404. The strip on every record
    page asks this question, and most records (a request raised by hand) are not on a plan: the strip then shows nothing
    and the page loads with nothing failed in it."""
    try:
        return plan_tracker.chain(db, kind, no)
    except plan_tracker.NotInChain as exc:
        if soft:
            return {"rows": [], "title": None, "on_plan": False, "as_of": business_today().isoformat()}
        raise HTTPException(404, str(exc)) from None


@router.get("/next/{kind}/{no}", dependencies=[reads("trace")])
def trace_next(db: Db, ctx: Ctx, kind: str, no: str, soft: bool = False) -> dict[str, Any]:
    """What happens next for that record, in one plain sentence, and the screen the person opens.

    `soft` answers a record that is not on a plan line with an empty answer instead of a 404: the strip shows what to do
    next after an action, on every record, and most records are not on a plan at all."""
    try:
        return plan_tracker.next_step(db, kind, no)
    except plan_tracker.NotInChain as exc:
        if soft:
            return {"on_plan": False, "message": "", "screen": None, "label": "", "stage": None, "state": None}
        raise HTTPException(404, str(exc)) from None


@router.get("/tree/{no}")
def document_tree(db: Db, ctx: Ctx, no: str) -> dict[str, Any]:
    """The Tracker tab: the purchase request, its quotation requests and orders as a tree, and the whole chain as
    steps (requisition, approval, RFQ, orders, receipts, invoices, payment). The tree carries no amounts; an
    invoice or payment amount in the steps is shown only to a reader who may read that amount."""
    found = track.document_key(db, no)
    access = doc_tree.PageAccess(db, ctx.user_id)
    if found is None or found[0] not in doc_tree.KINDS or not access.can_open(*found):
        raise HTTPException(404, "Document not found")
    return doc_tree.DocumentTree(db, access, *found).build()
