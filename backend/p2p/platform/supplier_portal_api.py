"""Supplier portal and internal supplier review APIs."""

from collections.abc import Callable, Coroutine
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, PositiveInt, ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile

from p2p.erp import ownership
from p2p.formulas.calendar import IST, business_now
from p2p.formulas.comparison import allocate, landed_cost
from p2p.formulas.fy import financial_year
from p2p.formulas.money import round_money
from p2p.formulas.words import charge_words, delivery_terms_words
from p2p.invoices import runs, tolerances
from p2p.masters import suppliers
from p2p.orders import confirmation, dispatch, dispatch_notes, document, quotes, supplier_links
from p2p.platform import (
    crypto,
    email_inbox,
    files,
    input_policy,
    notifications,
    otp,
    permissions,
    quote_api,
    ratelimit,
    routing,
    signing,
)
from p2p.platform.email_inbox_api import Before, Search
from p2p.platform.link_pages import Refused as LinkRefused
from p2p.platform.link_pages import bad_link, guard
from p2p.platform.sod import user
from p2p.platform.supplier_portal_auth import (
    Issued,
    OrderSession,
    PolicyVersion,
    PortalContext,
    PortalError,
    PortalSession,
    authenticate,
    count_upload,
    issue_code,
    logout,
    order_link_code,
    policy_for,
    verify_code,
)
from p2p.sourcing import negotiations, quote_sheet, quote_sources, rfq_document
from p2p.suppliers import (
    portal,
    portal_dashboard,
    portal_decline,
    portal_details,
    portal_invoices,
    portal_quotes,
    portal_work,
    scoring,
)

NO_STORE = {"Cache-Control": "no-store"}


class PortalRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        route = super().get_route_handler()

        async def respond(request: Request) -> Response:
            try:
                response = await route(request)
            except PortalError as exc:
                headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else {}
                response = JSONResponse({"detail": str(exc), "code": exc.code}, exc.status, headers=headers)
            except (RequestValidationError, ValidationError, ValueError):
                response = JSONResponse({"detail": "Invalid request fields", "code": "invalid_input"}, 422)
            except permissions.Refused as exc:
                response = JSONResponse({"detail": exc.detail, "code": "forbidden"}, 403)
            except HTTPException as exc:
                response = JSONResponse(
                    {"detail": exc.detail, "code": "request_refused"}, exc.status_code, headers=exc.headers
                )
            except suppliers.SupplierError as exc:
                response = JSONResponse({"detail": str(exc), "code": "invalid_input"}, 422)
            response.headers.update(NO_STORE)
            return response

        return respond


router = APIRouter(prefix="/api", tags=["supplier portal"], route_class=PortalRoute)
external = APIRouter(prefix="/supplier-portal", route_class=PortalRoute)
Ctx = Annotated[PortalContext, Depends(authenticate)]
Db = Annotated[Session, Depends(routing.tenant_session)]
Admin = Annotated[routing.TenantContext, Depends(permissions.require("admin.settings"))]
Finance = Annotated[routing.TenantContext, Depends(permissions.require("supplier.verify_bank"))]
Buyer = Annotated[routing.TenantContext, Depends(permissions.require("supplier.propose"))]
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=200)]
After = Annotated[int, Query(ge=0)]


class Credentials(BaseModel):
    company: str | None = Field(default=None, min_length=1, max_length=100)
    supplier_code: str | None = Field(default=None, min_length=1, max_length=100)
    email: str = Field(min_length=1, max_length=320)


class Verify(Credentials):
    code: str = Field(max_length=128)


class OrderLinkCode(BaseModel):
    token: str = Field(min_length=1, max_length=2000)
    view: bool = False


class OrderLinkVerify(OrderLinkCode):
    code: str = Field(min_length=1, max_length=32)


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


@external.post("/auth/code", status_code=202)
def send_code(body: Credentials, request: Request) -> Issued:
    return issue_code(body.company, body.supplier_code, body.email, ip=_ip(request), now=business_now())


@external.post("/auth/verify")
def confirm_code(body: Verify, request: Request) -> PortalSession:
    return verify_code(body.company, body.supplier_code, body.email, body.code, ip=_ip(request), now=business_now())


def _order_link_code(body: OrderLinkCode, request: Request, code: str | None) -> str | OrderSession:
    try:
        key = guard(request, "supplier-link")
        try:
            link = supplier_links.read(body.token)
        except supplier_links.LinkError as exc:
            raise bad_link(key, str(exc)) from None
        return order_link_code(link, _ip(request), code, view=body.view)
    except LinkRefused as exc:
        raise PortalError(exc.status, "order_link_refused", exc.message) from None
    except supplier_links.LinkError as exc:
        raise PortalError(409, "order_link_refused", str(exc)) from None


@external.post("/auth/order-link/code", status_code=202)
def send_order_link_code(body: OrderLinkCode, request: Request) -> dict[str, str]:
    masked = _order_link_code(body, request, None)
    assert isinstance(masked, str)
    return {"sent_to": masked}


@external.post("/auth/order-link/verify")
def verify_order_link_code(body: OrderLinkVerify, request: Request) -> OrderSession:
    result = _order_link_code(body, request, body.code)
    assert isinstance(result, OrderSession)
    return result


@external.post("/auth/logout", status_code=204)
def end_session(ctx: Ctx, key: Key) -> Response:
    if not key.strip():
        raise portal.invalid("An Idempotency-Key is required")
    logout(ctx, business_now())
    return Response(status_code=204)


