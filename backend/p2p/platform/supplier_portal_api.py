"""Supplier portal and internal supplier review APIs."""

from collections.abc import Callable, Coroutine
from datetime import date
from typing import Annotated, Any, Literal
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, PositiveInt, ValidationError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile

from p2p.formulas.calendar import IST, business_now
from p2p.masters import suppliers
from p2p.orders import quotes
from p2p.platform import email_inbox, permissions, quote_api, routing, signing
from p2p.platform.email_inbox_api import Before, Search
from p2p.platform.sod import user
from p2p.platform.supplier_portal_auth import (
    Issued,
    PolicyVersion,
    PortalContext,
    PortalError,
    PortalSession,
    authenticate,
    count_upload,
    issue_code,
    logout,
    policy_for,
    verify_code,
)
from p2p.sourcing import negotiations, quote_sources
from p2p.suppliers import portal, portal_dashboard, portal_details, portal_quotes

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


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


@external.post("/auth/code", status_code=202)
def send_code(body: Credentials, request: Request) -> Issued:
    return issue_code(body.company, body.supplier_code, body.email, ip=_ip(request), now=business_now())


@external.post("/auth/verify")
def confirm_code(body: Verify, request: Request) -> PortalSession:
    return verify_code(body.company, body.supplier_code, body.email, body.code, ip=_ip(request), now=business_now())


@external.post("/auth/logout", status_code=204)
def end_session(ctx: Ctx, key: Key) -> Response:
    if not key.strip():
        raise portal.invalid("An Idempotency-Key is required")
    logout(ctx, business_now())
    return Response(status_code=204)


@external.get("/dashboard")
def dashboard(ctx: Ctx) -> dict[str, Any]:
    return portal_dashboard.summary(ctx, business_now())


@external.get("/dashboard/{section}")
def dashboard_list(section: str, ctx: Ctx, after_id: After = 0, limit: int | None = None) -> dict[str, Any]:
    return portal_dashboard.work_list(ctx, section, after_id, limit, business_now())


def _message_reader(ctx: PortalContext) -> email_inbox.Reader:
    return email_inbox.Reader("supplier", ctx.user_id, ctx.actor, ctx.supplier, ctx.contact_id, ctx.email)


@external.get("/messages")
def messages(ctx: Ctx, before_id: Before = None) -> dict[str, Any]:
    return email_inbox.listing(ctx.db, _message_reader(ctx), "", before_id, ctx.policy.page_default)


@external.post("/messages/search")
def search_messages(body: Search, ctx: Ctx) -> dict[str, Any]:
    return email_inbox.listing(ctx.db, _message_reader(ctx), body.q, body.before_id, ctx.policy.page_default)


@external.get("/messages/{email_id}")
def message(email_id: int, ctx: Ctx) -> dict[str, Any]:
    return email_inbox.detail(ctx.db, _message_reader(ctx), email_id)


@external.post("/messages/{email_id}/read", status_code=204)
def read_message(email_id: int, ctx: Ctx) -> Response:
    email_inbox.mark_read(ctx.db, _message_reader(ctx), email_id)
    return Response(status_code=204)


@external.get("/messages/{email_id}/attachments/{file_id}")
def message_attachment(email_id: int, file_id: int, ctx: Ctx, preview: bool = False) -> Response:
    return email_inbox.attachment(ctx.db, _message_reader(ctx), ctx.tenant, email_id, file_id, preview=preview)


@external.get("/rfqs")
def rfqs(ctx: Ctx, after_id: After = 0, limit: int | None = None) -> dict[str, Any]:
    return portal.rfqs(ctx, after_id, limit, business_now())


@external.get("/rfqs/{no}")
def rfq(no: str, ctx: Ctx) -> dict[str, Any]:
    now = business_now()
    detail = portal.rfq(ctx, no, now)
    offers = negotiations.history(ctx.db, no, now.date(), supplier=ctx.supplier)
    return {**detail, "quote": portal_quotes.for_rfq(ctx, no), "counter_offers": offers}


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


class QuoteEdit(Revision, portal_quotes.QuoteTerms):
    lines: list[portal_quotes.Line]


class NewQuote(portal_quotes.QuoteTerms):
    rfq_revision: PositiveInt
    lines: list[portal_quotes.Line]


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
            body = FileQuote.model_validate(form)
            file = await _upload(form, ctx.policy.max_upload_bytes)
        return await run_in_threadpool(
            portal_quotes.save_quote,
            ctx,
            no,
            rfq_revision=body.rfq_revision,
            lines=None,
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


@external.get("/orders")
def orders(ctx: Ctx, after_id: After = 0, limit: int | None = None) -> dict[str, Any]:
    return portal.orders(ctx, after_id, limit)


@external.get("/orders/{no}")
def order(no: str, ctx: Ctx) -> dict[str, Any]:
    return portal.order(ctx, no)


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


class Answer(BaseModel):
    po_version: PositiveInt
    answer: Literal["accept", "decline", "change"]
    changes: list[LineChange] = Field(default_factory=list)
    reason: str | None = Field(default=None, max_length=500)


@external.post("/orders/{no}/answer")
def answer_order(no: str, body: Answer, ctx: Ctx, key: Key) -> dict[str, Any]:
    return portal.answer_order(
        ctx,
        no,
        po_version=body.po_version,
        answer=body.answer,
        changes=[change.model_dump() for change in body.changes],
        reason=body.reason,
        key=key,
        now=business_now(),
    )


@external.get("/payments")
def payments(ctx: Ctx, after_id: After = 0, limit: int | None = None) -> dict[str, Any]:
    return portal.payments(ctx, after_id, limit)


@external.get("/details")
def details(ctx: Ctx) -> dict[str, Any]:
    return portal_details.details(ctx)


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
