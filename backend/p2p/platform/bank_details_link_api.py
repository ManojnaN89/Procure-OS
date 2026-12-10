"""The page behind a supplier's link to give new bank details after a returned payment (owner, 11 Dec).

No sign-in: the signed link is the key (invoices/bank_details_links.py), and submitting also needs the one-time code sent
to the address the link went to. Opening the page changes nothing. A link that was altered, has expired or was used says
so; wrong links are counted per address. A company in cutover or suspended takes no action through a link.
"""

from html import escape

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from p2p.invoices import bank_details_links as links
from p2p.platform import otp, ratelimit, routing
from p2p.platform.link_pages import Refused, bad_link, guard, open_company, page, refuse
from p2p.platform.supplier_portal_auth import PortalError

router = APIRouter(tags=["bank details links"])
MAX_PROOF = 10 * 1024 * 1024  # read at most this much; the portal policy's own limit is checked on saving


def _link(token: str, request: Request) -> links.Link:
    key = guard(request, "bank-details-link")
    try:
        link = links.read(token)
    except links.LinkError as exc:
        raise bad_link(key, str(exc)) from None
    open_company(link.tenant)
    return link


def _form(token: str, row: dict[str, object], note: str = "", done: str = "") -> str:
    action = f"/bank-details/{escape(token)}"
    return (
        (f"<p class=note>{escape(note)}</p>" if note else "")
        + (f"<p class=done>{escape(done)}</p>" if done else "")
        + f"<p>{escape(str(row['company']))} could not pay {escape(str(row['supplier_name']))} for invoice "
        f"{escape(str(row['supplier_invoice_no']))}: the bank returned the payment. Give the account to pay instead.</p>"
        f"<h2>1. Get a code</h2><form method=post action='{action}/code'><p class=muted>We email a one-time code to the "
        "address this link was sent to. It works once and expires in 10 minutes.</p>"
        "<p><button class=plain>Email me a code</button></p></form>"
        f"<h2>2. Your new account</h2><form method=post action='{action}' enctype=multipart/form-data>"
        "<label for=code>The code from the email</label><input id=code name=code inputmode=numeric maxlength=6 required>"
        "<label for=account_no>Account number</label>"
        "<input id=account_no name=account_no inputmode=numeric maxlength=34 autocomplete=off required>"
        "<label for=ifsc>IFSC</label><input id=ifsc name=ifsc maxlength=11 autocomplete=off required>"
        "<label for=proof_type>Proof</label><select id=proof_type name=proof_type required>"
        "<option value=cancelled_cheque>Cancelled cheque</option><option value=bank_letter>Bank's letter</option></select>"
        "<label for=proof>The proof (PDF, JPEG or PNG)</label>"
        "<input id=proof name=proof type=file accept='.pdf,.jpg,.jpeg,.png' required>"
        "<p><button class=ok>Send the new account</button></p></form>"
        "<p class=muted>This link works once. Before paying, we call you on the number we hold to confirm the account.</p>"
    )


def _show(token: str, link: links.Link, note: str = "", done: str = "", status: int = 200) -> HTMLResponse:
    with Session(routing.engine_for(link.tenant)) as db:
        try:
            row = links.check(db, link)
        except links.LinkError as exc:
            raise Refused(409, str(exc)) from None
    title = f"New bank details for invoice {row['supplier_invoice_no']}"
    return page(title, _form(token, row, note, done), status, str(row["company"]), supplier=True)


@router.get("/bank-details/{token}", response_class=HTMLResponse)
def show(token: str, request: Request) -> HTMLResponse:
    try:
        return _show(token, _link(token, request))
    except Refused as error:
        return refuse(error, supplier=True)


@router.post("/bank-details/{token}/code", response_class=HTMLResponse)
def send_code(token: str, request: Request) -> HTMLResponse:
    try:
        link = _link(token, request)
        with Session(routing.engine_for(link.tenant)) as db:
            try:
                address = links.send_code(db, link)
            except links.LinkError as exc:
                raise Refused(409, str(exc)) from None
            except otp.CodeError as exc:
                return _show(token, link, str(exc), status=409)
        return _show(token, link, done=f"A code was sent to {address}.")
    except Refused as error:
        return refuse(error, supplier=True)


@router.post("/bank-details/{token}", response_class=HTMLResponse)
async def submit(token: str, request: Request) -> HTMLResponse:
    form = await request.form()
    upload = form.get("proof")
    proof = (upload.filename or "proof", await upload.read(MAX_PROOF + 1)) if isinstance(upload, UploadFile) else None
    fields = {k: str(form.get(k) or "")[:100] for k in ("account_no", "ifsc", "proof_type")}
    code = str(form.get("code") or "")[:12]

    def work() -> HTMLResponse:
        try:
            link = _link(token, request)
            try:
                ratelimit.take("upload", f"bank-details-link:{link.tenant}:{link.id}")
            except HTTPException as exc:
                raise Refused(429, str(exc.detail)) from None
            if proof is None:
                return _show(token, link, "Attach a cancelled cheque or the bank's letter.", status=422)
            with Session(routing.engine_for(link.tenant)) as db:
                try:
                    links.submit(db, link, code, fields, proof)
                except otp.CodeError as exc:
                    db.rollback()
                    return _show(token, link, str(exc), status=409)
                except PortalError as exc:
                    db.rollback()
                    return _show(token, link, str(exc), status=exc.status)
                except links.LinkError as exc:
                    db.rollback()
                    raise Refused(409, str(exc)) from None
            return page(
                "New bank details received",
                "<p class=done>Thank you. We will call you on the number we hold to confirm the account before we "
                "pay.</p>",
                supplier=True,
            )
        except Refused as error:
            return refuse(error, supplier=True)

    return await run_in_threadpool(work)