@external.get("/dashboard")
def dashboard(ctx: Ctx) -> dict[str, Any]:
    now = business_now()
    result = portal_dashboard.summary(ctx, now)
    day = now.astimezone(IST).date()
    score = scoring.score_supplier(ctx.db, ctx.supplier, day)
    history = score.history
    result["score"] = (
        {
            "out_of_five": str(round_money(score.total / 20)),
            "on_time_pct": score.numbers()["on_time_pct"],
            "deliveries": history.receipts,
            "accepted_pct": (
                str(round_money(100 * history.accepted_shares / history.receipt_lines))
                if history.receipt_lines
                else None
            ),
        }
        if history.receipt_lines or history.receipts or history.acks or score.price_items
        else None
    )
    offers = ctx.db.execute(
        text("""
            select distinct on (c.rfq_no) c.rfq_no, c.id, c.reply_by
            from rfq_counter_offer c join rfq r on r.no = c.rfq_no
            where c.supplier_code = :s and c.response is null and c.reply_by >= :d and r.status = 'sent'
              and not exists (select 1 from rfq_counter_offer later where later.rfq_no = c.rfq_no and later.round > c.round)
            order by c.rfq_no, c.round desc
        """),
        {"s": ctx.supplier, "d": day},
    ).mappings()
    featured = min(offers, key=lambda offer: (offer["reply_by"], offer["id"]), default=None)
    result["counter_offer_rfq"] = featured["rfq_no"] if featured else None
    return result


@external.get("/dashboard/{section}")
def dashboard_list(section: str, ctx: Ctx, after_id: After = 0, limit: int | None = None) -> dict[str, Any]:
    return portal_dashboard.work_list(ctx, section, after_id, limit, business_now())


@external.get("/work")
def work(ctx: Ctx) -> dict[str, Any]:
    """What waits for the supplier: one list that the menu badges, the dashboard and the bell are all counted from."""
    rfq_rows = portal_work.every_page(ctx, lambda after, size: rfqs(ctx, after, size))
    order_rows = portal_work.every_page(ctx, lambda after, size: orders(ctx, after, size))
    invoice_rows = portal_work.every_page(ctx, lambda after, size: _payments_page(ctx, after, size))
    return {
        **portal_work.build(
            rfqs=rfq_rows,
            orders=order_rows,
            invoices=invoice_rows,
            unread=portal_work.unread_messages(ctx),
        ),
        "buyers": portal_work.buyers(rfq_rows, order_rows),
    }


def _message_reader(ctx: PortalContext) -> email_inbox.Reader:
    return email_inbox.Reader("supplier", ctx.user_id, ctx.actor, ctx.supplier, ctx.contact_id, ctx.email)


@external.get("/messages")
def messages(ctx: Ctx, before_id: Before = None) -> dict[str, Any]:
    return portal_work.messages(ctx, before_id, ctx.policy.page_default)


@external.post("/messages/search")
def search_messages(body: Search, ctx: Ctx) -> dict[str, Any]:
    return portal_work.messages(ctx, body.before_id, ctx.policy.page_default, body.q)


@external.get("/messages/{email_id}")
def message(email_id: int, ctx: Ctx) -> dict[str, Any]:
    detail = email_inbox.detail(ctx.db, _message_reader(ctx), email_id)
    return {**detail, "from_name": portal_work.sender_name(ctx, email_id)}


@external.get("/messages/{email_id}/thread")
def message_thread(email_id: int, ctx: Ctx) -> list[dict[str, Any]]:
    reader = _message_reader(ctx)
    selected = email_inbox.detail(ctx.db, reader, email_id)
    if selected["linked_type"] not in {"po", "rfq"} or not selected["linked_id"]:
        return []
    siblings = ctx.db.execute(
        text("""
            select e.id from email_message e
            where e.linked_type = :kind and e.linked_id = :ref and e.id <> :id
              and e.direction = 'out' and e.status = 'sent' and e.inbox_body is not null and not e.inbox_is_code
              and exists (select 1 from email_inbox_recipient r where r.email_id = e.id and r.supplier_code = :s)
            order by e.sent_at desc, e.id desc limit 20
        """),
        {"kind": selected["linked_type"], "ref": selected["linked_id"], "id": email_id, "s": ctx.supplier},
    ).scalars()
    thread = []
    for sibling in siblings:
        mail = email_inbox.detail(ctx.db, reader, sibling)
        thread.append({key: mail[key] for key in ("id", "subject", "from_addr", "sent_at", "body_text")})
    return thread


@external.post("/messages/{email_id}/read", status_code=204)
def read_message(email_id: int, ctx: Ctx) -> Response:
    email_inbox.mark_read(ctx.db, _message_reader(ctx), email_id)
    return Response(status_code=204)


@external.get("/messages/{email_id}/attachments/{file_id}")
def message_attachment(email_id: int, file_id: int, ctx: Ctx, preview: bool = False) -> Response:
    return email_inbox.attachment(ctx.db, _message_reader(ctx), ctx.tenant, email_id, file_id, preview=preview)


@external.get("/rfqs")
def rfqs(ctx: Ctx, after_id: After = 0, limit: int | None = None) -> dict[str, Any]:
    now = business_now()
    result = portal.rfqs(ctx, after_id, limit, now)
    portal_work.enrich_rfqs(ctx, result["items"], now.astimezone(IST).date())
    return result


@external.get("/rfqs/{no}")
def rfq(no: str, ctx: Ctx) -> dict[str, Any]:
    now = business_now()
    detail = portal.rfq(ctx, no, now)
    on = now.astimezone(IST).date()
    offers = negotiations.history(ctx.db, no, on, supplier=ctx.supplier)
    quote_draft = portal_quotes.for_rfq(ctx, no)
    if quote_draft and quote_draft["quote_id"]:
        quote_draft["submitted_at"] = ctx.db.execute(
            text("select received_at from quote where no = :n and rfq_no = :r and supplier_code = :s"),
            {"n": quote_draft["quote_id"], "r": no, "s": ctx.supplier},
        ).scalar()
    if not (quote_draft and quote_draft["status"] == "submitted"):
        quote_draft = portal_work.own_quote(ctx, no) or quote_draft  # also a quote the buyer entered from an email
    if quote_draft and quote_draft["status"] == "submitted":
        quote_draft["figures"] = _sent_figures(quote_draft)
    result = {
        **detail,
        "quote": quote_draft,
        "counter_offers": offers,
        "business_date": on.isoformat(),
        "gst_rates": [str(rate) for rate in input_policy.gst_rates(ctx.db, on)],
        "can_revise_quote": detail["status"] == "open"
        and not quotes.revision_requires_counter_offer(ctx.db, no, ctx.supplier, on, detail["terms"]["quote_by"]),
        "quote_upload_limit_bytes": ctx.policy.max_upload_bytes,
    }
    portal_work.enrich_rfqs(ctx, [result], on)
    return result


