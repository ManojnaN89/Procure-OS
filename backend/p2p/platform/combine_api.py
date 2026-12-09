"""The buyer's "combine" action on the dashboard card: approved lines of several requisitions for one item, bought as
one RFQ or one order (services in sourcing/combine_action.py)."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.platform import reference, routing, sod
from p2p.platform.boards import buying
from p2p.platform.boards.common import Env
from p2p.platform.permissions import PermissionDenied, can_any, require_any
from p2p.sourcing import combine_action, combined

router = APIRouter(prefix="/api", tags=["combine"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Buyer = Annotated[routing.TenantContext, Depends(require_any("rfq.create", "po.create"))]
NEEDS = {combine_action.RFQ: "rfq.create", combine_action.PO: "po.create"}


class Line(BaseModel):
    request_no: str
    line_no: int


class Combine(BaseModel):
    how: Literal["rfq", "po"]
    lines: list[Line]


@router.post("/buying/combine")
def combine(body: Combine, db: Db, ctx: Buyer) -> dict[str, Any]:
    """Buy the lines together. The lines must still be approved and not sourced, within the buyer's places; a second
    click, or a line sourced meanwhile, is refused and nothing is made."""
    if not can_any(db, ctx.user_id, NEEDS[body.how]):
        raise HTTPException(403, "You may not do this")
    today = business_today()
    waiting = {(line["request_no"], line["line_no"]): line
               for line in buying.lines_to_buy(Env(db, ctx, today, reference.company_calendar(db)))}  # fmt: skip
    wanted = [(line.request_no, line.line_no) for line in body.lines]
    if not wanted or any(key not in waiting for key in wanted):
        raise HTTPException(409, "These lines are no longer waiting to be sourced")
    try:
        return combine_action.run(
            db,
            ctx.slug,
            sod.user(ctx.user_id),
            how=body.how,
            lines=[waiting[key] for key in dict.fromkeys(wanted)],
            as_of=today,
        )
    except (combine_action.CombineError, combined.CombinedError) as exc:
        db.rollback()
        raise HTTPException(exc.status, str(exc)) from None
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from None
