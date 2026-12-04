"""The role home board of the main app's Dashboard (`GET /api/workspace/board/{board}`). Read only."""

from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.platform import boards, reference, routing
from p2p.platform.boards import manager
from p2p.platform.boards.common import Env
from p2p.platform.permissions import require_any

router = APIRouter(prefix="/api", tags=["workspace"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]


@router.get("/workspace/budget-use", dependencies=[Depends(require_any(*manager.BUDGET_READ))])
def budget_use(
    db: Db, ctx: Ctx, watch: bool = False, holder: str | None = None, centre: bool | None = None
) -> dict[str, Any]:
    env = Env(db, ctx, business_today(), reference.calendar_for(db))
    return {"rows": [
        {"holder": r["holder"], "centre": r["centre"], "name": r["name"], "tone": r["tone"],
         "budget": str(r["budget"]), "used": str(r["used"]),
         "percent": str((r["share"] * 100).quantize(Decimal("0.01"))) if r["share"] is not None else None}
        for r in manager.budgets(env)
        if (not watch or r["tone"]) and (holder is None or r["holder"] == holder and r["centre"] == centre)
    ]}  # fmt: skip


@router.get("/workspace/board/{board}")
def role_board(board: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    """One role's home: headline, four key figures, the ranked queue, recommendations and charts. Every figure is read
    only where this person's permissions reach it; the board itself is open to anyone signed in."""
    if board not in boards.BOARDS:
        raise HTTPException(404, f"board must be one of {', '.join(boards.BOARDS)}")
    return boards.build(db, ctx, board)