@external.get("/rfqs/{no}/quote-form")
def quote_form(no: str, ctx: Ctx) -> Response:
    now = business_now()
    invitation = dict(portal.rfq_row(ctx, no))
    data = quote_sheet.build(
        invitation,
        rfq_document.lines(ctx.db, no, now.astimezone(IST).date(), ctx.supplier),
        notifications.company_name(ctx.db),
        {"code": ctx.supplier},
    )
    return Response(data, media_type=quote_sheet.CONTENT_TYPE)


@external.get("/rfqs/{no}/pdf")
def rfq_pdf(no: str, ctx: Ctx) -> Response:
    portal.rfq_row(ctx, no)
    return Response(rfq_document.document_bytes(ctx.db, no, ctx.supplier), media_type="application/pdf")


@external.get("/counter-offer/{token}", response_class=RedirectResponse)
def open_counter_offer(token: str) -> RedirectResponse:
    try:
        company, supplier, no, _, expiry = negotiations.LINK.read(token)
        if date.fromisoformat(expiry) < business_now().date():
            raise HTTPException(410, "This counter-offer link has expired.")
    except (signing.SignatureError, ValueError, TypeError):
        raise HTTPException(404, "Counter-offer not found.") from None
    hints = urlencode({"company": company, "supplier": supplier})
    return RedirectResponse(f"/portal.html?{hints}#/rfqs/{quote(no, safe='')}", status_code=303)


@external.post("/rfqs/{no}/viewed", status_code=204)
def view_rfq(no: str, ctx: Ctx) -> Response:
    portal.rfq_row(ctx, no)
    negotiations.mark_viewed(ctx.db, no, ctx.supplier, ctx.actor, business_now())
    ctx.db.commit()
    return Response(status_code=204)


@external.post("/rfqs/{no}/counter-offers/{offer_id}/respond")
def respond_to_counter_offer(
    no: str,
    offer_id: int,
    body: negotiations.Answer,
    ctx: Ctx,
    key: Key,
) -> dict[str, Any]:
    portal.rfq_row(ctx, no)

    def respond() -> dict[str, Any]:
        try:
            quote_no = negotiations.respond(
                ctx.db,
                no,
                ctx.supplier,
                offer_id,
                body,
                ctx.actor,
                business_now(),
                address=ctx.email,
                contact=ctx.contact_id,
            )
        except negotiations.NegotiationError as exc:
            raise HTTPException(exc.status, str(exc)) from None
        except quotes.QuoteInputError as exc:
            raise HTTPException(422, str(exc)) from None
        except quotes.QuoteError as exc:
            raise HTTPException(409, str(exc)) from None
        return {"quote_no": quote_no, "response": body.action}

    result = portal.replay(
        ctx.db,
        ctx.actor,
        f"counter-offer/{no}/{offer_id}",
        key,
        body.model_dump(mode="json"),
        respond,
    )
    if result["quote_no"]:
        quotes.after_portal_quote(ctx.db, no)
    return result


@external.get("/rfqs/{no}/quotes/{quote_no}/source")
def quote_source(
    no: str, quote_no: str, ctx: Ctx, document: str | None = None, mode: quote_api.SourceFormat = "preview"
) -> Response:
    portal.rfq_row(ctx, no)
    try:
        sources = quote_sources.for_supplier(ctx.db, no, quote_no, ctx.supplier)
    except quote_sources.SourceMissing:
        raise portal.missing() from None
    return quote_api.source_response(sources, ctx.tenant, document, mode)


class Revision(BaseModel):
    revision: PositiveInt


class Decline(Revision):
    reason: str = Field(min_length=1, max_length=500)


@external.post("/rfqs/{no}/decline")
def decline_rfq(no: str, body: Decline, ctx: Ctx, key: Key) -> dict[str, Any]:
    return portal_decline.decline_rfq(ctx, no, reason=body.reason, revision=body.revision, key=key, now=business_now())


class QuoteEdit(Revision, portal_quotes.QuoteTerms):
    lines: list[portal_quotes.Line]


class NewQuote(portal_quotes.QuoteTerms):
    rfq_revision: PositiveInt
    lines: list[portal_quotes.Line]


@external.post("/rfqs/{no}/quote-preview")
def quote_preview(no: str, body: NewQuote, ctx: Ctx) -> dict[str, Any]:
    """Price complete offer lines for display using the quote submission's paisa rounding."""
    now = business_now()
    portal.require_open(portal.rfq_row(ctx, no), body.rfq_revision, now)
    portal_quotes.validate_offer(ctx, no, body.lines, now.astimezone(IST).date(), body.model_dump())
    complete = [
        line
        for line in body.lines
        if line.qty is not None
        and line.unit_price is not None
        and line.gst_rate is not None
        and line.currency is not None
        and line.price_includes_gst is not None
    ]
    if not complete:
        return {"lines": [], "taxable": None, "gst": None, "total": None}
    offered = portal_quotes._canonical(complete, now.astimezone(IST).date())
    return _figures(offered, body.freight_included, body.freight)


