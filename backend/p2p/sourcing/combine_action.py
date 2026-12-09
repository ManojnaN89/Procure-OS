"""The buyer's "combine" on the dashboard: approved lines of several requests for the same item, not yet sourced, bought
together (SAP combines at the buying stage, ME57/ME59N).

How they are bought comes from the buying route of each line, as sourcing would decide it now:
- every line goes to quotation: one combined RFQ per item (`combined.create`), a draft that a buyer confirms to send;
- every line is on a contract: the routes are saved and one order per supplier is made (`ordering.order_together`).
Anything else is not combined here: the buyer opens the requisitions. Nothing goes to a supplier from here except
through the sending and approval rules each of those services already follows.
"""

from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from p2p.mrp import buy_preview
from p2p.orders import service as ordering
from p2p.platform.sod import Actor
from p2p.sourcing import combined, route, service

RFQ, PO = "rfq", "po"
LABELS = {RFQ: "Create one RFQ", PO: "Create one PO"}


class CombineError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def item_key(line: dict[str, Any]) -> tuple[str, str, str]:
    """Lines of one item, category and delivery place can share one RFQ or one order line."""
    return str(line["item_code"]), str(line["category"] or ""), str(line["delivery_location"] or "")


def pairs_of(lines: list[dict[str, Any]]) -> list[tuple[str, int]]:
    return [(str(line["request_no"]), int(line["line_no"])) for line in lines]


def how_to_buy(db: Session, lines: list[dict[str, Any]], as_of: date) -> str | None:
    """'rfq' when every line goes to quotation, 'po' when every line is bought on a contract, else None."""
    router = route.Router(db, as_of)
    kinds = {
        buy_preview.route_of(db, router, line, as_of, emergency=line["priority"] == "emergency")[1].kind
        for line in lines
    }
    return {"rfq": RFQ, "contract": PO}.get(next(iter(kinds))) if len(kinds) == 1 else None


def can_combine(db: Session, lines: list[dict[str, Any]], as_of: date) -> str | None:
    """How these lines (all of one item) would be bought together, or None when they cannot be."""
    how = how_to_buy(db, lines, as_of)
    if how == RFQ and combined.blocker(db, pairs_of(lines)):
        return None
    return how


def run(
    db: Session, tenant: str, actor: Actor, *, how: str, lines: list[dict[str, Any]], as_of: date
) -> dict[str, Any]:
    """Combine the lines (rows of the buyer's lines to buy, so approved, open and not sourced). Nothing is made when
    any line cannot join."""
    if how not in LABELS:
        raise CombineError("how is rfq or po", 422)
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for line in lines:
        groups[item_key(line)].append(line)
    if any(len({line["request_no"] for line in group}) < 2 for group in groups.values()):
        raise CombineError("combining joins the lines of at least two requisitions for each item", 422)
    if how_to_buy(db, lines, as_of) != how:
        raise CombineError("these lines are no longer bought that way: open the requisitions", 409)
    if how == RFQ:
        for group in groups.values():
            if why := combined.blocker(db, pairs_of(group)):
                raise CombineError(why, 422)
        made = [
            combined.create(db, tenant, actor, request_lines=pairs_of(group), as_of=as_of) for group in groups.values()
        ]
        return {
            "how": RFQ, "rfqs": [m.rfq_no for m in made], "requests": sorted({n for m in made for n in m.requests}),
            "proposals": [m.send_proposal_id for m in made if m.send_proposal_id], "notes": [n for m in made for n in m.notes],
        }  # fmt: skip
    by_request: dict[str, list[int]] = defaultdict(list)
    for no, line_no in pairs_of(lines):
        by_request[no].append(line_no)
    for no, line_nos in sorted(by_request.items()):
        service.source_request(db, tenant, no, actor, as_of=as_of, queue_orders=False, only_lines=line_nos)
    result = ordering.order_together(db, tenant, pairs_of(lines), actor, as_of=as_of)
    return {
        "how": PO, "pos": result.pos, "waiting": result.waiting, "approved": result.approved, "held": result.held,
        "requests": sorted(by_request), "notes": result.skipped,
    }  # fmt: skip
