"""The role home board of the main app's Dashboard (`GET /api/workspace/board/{board}`). Read only."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from p2p.platform import boards, routing

router = APIRouter(prefix="/api", tags=["workspace"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]


@router.get("/workspace/board/{board}")
def role_board(board: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    """One role's home: headline, four key figures, the ranked queue, recommendations and charts. Every figure is read
    only where this person's permissions reach it; the board itself is open to anyone signed in."""
    if board not in boards.BOARDS:
        raise HTTPException(404, f"board must be one of {', '.join(boards.BOARDS)}")
    return boards.build(db, ctx, board)
