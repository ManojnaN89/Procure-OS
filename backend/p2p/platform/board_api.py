"""The role home board of the main app's Dashboard (`GET /api/workspace/board/{board}`). Read only."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.formulas.money import format_qty
from p2p.platform import boards, permissions, reference, routing
from p2p.platform.boards import admin, buying, finance, manager, supply
from p2p.platform.boards.common import Env
from p2p.platform.permissions import require_any

router = APIRouter(prefix="/api", tags=["workspace"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]


@router.get("/workspace/budget-use", dependencies=[Depends(require_any(*manager.BUDGET_READ))])
def budget_use(
    db: Db, ctx: Ctx, watch: bool = False, holder: str | None = None, centre: bool | None = None
) -> dict[str, Any]:
    env = Env(db, ctx, business_today(), reference.company_calendar(db))
    return {"rows": [
        {"holder": r["holder"], "centre": r["centre"], "name": r["name"], "tone": r["tone"], "owner": r["owner"],
         "budget": str(r["budget"]), "used": str(r["used"]),
         "percent": manager.budget_percent(r["share"])}
        for r in manager.budgets(env)
        if (not watch or r["tone"]) and (holder is None or r["holder"] == holder and r["centre"] == centre)
    ]}  # fmt: skip


@router.get("/workspace/delivery-risk-lines", dependencies=[Depends(require_any(*supply.RISK_READ))])
def delivery_risk_lines(db: Db, ctx: Ctx) -> list[dict[str, Any]]:
    env = Env(db, ctx, business_today(), reference.company_calendar(db))
    return [
        {
            "record": r["po_no"],
            "item": f"Line {r['line_no']} · {r['description'] or r['item_code']} · {r['supplier']}",
            "reason": "Delivery overdue" if r["due"] < env.today else "Promised after the need-by date",
            "owner": r["owner"],
            "nextStep": "Confirm a recovery date with the supplier",
            "due": r["due"],
            "value": str(r["value"]),
            "href": f"#/purchase-orders/{r['po_no']}",
            "action": "Open order",
        }
        for r in supply.visible_risks(env, supply.open_lines(env))
    ]


@router.get("/workspace/requests-to-buy", dependencies=[Depends(require_any(*buying.BUY_READ))])
def requests_to_buy(db: Db, ctx: Ctx) -> list[dict[str, Any]]:
    """One row per purchase requisition with approved lines still to source (the count the card and the menu show)."""
    env = Env(db, ctx, business_today(), reference.company_calendar(db))
    return [
        {
            "record": r["request_no"],
            "item": r["names"][0] + (f" and {len(r['names']) - 1} more" if len(r["names"]) > 1 else ""),
            "items": r["names"],
            "qty": format_qty(r["qty"]) if r["qty"] is not None else None,
            "uom": r["uom"],
            "owner": r["owner"],
            "due": r["need_by"],
            "value": str(r["value"]),
            "href": f"#/requisitions/{r['request_no']}",
            "action": r["step"],
        }
        for r in buying.requisitions_to_buy(env, buying.lines_to_buy(env))
    ]


@router.get("/workspace/imports-needing-attention", dependencies=[Depends(require_any("admin.settings"))])
def imports_needing_attention(db: Db, ctx: Ctx) -> list[dict[str, Any]]:
    env = Env(db, ctx, business_today(), reference.company_calendar(db))
    return admin.imports(env)


@router.get(
    "/workspace/finance-menu-counts", dependencies=[Depends(require_any(*permissions.INVOICES, *permissions.PAYMENTS))]
)
def finance_menu_counts(db: Db, ctx: Ctx) -> dict[str, int]:
    """Finance's side-menu badges and tab counts: the same figures as the cards of the Finance dashboard."""
    return finance.menu_counts(Env(db, ctx, business_today(), reference.company_calendar(db)))


@router.get("/workspace/board/{board}")
def role_board(board: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    """One role's home: headline, four key figures, the ranked queue, recommendations and charts. Every figure is read
    only where this person's permissions reach it; the board itself is open to anyone signed in."""
    if board not in boards.BOARDS:
        raise HTTPException(404, f"board must be one of {', '.join(boards.BOARDS)}")
    return boards.build(db, ctx, board)