def _sent_figures(sent: dict[str, Any]) -> dict[str, Any] | None:
    """The totals of a quote already sent, priced the same way as when it was entered."""
    if any(Decimal(line.get("discount_pct") or 0) for line in sent["lines"]):
        return None
    try:
        offered = []
        for line in sent["lines"]:
            if line.get("qty") is None or line.get("gst_rate") is None:
                continue
            rate, price = Decimal(line["gst_rate"]), Decimal(line["unit_price"])
            if line.get("price_includes_gst"):
                price = round_money(price / (1 + rate / 100))
            offered.append(quotes.QuoteLineInput(line["line_no"], price, gst_rate=rate, qty=Decimal(line["qty"])))
        freight = sent.get("freight")
        return _figures(offered, sent.get("freight_included"), Decimal(str(freight)) if freight is not None else None)
    except (ArithmeticError, ValueError):
        return None


def _figures(offered: list[Any], freight_included: bool | None, freight: Decimal | None) -> dict[str, Any]:
    """The line amounts, tax and total of an offer, as the quote itself will carry them."""
    lines = []
    bases = []
    for line in offered:
        assert line.qty is not None
        base = round_money(line.qty * line.unit_price)
        bases.append(base)
        lines.append({"line_no": line.rfq_line_no, "amount": str(base)})
    charge = freight if freight_included is False and freight is not None else Decimal(0)
    parts = [
        landed_cost(base, share, line.gst_rate)
        for line, base, share in zip(offered, bases, allocate(charge, bases), strict=True)
    ]
    taxable = sum(bases, Decimal(0))
    gst = sum((part.tax for part in parts), Decimal(0))
    subtotal = taxable + sum((part.charges for part in parts), Decimal(0))
    return {
        "lines": lines,
        "taxable": str(taxable),
        "gst": str(gst),
        "total": str(subtotal + gst),
        "subtotal_with_freight": str(subtotal),
        "total_with_freight": str(subtotal + gst),
    }


class FileQuote(portal_quotes.QuoteTerms):
    rfq_revision: PositiveInt


async def _upload(form: FormData, maximum: int) -> tuple[str, bytes]:
    file = form.get("file")
    if not isinstance(file, UploadFile):
        raise portal.invalid("A file is required")
    data = await file.read(maximum + 1)
    if len(data) > maximum:
        raise PortalError(413, "file_too_large", "The file is too large")
    return file.filename or "", data


@external.post("/rfqs/{no}/quotes", status_code=201)
async def save_quote(no: str, request: Request, ctx: Ctx, key: Key) -> dict[str, Any]:
    now = business_now()
    await run_in_threadpool(portal.rfq_row, ctx, no)
    if request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        await run_in_threadpool(count_upload, ctx, now)
        async with request.form(max_files=1) as form:
            offer = form.get("offer")
            typed = NewQuote.model_validate_json(offer) if isinstance(offer, str) else None
            body = typed if typed is not None else FileQuote.model_validate(form)
            file = await _upload(form, ctx.policy.max_upload_bytes)
        return await run_in_threadpool(
            portal_quotes.save_quote,
            ctx,
            no,
            rfq_revision=body.rfq_revision,
            lines=typed.lines if typed is not None else None,
            file=file,
            key=key,
            now=now,
            terms=body,
        )
    body_json = NewQuote.model_validate_json(await request.body())
    return await run_in_threadpool(
        portal_quotes.save_quote,
        ctx,
        no,
        rfq_revision=body_json.rfq_revision,
        lines=body_json.lines,
        file=None,
        key=key,
        now=now,
        terms=body_json,
    )


@external.get("/quotes/{draft_id}")
def draft(draft_id: int, ctx: Ctx) -> dict[str, Any]:
    return portal_quotes.draft(ctx, draft_id)


@external.put("/quotes/{draft_id}")
def edit_quote(draft_id: int, body: QuoteEdit, ctx: Ctx, key: Key) -> dict[str, Any]:
    return portal_quotes.edit_quote(ctx, draft_id, body.revision, body.lines, key, business_now(), terms=body)


@external.post("/quotes/{draft_id}/submit")
def submit_quote(draft_id: int, body: Revision, ctx: Ctx, key: Key) -> dict[str, Any]:
    return portal_quotes.submit_quote(ctx, draft_id, revision=body.revision, key=key, now=business_now())


