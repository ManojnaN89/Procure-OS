"""Cost recipes and the target suggested from them (owner, 14 Dec): what an item's price is made of, the market check
on an RFQ item, and the buyer taking the suggestion. The work is in sourcing/cost_recipe.py and
sourcing/cost_suggestion.py; the model steps are ai_steps/cost_recipe.py and ai_steps/driver_move.py.

Reading needs the quotation screens' permissions. Proposing, confirming and editing a recipe is for a buyer
(`rfq.create`) or an administrator (`admin.rules`). Taking a suggestion is for a buyer at the RFQ's location."""

from datetime import date
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from p2p.formulas import cost_recipe as formula
from p2p.formulas.calendar import business_today
from p2p.platform import routing, ui_api
from p2p.platform.permissions import reads, require, require_any
from p2p.platform.sod import user
from p2p.sourcing import cost_recipe, cost_suggestion

router = APIRouter(prefix="/api", tags=["cost-recipe"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Editor = Annotated[routing.TenantContext, Depends(require_any("rfq.create", "admin.rules"))]
Buyer = Annotated[routing.TenantContext, Depends(require("rfq.create"))]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]


class DriverBody(BaseModel):
    name: str = Field(min_length=1, max_length=formula.NAME_MAX)
    share: Decimal = Field(allow_inf_nan=False)
    reason: str = Field(default="", max_length=200)


class ConfirmBody(BaseModel):
    drivers: list[DriverBody] | None = None  # none: confirm the open proposal as it is
    fixed_share: Decimal | None = Field(default=None, allow_inf_nan=False)
    effective_from: date | None = None
    reason: str = Field(default="", max_length=500)


def _fail(db: Session, exc: cost_recipe.RecipeError | cost_suggestion.SuggestionError) -> HTTPException:
    db.rollback()
    return HTTPException(exc.status, str(exc))


@router.get("/cost-recipes/{scope}/{code}", dependencies=[reads("quotations")])
def get_recipe(scope: str, code: str, db: Db) -> dict[str, Any]:
    try:
        return cost_recipe.view(db, scope, code, business_today())
    except cost_recipe.RecipeError as exc:
        raise _fail(db, exc) from None


@router.post("/cost-recipes/{scope}/{code}/propose")
def propose_recipe(scope: str, code: str, db: Db, ctx: Editor) -> dict[str, Any]:
    """Run the model step: a recipe is drafted and kept as proposed; it is not used until a person confirms it."""
    try:
        return cost_recipe.propose(
            db, ctx.slug, ui_api.assistant_gateway(), scope, code, user(ctx.user_id), business_today()
        )
    except cost_recipe.RecipeError as exc:
        raise _fail(db, exc) from None


@router.post("/cost-recipes/{scope}/{code}/confirm")
def confirm_recipe(scope: str, code: str, body: ConfirmBody, db: Db, ctx: Editor) -> dict[str, Any]:
    """Confirm the proposal as it is, or confirm the drivers and shares given (an edit)."""
    drivers = [formula.Driver(d.name, d.share) for d in body.drivers] if body.drivers is not None else None
    reasons = {d.name: d.reason for d in body.drivers or [] if d.reason}
    try:
        done = cost_recipe.confirm(
            db, scope, code, user(ctx.user_id), business_today(), drivers=drivers, fixed_share=body.fixed_share,
            reasons=reasons, effective_from=body.effective_from, reason=body.reason,
        )  # fmt: skip
    except cost_recipe.RecipeError as exc:
        raise _fail(db, exc) from None
    db.commit()
    return done


@router.get("/rfqs/{no}/lines/{line}/cost-suggestion", dependencies=[reads("quotations")])
def get_suggestion(no: str, line: int, db: Db) -> dict[str, Any]:
    """The suggestion from what is already kept this week. No model is asked."""
    try:
        got = cost_suggestion.for_line(db, no, line, business_today())
    except cost_suggestion.SuggestionError as exc:
        raise _fail(db, exc) from None
    taken = cost_suggestion.latest(db, no, line)  # what the buyer took last, so the tab can say so
    return {
        **got,
        "applied": None if taken is None else {
            "target": str(taken["target"]), "walk_away": str(taken["walk_away"]), "applied_at": taken["applied_at"].isoformat()
        },
    }  # fmt: skip


@router.post("/rfqs/{no}/lines/{line}/cost-suggestion/check")
def check_market(no: str, line: int, db: Db, ctx: Buyer) -> dict[str, Any]:
    """The buyer asks for the market check now: the drivers' moves are searched for (and kept for the week)."""
    try:
        return cost_suggestion.for_line(db, no, line, business_today(), gateway=ui_api.assistant_gateway())
    except cost_suggestion.SuggestionError as exc:
        raise _fail(db, exc) from None


@router.post("/rfqs/{no}/lines/{line}/cost-suggestion/apply")
def apply_suggestion(no: str, line: int, db: Db, ctx: Ctx) -> dict[str, Any]:
    """The buyer takes the suggestion: recorded with its sources. Nothing is applied by itself."""
    try:
        done = cost_suggestion.apply(db, no, line, user(ctx.user_id), business_today())
    except cost_suggestion.SuggestionError as exc:
        raise _fail(db, exc) from None
    db.commit()
    return done
