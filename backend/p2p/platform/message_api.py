"""The supplier email thread of an order or a quotation request, and the reply a person sends into it
(`platform/doc_messages.py`). Reading and replying need the permission to send that document."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import doc_messages, permissions, routing
from p2p.platform.permissions import require
from p2p.platform.sod import user as user_actor

router = APIRouter(prefix="/api", tags=["supplier messages"])
Db = Annotated[Session, Depends(routing.tenant_session)]
OrderSender = Annotated[routing.TenantContext, Depends(require("po.send"))]
RfqSender = Annotated[routing.TenantContext, Depends(require("rfq.send"))]


class Reply(BaseModel):
    body: Annotated[str, Field(max_length=6000)]
    supplier: str | None = None


PLACE = {"po": "ship_to_location", "rfq": "delivery_location"}  # the column that says where the document is for


def _need(db: Session, ctx: routing.TenantContext, doc_type: str, ref: str) -> None:
    """The document exists and the person may send it from the place it is for (as the reminder routes check)."""
    doc = doc_messages.doc_of(doc_type)
    place = db.execute(text(f"select {PLACE[doc_type]} from {doc.table} where no = :n"), {"n": ref}).first()  # noqa: S608 - allowlisted names
    if place is None:
        raise HTTPException(404, "Not found")
    permissions.need(db, ctx.user_id, doc.permission, location=place[0])


def _read(db: Session, ctx: routing.TenantContext, doc_type: str, ref: str) -> dict[str, Any]:
    _need(db, ctx, doc_type, ref)
    try:
        return doc_messages.thread(db, doc_type, ref)
    except doc_messages.MessageError as exc:
        raise HTTPException(exc.status, str(exc)) from None


def _reply(db: Session, ctx: routing.TenantContext, doc_type: str, ref: str, reply: Reply) -> dict[str, Any]:
    _need(db, ctx, doc_type, ref)
    try:
        return doc_messages.send_reply(db, user_actor(ctx.user_id), doc_type, ref, reply.supplier, reply.body)
    except doc_messages.MessageError as exc:
        raise HTTPException(exc.status, str(exc)) from None


@router.get("/purchase-orders/{no}/messages")
def order_messages(no: str, db: Db, ctx: OrderSender) -> dict[str, Any]:
    return _read(db, ctx, "po", no)


@router.post("/purchase-orders/{no}/messages", status_code=201)
def reply_on_order(no: str, reply: Reply, db: Db, ctx: OrderSender) -> dict[str, Any]:
    return _reply(db, ctx, "po", no, reply)


@router.get("/rfqs/{no}/messages")
def rfq_thread(no: str, db: Db, ctx: RfqSender) -> dict[str, Any]:
    return _read(db, ctx, "rfq", no)


@router.post("/rfqs/{no}/messages", status_code=201)
def reply_on_rfq(no: str, reply: Reply, db: Db, ctx: RfqSender) -> dict[str, Any]:
    return _reply(db, ctx, "rfq", no, reply)