def _order_facts(ctx: PortalContext, records: list[dict[str, Any]], *, detail: bool = False) -> None:
    if not records:
        return
    rows = ctx.db.execute(
        text("""
            select p.no, v.version, v.snapshot, v.payment_offer, v.sent_at, v.acknowledged_at, l.name as place,
                   l.address, l.city, l.pincode, l.receiving_hours, u.email as buyer_email, u.phone as buyer_phone,
                   coalesce(v.snapshot ->> 'ship_to_location',
                            case when p.version = v.version then p.ship_to_location end) as ship_to_location,
                   p.version = v.version as is_current, shipment.shipped_on, shipment.expected_on,
                   t.name as terms, u.name as buyer, shipment.shipped_on is not null as dispatched
            from po_version v join po p on p.no = v.po_no
            left join location l on l.code = v.snapshot ->> 'ship_to_location'
            left join payment_terms t on t.code = v.snapshot ->> 'payment_terms_code'
            left join org_user u on u.code = p.buyer
            left join lateral (
                select n.shipped_on, n.expected_on from dispatch_note n
                where n.po_no = p.no and n.po_version = v.version
                order by n.shipped_on desc, n.id desc limit 1
            ) shipment on true
            where p.supplier_code = :s and p.no = any(:nos) and v.sent_at is not null
              and coalesce(v.snapshot ->> 'supplier_code', p.supplier_code) = :s
        """),
        {"s": ctx.supplier, "nos": [row["no"] for row in records]},
    ).mappings()
    snapshots = {(row["no"], row["version"]): row for row in rows}
    for record in records:
        issued = snapshots.get((record["no"], record["version"]))
        if not issued:
            continue
        snapshot = issued["snapshot"]
        record.update(
            total=snapshot.get("total"),
            taxable=snapshot.get("taxable"),
            gst=str(round_money(sum((Decimal(snapshot.get(key) or 0) for key in ("cgst", "sgst", "igst")), Decimal(0))))
            if snapshot.get("taxable") is not None
            else None,
            charges=[
                {
                    "label": charge_words(charge["type"]),
                    "amount": charge["amount"],
                }
                for charge in snapshot.get("charges", [])
            ],
            deliver_to=issued["place"],
            payment_terms=issued["terms"],
            buyer=issued["buyer"],
            buyer_phone=issued["buyer_phone"],
            contract=snapshot.get("contract_code"),
            dispatched=issued["dispatched"],
            dispatched_on=issued["shipped_on"],
            expected_on=issued["expected_on"],
            delivery_terms=delivery_terms_words(snapshot.get("delivery_terms")),
            sent_at=issued["sent_at"],
            answered_at=issued["acknowledged_at"],
        )
        record["can_dispatch"] = (
            issued["is_current"]
            and record["answer_status"] == "accepted"
            and record["status"]
            in (
                "sent",
                "part_received",
            )
        )
        if detail:
            record["deliver_to_address"] = ", ".join(
                str(issued[field]) for field in ("address", "city", "pincode") if issued[field]
            )
            record["buyer_email"] = issued["buyer_email"]
            record["receiving_hours"] = issued["receiving_hours"]
            if issued["payment_offer"]:
                record["issued_payment_terms"] = issued["payment_offer"].get("payment_terms")
                record["msme_agreement"] = issued["payment_offer"].get("msme_agreement")
            if record["answer_status"] == "unanswered" and record["status"] == "sent" and not record.get("read_only"):
                record["ack_due_on"] = dispatch.ack_due_on(
                    ctx.db,
                    {**record, "ship_to_location": issued["ship_to_location"]},
                )
        details = {line["line_no"]: line for line in snapshot.get("lines", [])}
        for line in record["lines"]:
            source = details.get(line["line_no"], {})
            base = source.get("taxable")
            amount = (
                sum((Decimal(source.get(key) or 0) for key in ("taxable", "cgst", "sgst", "igst")), Decimal(0))
                if base is not None
                else None
            )
            line.update(
                item_name=source.get("description"),
                taxable=base,
                gst_rate=source.get("gst_rate"),
                amount=str(round_money(amount)) if amount is not None else None,
            )


@external.get("/orders")
def orders(ctx: Ctx, after_id: After = 0, limit: int | None = None) -> dict[str, Any]:
    result = portal.orders(ctx, after_id, limit)
    _order_facts(ctx, result["items"])
    portal_work.enrich_orders(ctx, result["items"], business_now().astimezone(IST).date())
    return result


@external.get("/orders/{no}")
def order(no: str, ctx: Ctx, view: bool = False) -> dict[str, Any]:
    receipt = None
    if ctx.order_link is not None:
        try:
            supplier_links.check(ctx.db, ctx.order_link)
        except supplier_links.AnsweredLink as exc:
            receipt = {"kind": exc.kind, "at": exc.at, "superseded": exc.superseded}
            if not view:
                return {"no": no, "answer_receipt": receipt, "order_link_only": True}
        except supplier_links.LinkError as exc:
            raise PortalError(409, "order_refused", str(exc)) from None
    result = portal.order(ctx, no, issued_version=ctx.order_version if receipt else None)
    if ctx.order_link is not None:
        if result["version"] != ctx.order_version:
            raise portal.stale()
        result.update(order_link_only=True)
        if receipt is None:
            result["answer_status"] = "unanswered"
        else:
            result.update(answer_receipt=receipt, read_only=True)
    _order_facts(ctx, [result], detail=True)
    offer = document.payment_offer(ctx.db, no, result["version"])
    result["payment_summary"] = document.payment_summary(offer)
    if result["answer_status"] == "unanswered" and receipt is None:
        result.update(offer)
    if ctx.order_link is None:
        result["dispatch_notes"] = dispatch_notes.notes(ctx.db, no, supplier=ctx.supplier)
        result["dispatch_lines"] = (
            [
                {"line_no": line_no, "qty": format(line["left"], "f")}
                for line_no, line in dispatch_notes.to_ship(ctx.db, no).items()
                if line["left"] > 0
            ]
            if result.get("can_dispatch")
            else []
        )
    if (
        receipt is None
        and result["status"] in ("sent", "part_received")
        and result["answer_status"]
        in (
            "unanswered",
            "accepted",
        )
    ):
        _answer_limits(ctx, no, result["lines"])
    portal_work.enrich_orders(ctx, [result], business_now().astimezone(IST).date())
    return result


def _answer_limits(ctx: PortalContext, no: str, lines: list[dict[str, Any]]) -> None:
    on = business_now().astimezone(IST).date()
    try:
        rule = tolerances.in_force(ctx.db, on)
    except tolerances.ToleranceError:
        return
    categories: dict[int, str | None] = dict(
        ctx.db.execute(
            text(
                "select l.line_no, i.category_code from po_line l left join item i on i.code = l.item_code "
                "where l.po_no = :n"
            ),
            {"n": no},
        )
        .tuples()
        .all()
    )
    for line in lines:
        category = categories.get(line["line_no"])
        # a price rise is never accepted by itself (owner, 9 Dec): the buyer decides it, so no rise is "allowed"
        line.update(slip_days=int(rule.decimal("supplier_date_days", "3", category)), price_rise_pct="0")


class DispatchNote(BaseModel):
    po_version: PositiveInt
    shipped_on: date
    expected_on: date | None = None
    quantities: dict[PositiveInt, str]
    vehicle: str | None = Field(default=None, max_length=150)
    lr_no: str | None = Field(default=None, max_length=150)
    invoice_no: str | None = Field(default=None, max_length=150)


