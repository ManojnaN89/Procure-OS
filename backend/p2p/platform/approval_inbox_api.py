"""The approval inbox and the decision page's header (read only; deciding goes through each document's own routes)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from p2p.platform import approval_decision, approval_inbox, routing

router = APIRouter(prefix="/api/approvals", tags=["approvals"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]


@router.get("")
def inbox(db: Db, ctx: Ctx) -> dict[str, Any]:
    """Every decision waiting for this person as table rows, with a tab and a count per kind and "All" last."""
    return approval_inbox.inbox(db, ctx)


@router.get("/count")
def count(db: Db, ctx: Ctx) -> dict[str, int]:
    """The one number behind the menu badge, the bell and the dashboard card (the length of the inbox)."""
    return {"count": len(approval_inbox.entries(db, ctx))}


@router.get("/decision/{type_key}/{ref}")
def decision(type_key: str, ref: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    """The decision page's header: why it is with you, the facts, the flags and what you may do."""
    return approval_decision.decision(db, ctx, type_key, ref)
