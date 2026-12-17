"""The supplier's registration form behind its emailed link (supplier onboarding, owner 12 Dec).

No sign-in: the signed link of one invitation is the key (masters/onboarding_links.py). The page is one static file; it
reads its state and sends the form through the routes below. Opening the page changes nothing. A link that was altered,
has expired, was replaced or was used says so; wrong links are counted per address. Uploads are limited in type and
size and counted per link. A company in cutover or suspended takes nothing through a link.
"""

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from p2p.config import REPO_ROOT
from p2p.formulas import supplier_registration as reg
from p2p.masters import onboarding_links as links
from p2p.masters import proof_files, registration
from p2p.platform import ratelimit, routing
from p2p.platform.link_pages import HEADERS, Refused, bad_link, guard, open_company

router = APIRouter(tags=["supplier registration"])
MAX_BODY = 4 * (proof_files.MAX_BYTES + 1024) + 256 * 1024
PAGE = Path(REPO_ROOT) / "ui" / "supplier-registration.html"
VALIDATE_PER_MINUTE = 120


def _refusal(status: int, message: str) -> JSONResponse:
    return JSONResponse({"detail": message}, status_code=status, headers=HEADERS)


def _link(token: str, request: Request) -> links.Link:
    key = guard(request, "supplier-registration")
    try:
        link = links.read(token)
    except links.LinkError as exc:
        raise bad_link(key, str(exc)) from None
    open_company(link.tenant)
    return link


@router.get("/supplier-registration/{token}", include_in_schema=False)
def page(token: str) -> Response:
    """The form's page. It holds nothing of the supplier's: the state is read through the token by the routes below."""
    return FileResponse(PAGE, media_type="text/html", headers=HEADERS)


def _state(link: links.Link) -> dict[str, Any]:
    with Session(routing.engine_for(link.tenant)) as db:
        try:
            row = links.check(db, link)
        except links.UsedLink as used:
            return received(db, link, used.reference)
        return {"state": "form", **registration.form_state(db, row)}


def received(db: Session, link: links.Link, reference: str | None) -> dict[str, Any]:
    info = (
        db.execute(
            text(
                "select s.legal_name, i.submitted_at, (select coalesce(short_name, legal_name) from company limit 1) as company "
                "from supplier_invitation i left join supplier s on s.code = i.supplier_code where i.id = :i"
            ),
            {"i": link.invitation_id},
        )
        .mappings()
        .one()
    )
    return {
        "state": "received", "reference": reference, "company": info["company"], "legal_name": info["legal_name"],
        "at": info["submitted_at"].isoformat() if info["submitted_at"] else None,
    }  # fmt: skip


@router.get("/api/supplier-registration/{token}")
async def state(token: str, request: Request) -> JSONResponse:
    try:
        link = _link(token, request)
        return JSONResponse(await run_in_threadpool(_state, link), headers=HEADERS)
    except Refused as error:
        return _refusal(error.status, error.message)
    except links.LinkError as exc:
        return _refusal(exc.status, str(exc))


@router.post("/api/supplier-registration/{token}/validate")
async def validate(token: str, request: Request) -> JSONResponse:
    """The messages under the fields for what is typed so far; writes nothing and does not use the link."""
    try:
        link = _link(token, request)
        key = f"registration-validate:{link.tenant}:{link.id}"
        if ratelimit.count(key, 60) >= VALIDATE_PER_MINUTE:
            return _refusal(429, "Too many checks; wait a moment")
        ratelimit.add(key)
        try:
            body = await request.json()
        except ValueError:
            return _refusal(400, "The details could not be read")
        fields = body if isinstance(body, dict) else {}
        values: dict[str, Any] = fields["values"] if isinstance(fields.get("values"), dict) else {}
        chosen = fields.get("files")
        kinds = (
            {k for k in chosen if isinstance(k, str) and k in reg.UPLOAD_WORDS} if isinstance(chosen, list) else set()
        )

        def work() -> dict[str, str]:
            with Session(routing.engine_for(link.tenant)) as db:
                row = links.check(db, link)
                return registration.validate(db, row, values, kinds)

        return JSONResponse({"problems": await run_in_threadpool(work)}, headers=HEADERS)
    except Refused as error:
        return _refusal(error.status, error.message)
    except links.LinkError as exc:
        return _refusal(exc.status, str(exc))


@router.post("/api/supplier-registration/{token}")
async def submit(token: str, request: Request) -> JSONResponse:
    try:
        link = _link(token, request)
        ratelimit.take("upload", f"supplier-registration:{link.tenant}:{link.id}")
        # a body without its length (sent in chunks) is refused before it is read, so the limit cannot be stepped round
        length = request.headers.get("content-length") or ""
        if not length.isdigit():
            return _refusal(411, "The form could not be read")
        if int(length) > MAX_BODY:
            return _refusal(413, "The files are too large")
        async with request.form(max_files=4, max_fields=40) as form:
            values = {k: str(v) for k, v in form.items() if isinstance(v, str)}
            uploads: dict[str, tuple[str, bytes]] = {}
            for kind in reg.UPLOAD_WORDS:
                item = form.get(kind)
                if isinstance(item, UploadFile) and item.filename:
                    uploads[kind] = (item.filename, await item.read(proof_files.MAX_BYTES + 1))

        def work() -> dict[str, Any]:
            with Session(routing.engine_for(link.tenant)) as db:
                return registration.submit(db, link, values, uploads)

        done = await run_in_threadpool(work)
        return JSONResponse({"state": "received", **done}, headers=HEADERS)
    except registration.RegistrationProblems as exc:
        return JSONResponse(
            {"detail": "Some details need your attention", "problems": exc.problems}, status_code=422, headers=HEADERS
        )
    except Refused as error:
        return _refusal(error.status, error.message)
    except links.UsedLink:
        return _refusal(409, "This link has already been used")
    except links.LinkError as exc:
        return _refusal(exc.status, str(exc))