@external.post("/orders/{no}/dispatch")
def send_dispatch(no: str, body: DispatchNote, ctx: Ctx, key: Key) -> dict[str, Any]:
    if portal.order(ctx, no)["version"] != body.po_version:
        raise portal.stale()
    try:
        return dispatch_notes.record_dispatch(
            ctx.db,
            ctx.tenant,
            no,
            body.po_version,
            principal={"channel": "portal", "supplier_code": ctx.supplier, "auth_ref": ctx.actor.identity},
            source="portal",
            source_ref=f"{ctx.user_id}:{key}",
            shipped_on=body.shipped_on,
            expected_on=body.expected_on,
            quantities=body.quantities,
            vehicle=body.vehicle,
            lr_no=body.lr_no,
            invoice_no=body.invoice_no,
            on=business_now().astimezone(IST).date(),
        )
    except dispatch_notes.DispatchNoteError as exc:
        raise PortalError(exc.status, "order_refused", str(exc)) from None


@external.get("/orders/{no}/versions/{version}/pdf")
def order_pdf(no: str, version: PositiveInt, ctx: Ctx) -> Response:
    return Response(
        portal.order_pdf(ctx, no, version),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="purchase-order-v{version}.pdf"',
            "X-Content-Type-Options": "nosniff",
        },
    )


class LineChange(BaseModel):
    line_no: PositiveInt
    field: Literal["delivery_on", "qty", "unit_price"]
    value: str


class PromisedDate(BaseModel):
    line_no: PositiveInt
    date: date


class Acceptance(BaseModel):
    name: str = Field(max_length=150)
    designation: str = Field(max_length=150)
    payment_terms: str = Field(max_length=500)
    msme_agreement: str | None = Field(default=None, max_length=500)


class Answer(BaseModel):
    po_version: PositiveInt
    answer: Literal["accept", "decline", "change"]
    changes: list[LineChange] = Field(default_factory=list)
    promised_dates: list[PromisedDate] = Field(default_factory=list)
    reason: str | None = Field(default=None, max_length=500)
    acceptance: Acceptance | None = None


@external.post("/orders/{no}/answer")
def answer_order(no: str, body: Answer, ctx: Ctx, key: Key) -> dict[str, Any]:
    acceptance = body.acceptance.model_dump() if body.acceptance is not None else None
    if body.answer != "accept" and acceptance is not None:
        raise portal.invalid("Only accept the payment terms when accepting the order.")
    if ctx.order_link is not None:
        if (body.answer != "accept" and body.promised_dates) or (body.answer != "change" and body.changes):
            raise portal.invalid("Only include the fields for your chosen answer.")
        if body.answer != "accept" and not (body.reason or "").strip():
            raise portal.invalid("A reason is required.")
        answer: dict[str, Any] = {
            "kind": body.answer,
            "promised_dates": [line.model_dump() for line in body.promised_dates],
            "changes": [
                {
                    "line_no": line.line_no,
                    "kind": {"delivery_on": "date", "qty": "qty", "unit_price": "price"}[line.field],
                    "value": line.value,
                }
                for line in body.changes
            ],
            "reason": (body.reason or "").strip() or None,
        }
        if acceptance is not None:
            answer["acceptance"] = acceptance
        try:
            result = confirmation.answer_from_portal_link(ctx.db, ctx, body.po_version, answer, business_now(), key)
        except (dispatch.DispatchError, confirmation.ConfirmationError) as exc:
            raise PortalError(exc.status, "order_refused", str(exc)) from None
        except supplier_links.LinkError as exc:
            raise PortalError(409, "order_refused", str(exc)) from None
        return {
            "po_no": no,
            "po_version": result["version"],
            "case_id": result["task_id"],
            "status": {
                "to_buyer": "change_pending",
                "to_purchase_manager": "change_pending",
                "commitment_recorded": "change_applied",
            }.get(result["status"], result["status"]),
        }
    if body.answer != "accept" and body.promised_dates:
        raise portal.invalid("Only include the fields for your chosen answer.")
    return portal.answer_order(
        ctx,
        no,
        po_version=body.po_version,
        answer=body.answer,
        changes=[change.model_dump() for change in body.changes],
        reason=body.reason,
        acceptance=acceptance,
        promised_dates=[line.model_dump() for line in body.promised_dates],
        key=key,
        now=business_now(),
    )


@external.get("/orders/{no}/invoices")
def order_invoices(no: str, ctx: Ctx) -> list[dict[str, Any]]:
    return portal_invoices.for_order(ctx, no)


@external.post("/orders/{no}/invoices", status_code=201)
async def send_invoice(no: str, request: Request, ctx: Ctx, key: Key) -> dict[str, Any]:
    """The supplier sends its invoice for an order; AP checks the draft it is read into before it is booked."""
    from p2p.platform import ui_api  # noqa: PLC0415 - the shared model gateway, so its rate limits are shared

    now = business_now()
    await run_in_threadpool(portal.order, ctx, no)
    await run_in_threadpool(count_upload, ctx, now)
    async with request.form(max_files=1) as form:
        file = await _upload(form, ctx.policy.max_upload_bytes)
    return await run_in_threadpool(
        portal_invoices.send, ctx, no, file, key=key, now=now, gateway=ui_api.assistant_gateway()
    )


def _payments_page(ctx: PortalContext, after: int, limit: int | None) -> dict[str, Any]:
    result = portal.payments(ctx, after, limit)
    ids = [row["id"] for row in result["items"]]
    if not ids:
        return result
    records = ctx.db.execute(
        text("""
            select i.portal_id,
                   (select array_agg(distinct l.po_no order by l.po_no)
                    from invoice_line l join po o on o.no = l.po_no and o.supplier_code = i.supplier_code
                    where l.invoice_no = i.no) as orders,
                   (select sum(a.discount) from payment_allocation a
                    join payment p on p.no = a.payment_no and p.supplier_code = i.supplier_code
                    where a.invoice_no = i.no and p.status = 'settled') as discount
            from invoice i
            where i.supplier_code = :s and i.portal_id = any(:ids)
        """),
        {"s": ctx.supplier, "ids": ids},
    ).mappings()
    by_id = {row["portal_id"]: row for row in records}
    for item in result["items"]:
        match = by_id[item["id"]]
        item["orders"] = match["orders"] or []
        item["discount"] = str(match["discount"]) if match["discount"] is not None else None
    portal_work.enrich_payments(ctx, result["items"], business_now().astimezone(IST).date())
    return result


