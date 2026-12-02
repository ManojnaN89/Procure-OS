"""The supplier document verification queue and its bulk write."""

from typing import Annotated, TypedDict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.masters import supplier_status
from p2p.platform import ratelimit, routing
from p2p.platform.permissions import require
from p2p.platform.sod import user
from p2p.sourcing import documents

router = APIRouter(prefix="/api/supplier-checks", tags=["suppliers"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Verifier = Annotated[routing.TenantContext, Depends(require(documents.VERIFY_PERMISSION))]


class SupplierCheck(TypedDict):
    code: str
    name: str
    status: str
    unverified_documents: int
    identity_checked: bool
    passes_check: bool
    ready_to_activate: bool


class VerifyDocuments(BaseModel):
    supplier_codes: list[str] = Field(min_length=1)
    method: str
    note: str = ""


@router.get("")
def new_supplier_checks(db: Db, ctx: Verifier) -> list[SupplierCheck]:
    suppliers = supplier_status.new_suppliers(db)
    if not suppliers:
        return []
    counts = dict(
        db.execute(
            text("""
            select supplier_code, count(*) from supplier_document
            where supplier_code = any(:codes) and verified is not true group by supplier_code
            """),
            {"codes": [supplier["id"] for supplier in suppliers]},
        )
        .tuples()
        .all()
    )
    today = business_today()
    result: list[SupplierCheck] = []
    for supplier in suppliers:
        code = supplier["id"]
        identity_checked = supplier["identity_checked"]
        passes_check = documents.check_supplier(db, code, today).ok
        result.append(
            {
                "code": code,
                "name": supplier["name"] or code,
                "status": supplier["status"],
                "unverified_documents": counts.get(code, 0),
                "identity_checked": identity_checked,
                "passes_check": passes_check,
                "ready_to_activate": identity_checked and passes_check,
            }
        )
    return result


@router.post("/verify-documents")
def verify_documents(body: VerifyDocuments, db: Db, ctx: Verifier) -> list[documents.VerificationResult]:
    ratelimit.take("upload", f"{ctx.slug}:{ctx.user_id}")
    try:
        return documents.verify_many(
            db, user(ctx.user_id), body.supplier_codes, method=body.method, note=body.note, today=business_today()
        )
    except documents.VerificationError as exc:
        raise HTTPException(422, str(exc)) from exc
