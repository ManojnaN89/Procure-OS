"""Supplier onboarding for staff: the Buyer invites, Finance reviews (owner, 12 Dec). The supplier's own form is
platform/supplier_registration_api.py; the Manager approves through the supplier decision page.

Who may do what is decided in the services (masters/onboarding*.py), not here: the inviter never checks, a person who
checked never activates. This module maps their refusals to answers.
"""

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.masters import onboarding, onboarding_checks, proof_files, suppliers
from p2p.platform import ratelimit, routing
from p2p.platform.permissions import require, require_any

router = APIRouter(prefix="/api/supplier-invitations", tags=["supplier onboarding"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Inviter = Annotated[routing.TenantContext, Depends(require(onboarding.PROPOSE))]
Checker = Annotated[routing.TenantContext, Depends(require(onboarding_checks.VERIFY))]
Reader = Annotated[
    routing.TenantContext,
    Depends(require_any(onboarding_checks.VERIFY, "supplier.verify_bank", "supplier.activate", onboarding.PROPOSE)),
]


class Invite(BaseModel):
    name: str = Field(max_length=200)
    email: str = Field(max_length=200)
    category: str = Field(max_length=50)


class AskMore(BaseModel):
    items: list[str] = Field(default_factory=list, max_length=10)
    message: str = Field(max_length=2000)


class Reject(BaseModel):
    reason: str = Field(max_length=1000)


def _run[T](db: Session, call: Callable[[], T]) -> T:
    try:
        return call()
    except suppliers.SupplierError as exc:
        db.rollback()
        raise HTTPException(suppliers.http_status(exc), str(exc)) from None


def _code(db: Session, invitation_id: int) -> str:
    code = db.execute(
        text("select supplier_code from supplier_invitation where id = :i"), {"i": invitation_id}
    ).scalar()
    if code is None:
        raise HTTPException(404, "The supplier has not sent its details yet")
    return str(code)


@router.post("")
def invite(body: Invite, db: Db, ctx: Inviter) -> dict[str, Any]:
    return _run(db, lambda: onboarding.invite(db, ctx.slug, ctx.user_id, body.name, body.email, body.category))


@router.get("")
def cases(db: Db, ctx: Reader) -> dict[str, Any]:
    categories = [
        dict(r) for r in db.execute(text("select code, name from item_category order by name, code")).mappings()
    ]
    return {"cases": onboarding.cases(db), "categories": categories}


@router.get("/{invitation_id}")
def detail(invitation_id: int, db: Db, ctx: Reader) -> dict[str, Any]:
    return _run(db, lambda: onboarding.detail(db, invitation_id, ctx.user_id))


@router.post("/{invitation_id}/checks/{check}", dependencies=[ratelimit.limited("upload")])
async def record_check(
    invitation_id: int, check: str, db: Db, ctx: Checker, note: Annotated[str, Form(max_length=1000)] = "",
    called_number: Annotated[str, Form(max_length=40)] = "", file: Annotated[UploadFile | None, File()] = None,
) -> dict[str, Any]:  # fmt: skip
    evidence = None
    if file is not None and file.filename:
        evidence = (file.filename, await file.read(proof_files.MAX_BYTES + 1))
    code = _code(db, invitation_id)
    _run(
        db,
        lambda: onboarding_checks.record_check(
            db, ctx.slug, code, check, ctx.user_id, note, evidence=evidence, called_number=called_number
        ),
    )
    return {"recorded": check}


@router.post("/{invitation_id}/checks-passed")
def checks_passed(invitation_id: int, db: Db, ctx: Checker) -> dict[str, Any]:
    code = _code(db, invitation_id)
    return _run(db, lambda: onboarding_checks.checks_passed(db, ctx.slug, code, ctx.user_id))


@router.post("/{invitation_id}/ask-more")
def ask_more(invitation_id: int, body: AskMore, db: Db, ctx: Checker) -> dict[str, Any]:
    return _run(db, lambda: onboarding.ask_more(db, ctx.slug, invitation_id, ctx.user_id, body.items, body.message))


@router.post("/{invitation_id}/reject")
def reject(invitation_id: int, body: Reject, db: Db, ctx: Checker) -> dict[str, Any]:
    return _run(db, lambda: onboarding.reject(db, invitation_id, ctx.user_id, body.reason))


@router.put("/{invitation_id}/details")
def edit(invitation_id: int, body: dict[str, Any], db: Db, ctx: Checker) -> dict[str, Any]:
    code = _code(db, invitation_id)
    return {"changed": _run(db, lambda: onboarding.edit(db, code, ctx.user_id, body))}