@external.get("/payments")
def payments(ctx: Ctx, after_id: After = 0, limit: int | None = None) -> dict[str, Any]:
    return _payments_page(ctx, after_id, limit)


@external.get("/payments/summary")
def payment_summary(ctx: Ctx) -> dict[str, Any]:
    day = business_now().astimezone(IST).date()
    invoices = list(portal.payment_items(ctx))
    fy = financial_year(day)
    paid = [
        transfer
        for row in invoices
        for transfer in row["payments"]
        if transfer["paid_date"]
        and financial_year(date.fromisoformat(transfer["paid_date"])) == fy
        and date.fromisoformat(transfer["paid_date"]) <= day
    ]
    next_payment = None
    if ownership.owner_of(ctx.db, "payment_status", "status") != "erp":
        next_payment = (
            ctx.db.execute(
                text("""
                select r.run_date, sum(p.amount) as amount
                from payment p join payment_run r on r.no = p.run_no
                where p.supplier_code = :s and r.run_date >= :d and r.status in ('approved', 'file_generated')
                  and p.type = 'invoice' and p.status in ('planned', 'in_file', 'recorded') and p.amount > 0
                group by r.run_date order by r.run_date limit 1
            """),
                {"s": ctx.supplier, "d": day},
            )
            .mappings()
            .first()
        )
    figures = portal_work.payment_figures(
        portal_work.every_page(ctx, lambda after, size: _payments_page(ctx, after, size)),
        day,
        next_payment["run_date"] if next_payment else None,
    )
    return {
        **figures,
        "fy": fy,
        "next_amount": str(next_payment["amount"]) if next_payment else None,
        "next_date": next_payment["run_date"] if next_payment else None,
        "paid_this_year": (
            str(sum((Decimal(row["net_paid"]) for row in paid), Decimal(0)))
            if paid and all(row["net_paid"] is not None and row["currency"] == "INR" for row in paid)
            else None
        ),
        "on_hold": ctx.db.execute(
            text("select count(*) from invoice where supplier_code = :s and type = 'invoice' and status = 'blocked'"),
            {"s": ctx.supplier},
        ).scalar_one(),
    }


@external.get("/details")
def details(ctx: Ctx) -> dict[str, Any]:
    result = portal_details.details(ctx)
    params = {"s": ctx.supplier}
    company = (
        ctx.db.execute(
            text("""
            select s.legal_name, s.gstin, s.pan, s.msme_category, s.udyam_no,
                   (select concat_ws(', ', a.address, a.city, a.pincode) from supplier_address a
                    where a.supplier_code = s.code order by (a.type = 'registered') desc nulls last, a.id limit 1) as address
            from supplier s where s.code = :s
        """),
            params,
        )
        .mappings()
        .one()
    )
    current_ifsc = ctx.db.execute(
        text("select ifsc from supplier_bank_account where supplier_code = :s and verified order by id desc limit 1"),
        params,
    ).scalar()
    pending = result["bank"]["pending"]
    if pending:
        protected = ctx.db.execute(
            text("""
                select protected_fields from supplier_portal_submission
                where supplier_code = :s and id = :id and kind = 'bank'
            """),
            {**params, "id": pending["id"]},
        ).scalar()
        if protected:
            pending["ifsc"] = protected["ifsc"]
            pending["masked_account"] = portal_details._mask(
                crypto.decrypt(protected["account_no"]), ctx.policy_version
            )
    result["company"] = dict(company)
    result["bank"]["live_ifsc"] = current_ifsc
    return result


class BankFields(BaseModel):
    account_no: str
    ifsc: str
    proof_type: Literal["cancelled_cheque", "bank_letter"]


class DocumentFields(BaseModel):
    document_type: str
    expires_on: date | None = None


async def _submit_detail(
    request: Request, ctx: PortalContext, kind: str, schema: type[BaseModel], key: str
) -> dict[str, Any]:
    await run_in_threadpool(count_upload, ctx, business_now())
    async with request.form(max_files=1) as form:
        fields = schema.model_validate(form).model_dump(mode="json")
        proof = await _upload(form, ctx.policy.max_upload_bytes)
    return await run_in_threadpool(portal_details.submit_detail, ctx, kind=kind, fields=fields, proof=proof, key=key)


@external.post("/details/bank", status_code=201)
async def submit_bank(request: Request, ctx: Ctx, key: Key) -> dict[str, Any]:
    return await _submit_detail(request, ctx, "bank", BankFields, key)


@external.post("/details/documents", status_code=201)
async def submit_document(request: Request, ctx: Ctx, key: Key) -> dict[str, Any]:
    return await _submit_detail(request, ctx, "document", DocumentFields, key)


@router.get("/setup/supplier-portal-policy")
def get_policy(db: Db, ctx: Admin) -> PolicyVersion:
    permissions.need(db, ctx.user_id, "admin.settings")
    return policy_for(db, business_now().astimezone(IST).date())


@router.put("/setup/supplier-portal-policy")
def put_policy(body: portal.PolicyEdit, db: Db, ctx: Admin, key: Key) -> dict[str, Any]:
    return portal.publish_policy(db, ctx.slug, ctx.user_id, body, key, business_now())


class Membership(BaseModel):
    email: str = Field(min_length=1, max_length=320)
    enabled: bool
    expected_revision: PositiveInt | None
    reason: str


