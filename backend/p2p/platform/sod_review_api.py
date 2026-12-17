"""The monthly review: read the month's list and mark it reviewed. The main list needs `sod.review` (the Manager; in a
company with no Manager, whoever the company gives it to); the Manager's own exceptions need `sod.review_manager` (the
Admin)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.platform import permissions, routing, sod_review
from p2p.platform.permissions import require_any

router = APIRouter(prefix="/api", tags=["sod-review"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Reviewer = Annotated[routing.TenantContext, Depends(require_any(*sod_review.SCOPES.values()))]
Scope = Annotated[str, Query(pattern=r"^(reviewers|manager)$")]


class ReviewedIn(BaseModel):
    note: str | None = None
    scope: str = "reviewers"


def _allowed(db: Session, ctx: routing.TenantContext, scope: str) -> None:
    if scope not in sod_review.SCOPES:
        raise HTTPException(422, "the scope is reviewers or manager")
    permissions.need(db, ctx.user_id, sod_review.SCOPES[scope])


@router.get("/sod-review")
def get_review(
    db: Db,
    ctx: Reviewer,
    month: Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}$")] = None,
    scope: Scope = "reviewers",
) -> dict[str, Any]:
    """The month's list; with no month, the one the page opens on (`sod_review.default_month`)."""
    _allowed(db, ctx, scope)
    try:
        return sod_review.review(db, month or sod_review.default_month(db, scope, business_today()), scope)
    except sod_review.ReviewError as exc:
        raise HTTPException(exc.status, str(exc)) from None


@router.post("/sod-review/{month}/reviewed")
def mark_reviewed(month: str, db: Db, ctx: Reviewer, body: ReviewedIn | None = None) -> dict[str, Any]:
    scope = body.scope if body else "reviewers"
    _allowed(db, ctx, scope)
    try:
        return sod_review.mark_reviewed(db, month, ctx.user_id, body.note if body else None, scope)
    except sod_review.ReviewError as exc:
        db.rollback()
        raise HTTPException(exc.status, str(exc)) from None
