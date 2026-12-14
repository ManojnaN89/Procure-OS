"""The buyer changes an item's walk-away on the Negotiation tab (N-a): up or down, from the target to the request
line's estimate, with a reason. Each change is a new `rfq_walk_away` row (the history: who, when, why) and an audit
row; the map reads the latest (sourcing/negotiation_map.py). Only the RFQ's buyer, or a person who may prepare
quotation requests at its delivery location, may set it. The walk-away is the most the company will pay: it never goes
to a supplier, and a message holding it is refused (sourcing/negotiation_ask.py `_secrets`)."""

from datetime import date
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.workflow import org_code_of
from p2p.formulas import negotiation as figures
from p2p.formulas.money import format_inr
from p2p.platform import audit, permissions
from p2p.platform.sod import Actor
from p2p.sourcing import negotiation_ask, negotiation_map
from p2p.sourcing.negotiation_ask import AskError


class ChangeRequest(BaseModel):
    line: int = Field(ge=1)
    price: Decimal
    reason: str = Field(default="", max_length=500)


def may_change(db: Session, no: str, user_id: int) -> bool:
    """The RFQ's buyer, or someone with `rfq.create` at its delivery location."""
    buyer, location = db.execute(text("select buyer, delivery_location from rfq where no = :n"), {"n": no}).one()
    if buyer and org_code_of(db, user_id) == buyer:
        return True
    return permissions.can(db, user_id, "rfq.create", location=location)


def change(db: Session, no: str, req: ChangeRequest, actor: Actor, today: date) -> dict[str, Any]:
    """Set the item's walk-away; the caller commits."""
    if actor.kind != "user" or not may_change(db, no, int(actor.id)):
        raise AskError("Only this request's buyer, or a buyer at its location, may change the walk-away.", 403)
    reason = req.reason.strip()
    if not reason:
        raise AskError("Say why the walk-away is changed.", 422)
    items = negotiation_map.build(db, no, today, can_send=True)["items"]
    item = next((i for i in items if i["line"] == req.line), None)
    if item is None or not item["plan"]:
        raise AskError("This item has no target, so there is no walk-away to change.", 422)
    if item["awarded"]:
        raise AskError("This item is awarded already.", 409)
    plan = item["plan"]
    target, best = Decimal(plan["target"]), Decimal(plan["best"])
    cap = Decimal(plan["walk_cap"]) if plan["walk_cap"] else None
    problem = figures.walk_away_problem(req.price, target, cap)
    if problem:
        raise AskError(
            {
                "paise": "Give the walk-away in rupees and paise.",
                "below_target": f"The walk-away cannot be below the target, {format_inr(target)} a unit.",
                "above_cap": f"The walk-away cannot be above the request's estimate, {format_inr(cap or 0)} a unit.",
            }[problem],
            422,
        )
    db.execute(
        text(
            "insert into rfq_walk_away (rfq_no, rfq_line_no, price, best, reason, set_by) "
            "values (:n, :l, :p, :b, :r, :by)"
        ),
        {"n": no, "l": req.line, "p": req.price, "b": best, "r": reason, "by": actor.identity},
    )
    audit.record(
        db, actor, "rfq.negotiation.walk_away", "rfq", no, reason=reason,
        before={"line": req.line, "walk_away": plan["walk_away"]},
        after={"line": req.line, "walk_away": str(req.price), "best": str(best), "target": str(target)},
    )  # fmt: skip
    negotiation_ask.close_stale(db, no, today)  # a plan the Manager was asked to approve on the old figure closes
    return {"line": req.line, "walk_away": str(req.price)}
