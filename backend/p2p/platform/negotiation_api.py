"""The Negotiation tab of an RFQ: the price map, the Draft negotiation panel, Send, and the Manager's approval of the plan.
Services in sourcing/negotiation_map.py (reading), sourcing/negotiation_ask.py (drafting, sending); the round, the mail and
the supplier's answer are sourcing/negotiations.py."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_now, business_today
from p2p.orders import quotes, touchless
from p2p.platform import emails, permissions, proposals, routing
from p2p.platform.permissions import PermissionDenied, reads, require
from p2p.platform.sod import user
from p2p.sourcing import negotiation_ask as ask
from p2p.sourcing import negotiation_map, negotiation_review, negotiations
from p2p.sourcing import negotiation_walk_away as walk_away

router = APIRouter(prefix="/api", tags=["negotiation"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Sender = Annotated[routing.TenantContext, Depends(require("rfq.send"))]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]


def _rfq(db: Session, no: str) -> dict[str, Any]:
    row = db.execute(text("select no, status, delivery_location from rfq where no = :n"), {"n": no}).mappings().first()
    if row is None:
        raise HTTPException(404, "RFQ not found")
    return dict(row)


def _fail(db: Session, exc: ask.AskError) -> HTTPException:
    db.rollback()
    return HTTPException(exc.status, str(exc))


@router.get("/rfqs/{no}/negotiation", dependencies=[reads("quotations")])
def negotiation(no: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    rfq = _rfq(db, no)
    today = business_today()
    can_send = permissions.can(db, ctx.user_id, "rfq.send", location=rfq["delivery_location"])
    data = negotiation_map.build(db, no, today, can_send=can_send)
    data["can_change"] = walk_away.may_change(db, no, ctx.user_id)
    top = touchless.buyer_tier_top(db, today)  # above it an order goes up a tier: the award plan says who approves
    data["approval_limit"] = None if top is None else str(top)
    for item in data["items"]:
        item["approval"] = None
        if item["plan"] and item["open"] and item["suggested"]:
            state = ask.approval_state(db, no, item, today)
            if state["state"] == "pending" and state["proposal_id"]:
                payload = db.execute(
                    text("select payload from proposal where id = :i"), {"i": state["proposal_id"]}
                ).scalar()
                state["can_approve"] = ask.may_approve(db, dict(payload or {}), ctx.user_id)
            item["approval"] = state
    return data


@router.post("/rfqs/{no}/negotiation/draft")
def draft(no: str, payload: ask.AskRequest, db: Db, ctx: Sender) -> dict[str, Any]:
    _rfq(db, no)
    try:
        return ask.panel(db, no, payload, ctx.user_id, business_today())
    except ask.AskError as exc:
        raise _fail(db, exc) from None


@router.post("/rfqs/{no}/negotiation/send")
def send(no: str, payload: ask.AskSend, db: Db, ctx: Sender) -> dict[str, Any]:
    _rfq(db, no)
    try:
        done = ask.send(db, ctx.slug, no, payload, user(ctx.user_id), business_now())
    except ask.AskError as exc:
        raise _fail(db, exc) from None
    emails.commit_and_send(db)
    return done


@router.post("/rfqs/{no}/negotiation/offers/{offer_id}/late-reply")
def late_reply(no: str, offer_id: int, payload: negotiations.LateReply, db: Db, ctx: Sender) -> dict[str, Any]:
    """The buyer records a supplier's reply that came after the deadline (by email or phone), until the RFQ is awarded."""
    _rfq(db, no)
    try:
        entry = negotiations.BuyerEntry(payload.how, payload.note.strip())
        quote_no = negotiations.record_late(db, no, offer_id, payload, entry, user(ctx.user_id), business_now())
    except negotiations.NegotiationError as exc:
        db.rollback()
        raise HTTPException(exc.status, str(exc)) from None
    except quotes.QuoteInputError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from None
    except quotes.QuoteError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    db.commit()
    if quote_no:
        quotes.after_portal_quote(db, no)
    return {"quote_no": quote_no, "response": payload.action}


class TermsDecision(BaseModel):
    decision: Literal["accept", "reject"]
    note: str = Field(default="", max_length=500)


@router.post("/rfqs/{no}/negotiation/offers/{offer_id}/terms")
def decide_terms(no: str, offer_id: int, payload: TermsDecision, db: Db, ctx: Sender) -> dict[str, Any]:
    """The buyer accepts or rejects the delivery or payment terms a supplier changed in its revise."""
    _rfq(db, no)
    try:
        quote_no = negotiation_review.decide(
            db, no, offer_id, payload.decision, payload.note.strip(), user(ctx.user_id), business_now()
        )
    except negotiations.NegotiationError as exc:
        db.rollback()
        raise HTTPException(exc.status, str(exc)) from None
    except quotes.QuoteInputError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from None
    except quotes.QuoteError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    emails.commit_and_send(db)  # the decision and the supplier's mail together
    if quote_no:
        quotes.after_portal_quote(db, no)
    return {"quote_no": quote_no, "decision": payload.decision}


@router.post("/rfqs/{no}/negotiation/walk-away")
def change_walk_away(no: str, payload: walk_away.ChangeRequest, db: Db, ctx: Ctx) -> dict[str, Any]:
    """The buyer changes an item's walk-away, with a reason (from the target to the request's estimate)."""
    _rfq(db, no)
    try:
        done = walk_away.change(db, no, payload, user(ctx.user_id), business_today())
    except ask.AskError as exc:
        raise _fail(db, exc) from None
    db.commit()
    return done


@router.post("/rfqs/{no}/negotiation/approval")
def ask_for_approval(no: str, payload: ask.AskRequest, db: Db, ctx: Sender) -> dict[str, Any]:
    _rfq(db, no)
    try:
        return ask.ask_approval(db, ctx.slug, no, payload, user(ctx.user_id), business_today())
    except ask.AskError as exc:
        raise _fail(db, exc) from None


@router.post("/rfqs/{no}/negotiation/approval/{proposal_id}/approve")
def approve_plan(no: str, proposal_id: int, db: Db, ctx: Ctx) -> dict[str, Any]:
    row = db.execute(
        text("select payload->>'rfq_no' from proposal where id = :i and action = :a"),
        {"i": proposal_id, "a": ask.ACTION},
    ).first()
    if row is None or row[0] != no:
        raise HTTPException(404, "No such plan to approve")
    try:
        proposals.approve(db, proposal_id, ctx.user_id)
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc)) from None
    except proposals.ProposalError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    return {"approved": True}
