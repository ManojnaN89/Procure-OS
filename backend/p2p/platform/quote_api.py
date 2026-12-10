"""Quotes and supplier selection (block 6): extending an RFQ's closing date, the buyer's choice of path A or B, the buyer's
mark on a negotiation brief, the request's own document and the mail the buyer previews before Send, and what the RFQ and
request screens show of them. Services in sourcing/closing.py, sourcing/service.py (`decide_path`, `preview_mail`) and
sourcing/notes.py."""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote as urlquote

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import recommendations
from p2p.approvals import outcome
from p2p.formulas import sender_auth
from p2p.formulas.calendar import business_now, business_today
from p2p.orders.quotes import Comparison, QuoteInput, QuoteLineInput, comparison_workbook
from p2p.orders.quotes import preview as quote_preview_figures
from p2p.platform import emails, permissions, routing, storage, timeline
from p2p.platform.permissions import PermissionDenied, reads, require
from p2p.platform.sod import user
from p2p.sourcing import (
    closing,
    negotiations,
    notes,
    quote_preview,
    quote_sheet,
    quote_sources,
    reminders,
    rfq_document,
)
from p2p.sourcing import service as sourcing
from p2p.suppliers import scoring

router = APIRouter(prefix="/api", tags=["quotes"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Sender = Annotated[routing.TenantContext, Depends(require("rfq.send"))]
Buyer = Annotated[routing.TenantContext, Depends(require("rfq.create"))]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
SourceFormat = Literal["preview", "inline", "download"]


def source_response(
    sources: list[quote_sources.QuoteSource], tenant: str, document: str | None, mode: SourceFormat
) -> Response:
    if document is None and mode == "preview":
        return JSONResponse(
            {
                "documents": [
                    {"id": source.id, "name": source.name, "has_evidence": bool(source.excerpt)} for source in sources
                ],
            }
        )
    source = next((item for item in sources if item.id == document), None)
    if source is None:
        raise HTTPException(404, "Quote source not found")
    if mode == "preview" and source.preview is not None:
        return JSONResponse({**source.preview, "download": source.stored is not None})
    if source.stored is None:
        raise HTTPException(404, "Quote source file not found")
    try:
        content = storage.get_storage().get(tenant, source.stored.key)
    except (storage.StorageError, OSError):
        raise HTTPException(404, "Quote source file not found") from None
    if mode == "preview":
        preview = quote_preview.file_preview(content, source.stored.name, source.marks or quote_preview.ReadingMarks())
        excerpt = source.excerpt
        if preview["type"] == "pdf" and not excerpt and source.marks is not None:
            excerpt = quote_preview.pdf_excerpt(content, source.marks)
        return JSONResponse({**preview, "excerpt": excerpt, "download": True})
    if mode == "inline" and not (Path(source.stored.name).suffix.lower() == ".pdf" and content.startswith(b"%PDF-")):
        raise HTTPException(415, "Inline file preview is available for PDF only")
    return Response(
        content,
        media_type="application/pdf" if mode == "inline" else "application/octet-stream",
        headers={
            "Content-Disposition": f"{'inline' if mode == 'inline' else 'attachment'}; "
            f"filename*=UTF-8''{urlquote(source.stored.name, safe='')}",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/rfqs/{no}/quotes/{quote_no}/source", dependencies=[reads("quotations")])
def quote_source(
    no: str, quote_no: str, db: Db, ctx: Ctx, document: str | None = None, mode: SourceFormat = "preview"
) -> Response:
    try:
        sources = quote_sources.for_quote(db, no, quote_no)
    except quote_sources.SourceMissing:
        raise HTTPException(404, "Quote source not found") from None
    return source_response(sources, ctx.slug, document, mode)


@router.get("/rfqs/{no}/quote-drafts/{draft_id}/source", dependencies=[reads("quotations")])
def draft_source(
    no: str, draft_id: int, db: Db, ctx: Ctx, document: str | None = None, mode: SourceFormat = "preview"
) -> Response:
    try:
        sources = quote_sources.for_draft(db, no, draft_id)
    except quote_sources.SourceMissing:
        raise HTTPException(404, "Quote source not found") from None
    return source_response(sources, ctx.slug, document, mode)


# ---- the live totals of a quote a buyer is typing (nothing is saved) ------------------------------------------------


class PreviewLine(BaseModel):
    rfq_line_no: int
    unit_price: Decimal = Field(ge=0)
    discount_pct: Decimal = Field(default=Decimal(0), ge=0, le=100)
    gst_rate: Decimal = Field(ge=0, le=100)
    qty: Decimal | None = Field(default=None, gt=0)


class PreviewQuote(BaseModel):
    supplier_code: str
    freight: Decimal = Field(default=Decimal(0), ge=0)
    packing_forwarding: Decimal = Field(default=Decimal(0), ge=0)
    insurance: Decimal = Field(default=Decimal(0), ge=0)
    one_off_charge: Decimal = Field(default=Decimal(0), ge=0)
    lines: list[PreviewLine] = Field(max_length=500)


@router.post("/rfqs/{no}/quote-preview", dependencies=[reads("quotations")])
def buyer_quote_preview(no: str, body: PreviewQuote, db: Db) -> dict[str, Any]:
    """Line totals, GST and the total of a quote while a buyer types it, with the comparison's arithmetic."""
    data = QuoteInput(
        supplier_code=body.supplier_code,
        lines=[
            QuoteLineInput(line.rfq_line_no, line.unit_price, line.gst_rate, line.discount_pct, qty=line.qty)
            for line in body.lines
        ],
        freight=body.freight,
        packing_forwarding=body.packing_forwarding,
        insurance=body.insurance,
        one_off_charge=body.one_off_charge,
    )
    return quote_preview_figures(db, no, data)


# ---- the request as the supplier gets it, and the mail before it goes (D42) ----------------------------------------


@router.get("/rfqs/{no}/document/{supplier_code}")
def rfq_supplier_document(no: str, supplier_code: str, db: Db, ctx: Sender) -> Response:
    """One supplier's copy of the request as a PDF: the bytes it was sent once it was sent, else drawn now (the Preview)."""
    try:
        data = rfq_document.document_bytes(db, no, supplier_code)
    except rfq_document.RfqDocumentError:
        raise HTTPException(404, "Not found") from None
    return Response(
        data,
        media_type=rfq_document.PDF_CONTENT_TYPE,
        headers={"Content-Disposition": f'inline; filename="{rfq_document.filename(no, supplier_code)}"'},
    )


@router.get("/rfqs/{no}/preview/{supplier_code}")
def rfq_preview(no: str, supplier_code: str, db: Db, ctx: Sender) -> dict[str, Any]:
    """What the buyer sees before confirming Send: the subject, the body and the files, as the sending will use them.
    Read only: nothing is written, nothing is mailed."""
    try:
        return sourcing.preview_mail(db, no, supplier_code).as_json()
    except sourcing.SourcingError:
        raise HTTPException(404, "Not found") from None


@router.post("/rfqs/{no}/extend")
def extend_rfq(no: str, payload: dict[str, Any], db: Db, ctx: Sender) -> dict[str, Any]:
    """Move the closing date to a later working day, with a reason; every invited supplier not declined is told."""
    try:
        new_date = date.fromisoformat(str(payload.get("due_date") or ""))
    except ValueError:
        raise HTTPException(422, "due_date is a date (YYYY-MM-DD)") from None
    try:
        return closing.extend(db, no, ctx.user_id, new_date, str(payload.get("reason") or ""), today=business_today())
    except closing.ClosingError as exc:
        db.rollback()
        raise HTTPException(exc.status, str(exc)) from None


class Invitees(BaseModel):
    suppliers: list[str] = Field(min_length=1, max_length=100)


@router.post("/rfqs/{no}/invitees")
def edit_invitees(no: str, payload: Invitees, db: Db, ctx: Sender) -> dict[str, int]:
    try:
        count = sourcing.edit_invitees(db, no, payload.suppliers, ctx.user_id, business_today())
    except sourcing.SourcingError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    return {"suppliers": count}


class AddSupplier(BaseModel):
    supplier_code: str = Field(min_length=1)


@router.post("/rfqs/{no}/add-supplier")
def add_supplier_to_rfq(no: str, payload: AddSupplier, db: Db, ctx: Sender) -> dict[str, Any]:
    """Add one active supplier to an RFQ already out; it gets the same request the others got."""
    try:
        return sourcing.add_supplier(db, no, payload.supplier_code, ctx.user_id, business_today())
    except sourcing.SourcingError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None


@router.get("/rfqs/{no}/timeline", dependencies=[reads("quotations")])
def rfq_timeline(no: str, db: Db, ctx: Ctx) -> dict[str, list[dict[str, Any]]]:
    """The Activity tab: one line for each thing that happened to the quotation request, oldest first."""
    if db.execute(text("select 1 from rfq where no = :n"), {"n": no}).first() is None:
        raise HTTPException(404, "RFQ not found")
    return {"events": timeline.rfq_timeline(db, no)}


@router.post("/rfqs/{no}/remind")
def remind_suppliers(no: str, db: Db, ctx: Sender) -> dict[str, int]:
    rfq = db.execute(text("select delivery_location from rfq where no = :n"), {"n": no}).first()
    if rfq is None:
        raise HTTPException(404, "RFQ not found")
    permissions.need(db, ctx.user_id, "rfq.send", location=rfq[0])
    now = business_now()
    result = reminders.run(db, rfq_no=no, as_of=now.date(), now=now, actor=user(ctx.user_id))
    return {"sent": len(result.sent)}


@router.post("/rfqs/{no}/resend")
def resend_rfq(no: str, db: Db, ctx: Sender) -> dict[str, Any]:
    """Send the request again, with its documents, to invited suppliers that have not replied."""
    try:
        return closing.resend(db, no, ctx.user_id, today=business_today())
    except closing.ClosingError as exc:
        db.rollback()
        raise HTTPException(exc.status, str(exc)) from None


@router.get("/rfqs/{no}/comparison.xlsx", dependencies=[reads("quotations")])
def rfq_comparison_download(no: str, db: Db, ctx: Ctx) -> Response:
    """The comparison on the RFQ page, as an Excel workbook."""
    if db.execute(text("select 1 from rfq where no = :n"), {"n": no}).first() is None:
        raise HTTPException(404, "RFQ not found")
    return Response(
        comparison_workbook(db, no, business_today()),
        media_type=quote_sheet.CONTENT_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{no}-comparison.xlsx"'},
    )


@router.post("/rfqs/{no}/counter-offers")
def send_counter_offer(no: str, payload: negotiations.CounterOffer, db: Db, ctx: Sender) -> dict[str, int]:
    try:
        number = negotiations.send(db, ctx.slug, no, payload, user(ctx.user_id), business_now())
    except negotiations.NegotiationError as exc:
        db.rollback()
        raise HTTPException(exc.status, str(exc)) from None
    emails.commit_and_send(db)
    return {"round": number, "suppliers": len(set(payload.suppliers))}


@router.post("/requests/{no}/lines/{line_no}/path")
def choose_path(no: str, line_no: int, payload: dict[str, Any], db: Db, ctx: Buyer) -> dict[str, Any]:
    """The buyer chooses path A (buy on the contract, with a reason) or B (ask for quotes) for a held line."""
    try:
        return sourcing.decide_path(
            db, ctx.slug, no, line_no, str(payload.get("path") or "").upper(), ctx.user_id,
            reason=payload.get("reason"), as_of=business_today(),
        )  # fmt: skip
    except sourcing.PathError as exc:
        db.rollback()
        raise HTTPException(exc.status, str(exc)) from None
    except sourcing.SourcingError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None


@router.post("/recommendations/{rec_id}/decide")
def decide_brief(rec_id: int, payload: dict[str, Any], db: Db, ctx: Buyer) -> dict[str, str]:
    """The buyer marks a negotiation brief used or dismissed. It never sets a price and never mails anyone."""
    rec = recommendations.get(db, rec_id, lock=True)
    if rec is None:
        raise HTTPException(404, "Not found")
    if rec["kind"] != "negotiation_brief":
        raise HTTPException(409, "only a negotiation brief is marked used or dismissed here")
    used = payload.get("used")
    if not isinstance(used, bool):
        raise HTTPException(422, "used is true or false")
    try:
        recommendations.decide(db, rec_id, ctx.user_id, accepted=used, note=payload.get("note") or None)
    except recommendations.RecommendationError as exc:
        db.rollback()
        raise HTTPException(exc.status, str(exc)) from None
    except PermissionDenied as exc:
        db.rollback()
        raise HTTPException(403, str(exc)) from None
    db.commit()
    return {"status": "accepted" if used else "rejected"}


# ---- for the screens ------------------------------------------------------------------------------------------------


def path_json(db: Session, rec_id: int | None) -> dict[str, Any] | None:
    rec = recommendations.get(db, int(rec_id)) if rec_id else None
    if rec is None:
        return None
    return {
        k: v for k, v in (notes.as_json(rec) or {}).items() if k in ("id", "status", "summary", "ai_note", "figures")
    }


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _scores(db: Session, today: date, codes: list[str]) -> dict[str, str]:
    """The supplier score (0 to 100, from our own orders) of each supplier a buyer may add, where there is one."""
    if not codes:
        return {}
    scores = scoring.score_all(db, today)
    return {code: str(scores[code].total) for code in codes if code in scores}


def rfq_extras(db: Session, rfq: dict[str, Any], ctx: routing.TenantContext, comparison: Comparison) -> dict[str, Any]:
    """What block 6 adds to the RFQ page: whether it has closed, how each quote came, the records, the open case."""
    no = str(rfq["no"])
    today = business_today()
    can_send = permissions.can(db, ctx.user_id, "rfq.send", location=rfq["delivery_location"])
    owner_id = rfq["confirmed_by"] or closing.buyer_of(db, ctx.slug, no)
    owner = db.execute(text("select display_name from user_profile where user_id = :u"), {"u": owner_id}).scalar()
    quotes = [
        {
            "quote_no": q["no"], "supplier_code": q["supplier_code"], "revision": q["revision"],
            "channel": q["channel"], "sender_address": q["sender_address"], "sender_auth": q["sender_auth"],
            "received_on": _iso(q["received_on"]), "received_at": _iso(q["received_at"]),
            "valid_until": _iso(q["valid_until"]),
            "entered_by_name": q["entered_by_name"],
            "sender_warning": sender_auth.warning(q["sender_auth"]) if q["channel"] == "email" else None,
        }
        for q in db.execute(
            text(
                "select q.*, (select p.display_name from user_profile p where p.user_id::text = q.entered_by) "
                "as entered_by_name from quote q where q.rfq_no = :n "
                "order by q.supplier_code, q.revision"
            ),
            {"n": no},
        ).mappings()
    ]  # fmt: skip
    task = db.execute(
        text(
            "select id, title, status, payload from task where kind = :k and payload->>'rfq_no' = :n "
            "order by id desc limit 1"
        ),
        {"k": closing.NO_RESPONSE, "n": no},
    ).mappings().first()  # fmt: skip
    sent = rfq["status"] == "sent"
    # the same tests as `sourcing.add_supplier` and `closing.resend`
    can_add = can_send and sent and rfq["confirmed_at"] is not None and rfq["due_date"] >= today
    can_edit = can_send and rfq["status"] == "draft" and rfq["confirmed_at"] is None
    addable = sourcing.addable_suppliers(db, no, today) if can_add else []
    options = sourcing.invitation_options(db, rfq, today) if can_send else []
    return {
        "closed": rfq["due_date"] < today,
        "request_approval": outcome.of_request(db, rfq["request_no"]),
        "owner_name": owner,
        "delivery_terms": rfq["delivery_terms"],
        "payment_terms": rfq["payment_terms_proposed"],
        "can_edit_invitees": can_edit,
        "can_remind": can_send and rfq["status"] == "sent" and rfq["due_date"] >= today,
        "can_add_supplier": can_add,
        "addable_suppliers": addable,
        "left_out_suppliers": sourcing.left_out_suppliers(db, no, today) if can_add or can_edit else [],
        "supplier_scores": _scores(db, today, [s["code"] for s in addable] + [i.code for i in options]),
        "can_resend": can_send and sent and rfq["due_date"] >= today and bool(closing.not_replied(db, no)),
        "can_cancel": permissions.can(db, ctx.user_id, "rfq.create", location=rfq["delivery_location"])
        and rfq["status"] in ("draft", "sent")
        and not sourcing.has_live_award(db, no),
        "invitation_options": [
            {"code": invite.code, "name": invite.name, "history": invite.history} for invite in options
        ],
        "negotiation": negotiations.summary(db, comparison, rfq["status"], today, can_send=can_send),
        "quotes": quotes,
        "recommendations": notes.for_rfq(db, no),
        "no_response_task": {
            "id": task["id"],
            "title": task["title"],
            "status": task["status"],
            **(task["payload"] or {}),
        }
        if task
        else None,
    }
