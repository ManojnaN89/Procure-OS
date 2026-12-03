"""Queues to review supplier documents and bank accounts."""

from typing import Annotated, TypedDict

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.formulas.suppliers import LABELS
from p2p.masters import prospects, supplier_status, suppliers
from p2p.platform import files, ratelimit, routing
from p2p.platform.permissions import can_anywhere, require, require_any
from p2p.platform.sod import user
from p2p.platform.supplier_controls_api import _evidence
from p2p.sourcing import documents

router = APIRouter(prefix="/api/supplier-checks", tags=["suppliers"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Verifier = Annotated[routing.TenantContext, Depends(require(documents.VERIFY_PERMISSION))]
Reviewer = Annotated[routing.TenantContext, Depends(require_any(documents.VERIFY_PERMISSION, supplier_status.ACTIVATE))]
Finance = Annotated[routing.TenantContext, Depends(require("supplier.verify_bank"))]
Setup = Annotated[
    routing.TenantContext,
    Depends(require_any("admin.settings", "admin.users", "admin.rules", "audit.view", "supplier.verify_bank")),
]


class SupplierCheck(TypedDict):
    code: str
    name: str
    status: str
    unverified_documents: int
    identity_checked: bool
    passes_check: bool
    ready_to_activate: bool
    can_check: bool
    can_activate: bool
    reasons: list[str]
    pan: str | None
    gstin: str | None
    bank: str
    documents: list[dict[str, str | bool | None]]


class VerifyDocuments(BaseModel):
    supplier_codes: list[str] = Field(min_length=1)
    method: str
    note: str = ""


@router.get("")
def new_supplier_checks(db: Db, ctx: Reviewer) -> list[SupplierCheck]:
    today = business_today()
    queue = supplier_status.onboarding_queue(db, ctx.user_id, today)
    allowed = can_anywhere(db, ctx.user_id, documents.VERIFY_PERMISSION)
    pending = supplier_status.new_suppliers(db) if allowed else queue["to_activate"]
    if not pending:
        return []
    params = {"codes": [row["id"] for row in pending]}
    facts = {
        row["code"]: row
        for row in db.execute(
            text("""
        select s.code, s.pan, s.gstin,
            exists(select 1 from supplier_bank_account b where b.supplier_code = s.code
                    and nullif(trim(b.account_no), '') is not null) as bank_loaded,
            exists(select 1 from supplier_bank_account b where b.supplier_code = s.code and b.verified
                    and nullif(trim(b.account_no), '') is not null) as bank_verified
        from supplier s where s.code = any(:codes)
        """),
            params,
        ).mappings()
    }
    by_supplier: dict[str, list[dict[str, str | bool | None]]] = {}
    for row in db.execute(
        text("""
        select supplier_code, doc_type, number, expires_on, verified from supplier_document
        where supplier_code = any(:codes) order by supplier_code, doc_type, id
        """),
        params,
    ).mappings():
        by_supplier.setdefault(row["supplier_code"], []).append(
            {
                "label": LABELS.get(row["doc_type"], row["doc_type"] or "Document"),
                "number": row["number"],
                "expires_on": row["expires_on"].isoformat() if row["expires_on"] else None,
                "verified": bool(row["verified"]),
            }
        )
    to_verify = {row["id"] for row in queue["to_verify"]}
    result: list[SupplierCheck] = []
    for supplier in pending:
        code = supplier["id"]
        identity_checked = supplier["identity_checked"]
        check = documents.check_supplier(db, code, today)
        fact = facts[code]
        result.append(
            {
                "code": code,
                "name": supplier["name"] or code,
                "status": supplier["status"],
                "unverified_documents": supplier["unverified_documents"],
                "identity_checked": identity_checked,
                "passes_check": check.ok,
                "ready_to_activate": identity_checked and check.ok,
                "can_check": code in to_verify,
                "can_activate": queue["can_activate"],
                "reasons": ([] if identity_checked else ["Identity check is due."]) + check.blocking,
                "pan": fact["pan"] if allowed else None,
                "gstin": fact["gstin"] if allowed else None,
                "bank": "Verified"
                if fact["bank_verified"]
                else "Finance to verify"
                if fact["bank_loaded"]
                else "No bank account loaded",
                "documents": by_supplier.get(code, []),
            }
        )
    return result


@router.post("/verify")
def verify_supplier_checks(body: VerifyDocuments, db: Db, ctx: Verifier) -> list[dict[str, object]]:
    """Record the selected suppliers' identity and document checks with one method and note."""
    ratelimit.take("upload", f"{ctx.slug}:{ctx.user_id}")
    method, note = body.method.strip(), body.note.strip()
    if not method or not note:
        raise HTTPException(422, "Enter a verification method and what you checked.")
    pending = {row["id"]: row for row in supplier_status.new_suppliers(db)}
    excluded = prospects.verification_exclusions(db, ctx.user_id)
    results: list[dict[str, object]] = []
    for code in dict.fromkeys(body.supplier_codes):
        if code not in pending:
            results.append(
                {
                    "supplier_code": code,
                    "status": "refused",
                    "reason": "This supplier is no longer waiting for onboarding checks.",
                }
            )
            continue
        if code in excluded:
            results.append(
                {"supplier_code": code, "status": "refused", "reason": "Another person must check this supplier."}
            )
            continue
        if not pending[code]["identity_checked"]:
            identity = prospects.check_many(db, [code], ctx.user_id, method=method, document_ids=[], note=note)[0]
            if identity["status"] == "refused":
                results.append(identity)
                continue
        verified = documents.verify_many(
            db, user(ctx.user_id), [code], method=method, note=note, today=business_today()
        )[0]
        results.append({**verified, "status": "checked"})
    return results


@router.post("/verify-documents")
def verify_documents(body: VerifyDocuments, db: Db, ctx: Verifier) -> list[documents.VerificationResult]:
    ratelimit.take("upload", f"{ctx.slug}:{ctx.user_id}")
    try:
        return documents.verify_many(
            db, user(ctx.user_id), body.supplier_codes, method=body.method, note=body.note, today=business_today()
        )
    except documents.VerificationError as exc:
        raise HTTPException(422, str(exc)) from exc


class BankQueue(TypedDict):
    accounts: list[suppliers.PendingBank]
    methods: list[str]
    max_selected: int


@router.get("/bank-summary")
def bank_summary(db: Db, ctx: Setup) -> dict[str, int]:
    total, missing = db.execute(
        text("""
        with loaded as (select supplier_code from supplier_bank_account where nullif(trim(account_no), '') is not null)
        select (select count(*) from loaded), count(*) from supplier s
        where not exists(select 1 from loaded b where b.supplier_code = s.code)
        """)
    ).one()
    return {"count": suppliers.bank_verification_count(db), "loaded": total, "missing": missing}


@router.get("/bank-accounts")
def bank_accounts(db: Db, ctx: Finance) -> BankQueue:
    try:
        accounts = suppliers.pending_bank_verifications(db, ctx.user_id)
    except suppliers.SupplierError as exc:
        raise HTTPException(suppliers.http_status(exc), str(exc)) from exc
    return {
        "accounts": accounts,
        "methods": suppliers.verification_methods(db),
        "max_selected": suppliers.MAX_BANK_BATCH,
    }


@router.post("/verify-banks", dependencies=[ratelimit.limited("upload")])
async def verify_banks(
    db: Db,
    ctx: Finance,
    method: Annotated[str, Form()],
    codes: Annotated[list[str], Form()],
    account_ids: Annotated[list[int], Form()],
    revisions: Annotated[list[str], Form()],
    proofs: Annotated[list[UploadFile], File()],
    note: Annotated[str, Form(max_length=1000)] = "",
) -> list[suppliers.BankVerificationResult]:
    if not suppliers.is_finance(db, ctx.user_id):
        raise HTTPException(403, "Only Finance verifies supplier bank accounts.")
    size = len(account_ids)
    if not (size == len(codes) == len(revisions) == len(proofs) and 1 <= size <= suppliers.MAX_BANK_BATCH):
        raise HTTPException(422, "Choose accounts and attach one proof for each.")
    entries = []
    total = 0
    for code, account_id, revision, upload in zip(codes, account_ids, revisions, proofs, strict=True):
        proof = await _evidence(ctx.slug, upload)
        if proof is None:
            raise HTTPException(422, "Attach proof for each selected account.")
        total += len(proof.data)
        if total > files.MAX_BYTES:
            raise HTTPException(413, "The proofs are too large together. Verify fewer accounts at a time.")
        entries.append(suppliers.BankVerification(code, account_id, revision, proof))
    try:
        return suppliers.verify_banks(db, entries, method.strip(), ctx.user_id, note=note.strip())
    except suppliers.SupplierError as exc:
        db.rollback()
        raise HTTPException(suppliers.http_status(exc), str(exc)) from exc