@router.put("/vendors/{code}/portal-users")
def set_membership(code: str, body: Membership, db: Db, ctx: Buyer, key: Key) -> dict[str, Any]:
    return portal.set_membership(
        db, code, ctx.user_id, body.email, body.enabled, body.expected_revision, body.reason, key, business_now()
    )


class Decision(Revision):
    decision: Literal["verify", "reject"]
    reason: str


class BankDecision(Decision):
    method: str | None = None
    confirmed_account_no: str | None = None


class BankCallback(BaseModel):
    spoke_to: str = Field(min_length=1, max_length=160)
    confirmed: Literal[True]


class BankRejection(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


@router.get("/vendors/{code}/bank-review/{candidate}")
def review_candidate(code: str, candidate: PositiveInt, db: Db, ctx: Finance) -> dict[str, Any]:
    review = portal_details.bank_candidate_review(db, ctx.user_id, code, candidate)
    review["methods"] = suppliers.verification_methods(db)  # the ways Finance may verify it, for the form
    if permissions.can_anywhere(db, ctx.user_id, "payment.view"):
        review["held"] = [
            {"id": item["no"], "due_date": item["due_date"], "amount": str(item["total"])}
            for item in runs.held_back(db, business_now().astimezone(IST).date())
            if item["supplier_code"] == code
            and item["reason"]
            in (
                "bank account not verified",
                "bank change waiting for approval",
            )
        ]
    return review


@router.post("/vendors/{code}/bank-review/{candidate}/code", status_code=204)
def candidate_code(code: str, candidate: PositiveInt, body: BankCallback, db: Db, ctx: Finance) -> Response:
    try:
        portal_details.issue_bank_review_code(db, ctx.user_id, code, candidate, body.spoke_to)
    except otp.CodeError as exc:
        raise HTTPException(409, str(exc)) from None
    return Response(status_code=204)


@router.post("/vendors/{code}/bank-review/{candidate}/verify", dependencies=[ratelimit.limited("upload")])
async def verify_candidate(code: str, candidate: PositiveInt, request: Request, db: Db, ctx: Finance) -> dict[str, Any]:
    async with request.form(max_files=1) as form:
        method, otp_code = form.get("method"), form.get("code")
        account = form.get("confirmed_account_no")
        if not isinstance(method, str) or not isinstance(otp_code, str) or not isinstance(account, str):
            raise portal.invalid("Choose a method, check the account number and enter the one-time code")
        proof = form.get("file")
        evidence = None
        if isinstance(proof, UploadFile) and proof.filename:
            name, data = await _upload(form, files.MAX_BYTES)
            mime = portal_details.validate_proof((name, data), files.MAX_BYTES)
            evidence = suppliers.Evidence(ctx.slug, data, name, mime)
    try:
        return await run_in_threadpool(
            portal_details.verify_bank_with_code,
            db,
            ctx.slug,
            ctx.user_id,
            code,
            candidate,
            method,
            otp_code,
            evidence,
            account,
        )
    except otp.CodeError as exc:
        raise HTTPException(409, str(exc)) from None
    except suppliers.SupplierError as exc:
        raise HTTPException(suppliers.http_status(exc), str(exc)) from None


@router.post("/vendors/{code}/bank-review/{candidate}/reject", status_code=204)
def reject_candidate(code: str, candidate: PositiveInt, body: BankRejection, db: Db, ctx: Finance) -> Response:
    try:
        portal_details.reject_bank_candidate(db, ctx.user_id, code, candidate, body.reason)
    except suppliers.SupplierError as exc:
        raise HTTPException(suppliers.http_status(exc), str(exc)) from None
    return Response(status_code=204)


@router.get("/vendors/{code}/bank-submissions/{identity}")
def review_bank(code: str, identity: int, db: Db, ctx: Finance) -> dict[str, Any]:
    return portal_details.review(db, ctx.user_id, code, "bank", identity)


@router.get("/vendors/{code}/document-submissions/{identity}")
def review_document(code: str, identity: int, db: Db, ctx: Finance) -> dict[str, Any]:
    return portal_details.review(db, ctx.user_id, code, "document", identity)


def _proof(code: str, identity: int, kind: str, db: Session, ctx: routing.TenantContext) -> Response:
    data, name, mime = portal_details.read_proof(db, ctx.slug, ctx.user_id, code, kind, identity)
    return StreamingResponse(
        iter((data,)),
        media_type=mime,
        headers={"Content-Disposition": f'attachment; filename="{name}"', "X-Content-Type-Options": "nosniff"},
    )


@router.get("/vendors/{code}/bank-submissions/{identity}/proof")
def bank_proof(code: str, identity: int, db: Db, ctx: Finance) -> Response:
    return _proof(code, identity, "bank", db, ctx)


@router.get("/vendors/{code}/document-submissions/{identity}/proof")
def document_proof(code: str, identity: int, db: Db, ctx: Finance) -> Response:
    return _proof(code, identity, "document", db, ctx)


@router.post("/vendors/{code}/bank-submissions/{identity}/decide")
def decide_bank(code: str, identity: int, body: BankDecision, db: Db, ctx: Finance, key: Key) -> dict[str, Any]:
    portal_details.need_finance(db, ctx.user_id)
    actor = user(ctx.user_id)
    return portal.replay(
        db,
        actor,
        f"bank-decision/{code}/{identity}",
        key,
        body.model_dump(mode="json"),
        lambda: portal_details.decide_bank(db, actor, code, identity, **body.model_dump()),
    )


@router.post("/vendors/{code}/document-submissions/{identity}/decide")
def decide_document(code: str, identity: int, body: Decision, db: Db, ctx: Finance, key: Key) -> dict[str, Any]:
    portal_details.need_finance(db, ctx.user_id)
    actor = user(ctx.user_id)
    return portal.replay(
        db,
        actor,
        f"document-decision/{code}/{identity}",
        key,
        body.model_dump(mode="json"),
        lambda: portal_details.decide_document(db, actor, code, identity, **body.model_dump()),
    )


router.include_router(external)
