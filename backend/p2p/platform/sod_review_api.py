"""The Manager's monthly segregation review: read the month's list and mark it reviewed (`sod.review`)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from p2p.platform import routing, sod_review
from p2p.platform.permissions import require

router = APIRouter(prefix="/api", tags=["sod-review"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Reviewer = Annotated[routing.TenantContext, Depends(require(sod_review.PERMISSION))]


class ReviewedIn(BaseModel):
    note: str | None = None


@router.get("/sod-review")
def get_review(db: Db, ctx: Reviewer, month: Annotated[str, Query(pattern=r"^\d{4}-\d{2}$")]) -> dict[str, Any]:
    try:
        return sod_review.review(db, month)
    except sod_review.ReviewError as exc:
        raise HTTPException(exc.status, str(exc)) from None


@router.post("/sod-review/{month}/reviewed")
def mark_reviewed(month: str, db: Db, ctx: Reviewer, body: ReviewedIn | None = None) -> dict[str, Any]:
    try:
        return sod_review.mark_reviewed(db, month, ctx.user_id, body.note if body else None)
    except sod_review.ReviewError as exc:
        db.rollback()
        raise HTTPException(exc.status, str(exc)) from None
