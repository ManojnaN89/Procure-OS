"""Personal email inbox available to every signed-in staff member."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from p2p.platform import email_inbox, routing
from p2p.platform.sod import user

router = APIRouter(prefix="/api/emails", tags=["emails"])
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
Db = Annotated[Session, Depends(routing.tenant_session)]
Before = Annotated[int | None, Query(gt=0)]
Limit = Annotated[int, Query(ge=1, le=100)]


class Search(BaseModel):
    q: str = Field(max_length=200)
    before_id: int | None = Field(default=None, gt=0)


def _reader(ctx: routing.TenantContext) -> email_inbox.Reader:
    return email_inbox.Reader("staff", ctx.user_id, user(ctx.user_id))


@router.get("")
def emails(ctx: Ctx, db: Db, before_id: Before = None, limit: Limit = 30) -> dict[str, Any]:
    return email_inbox.listing(db, _reader(ctx), "", before_id, limit)


@router.post("/search")
def search(body: Search, ctx: Ctx, db: Db, limit: Limit = 30) -> dict[str, Any]:
    return email_inbox.listing(db, _reader(ctx), body.q, body.before_id, limit)


@router.get("/{email_id}")
def email(email_id: int, ctx: Ctx, db: Db) -> dict[str, Any]:
    return email_inbox.detail(db, _reader(ctx), email_id)


@router.post("/{email_id}/read", status_code=204)
def read(email_id: int, ctx: Ctx, db: Db) -> Response:
    email_inbox.mark_read(db, _reader(ctx), email_id)
    return Response(status_code=204)


@router.get("/{email_id}/attachments/{file_id}")
def attachment(email_id: int, file_id: int, ctx: Ctx, db: Db, preview: bool = False) -> Response:
    return email_inbox.attachment(db, _reader(ctx), ctx.slug, email_id, file_id, preview=preview)
