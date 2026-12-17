"""Supplier controls (D61), API only: bank candidates entered by the buyer and made live by Finance, and supplier
activation by the configured role. The staff routes in `master_api` and `ui_api` call the same services; the
supplier portal (step 9) will enter candidates through `suppliers.submit_bank` with its own channel.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.masters import bank_proof, supplier_status, suppliers
from p2p.platform import files, ratelimit, routing
from p2p.platform.permissions import require, require_any
from p2p.platform.sod import user as user_actor

router = APIRouter(prefix="/api/suppliers", tags=["supplier controls"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Buyer = Annotated[routing.TenantContext, Depends(require("supplier.propose"))]
Finance = Annotated[routing.TenantContext, Depends(require("supplier.verify_bank"))]
Reader = Annotated[routing.TenantContext, Depends(require_any("supplier.verify_bank", "supplier.propose"))]
Activator = Annotated[routing.TenantContext, Depends(require("supplier.activate"))]
PROOF_TYPES = (".pdf", ".png", ".jpg", ".jpeg")


def _refused(exc: suppliers.SupplierError, db: Session) -> HTTPException:
    db.rollback()
    return HTTPException(suppliers.http_status(exc), str(exc))


async def _evidence(slug: str, upload: UploadFile | None) -> suppliers.Evidence | None:
    if upload is None:
        return None
    name = upload.filename or "file"
    if not name.lower().endswith(PROOF_TYPES):
        raise HTTPException(422, "the proof must be a PDF, PNG or JPG file")
    data = await upload.read(files.MAX_BYTES + 1)
    if len(data) > files.MAX_BYTES:
        raise HTTPException(413, "File is too large")
    if not data:
        raise HTTPException(422, "the proof file is empty")
    return suppliers.Evidence(slug, data, name, upload.content_type or "application/octet-stream")


@router.post("/{code}/bank-candidates", status_code=201, dependencies=[ratelimit.limited("upload")])
async def submit_candidate(
    code: str,
    db: Db,
    ctx: Buyer,
    account_no: Annotated[str, Form()],
    ifsc: Annotated[str, Form()],
    reason: Annotated[str, Form()],
    evidence: UploadFile | None = None,
) -> dict[str, Any]:
    """The buyer enters a new bank account: pending until Finance makes it live; the verified one is paid till then."""
    proof = await _evidence(ctx.slug, evidence)
    try:
        return suppliers.submit_bank(
            db, ctx.slug, code, user_actor(ctx.user_id), account_no, ifsc, reason, channel="staff", evidence=proof
        )
    except suppliers.SupplierError as exc:
        raise _refused(exc, db) from None


@router.post("/{code}/bank-candidates/{candidate_id}/verify", dependencies=[ratelimit.limited("upload")])
async def verify_candidate(
    code: str,
    candidate_id: int,
    db: Db,
    ctx: Finance,
    method: Annotated[str, Form()],
    evidence: UploadFile | None = None,
) -> dict[str, Any]:
    """Finance checks the candidate against a cancelled cheque or bank letter and makes it live, in one step."""
    proof = await _evidence(ctx.slug, evidence)
    try:
        return suppliers.verify_candidate(db, ctx.slug, code, candidate_id, ctx.user_id, method.strip(), evidence=proof)
    except suppliers.SupplierError as exc:
        raise _refused(exc, db) from None


@router.post("/{code}/bank-document", dependencies=[ratelimit.limited("upload")])
async def read_bank_document(
    code: str,
    db: Db,
    ctx: Reader,
    file: UploadFile | None = None,
    account_no: Annotated[str, Form()] = "",
    ifsc: Annotated[str, Form()] = "",
    holder_name: Annotated[str, Form()] = "",
    bank_name: Annotated[str, Form()] = "",
    branch: Annotated[str, Form()] = "",
) -> dict[str, Any]:
    """A cancelled cheque or bank letter (read here, never by a model) and/or typed details, as a draft the person
    confirms through the bank change: account, IFSC, holder, bank, branch, and the holder against the legal name."""
    proof = await _evidence(ctx.slug, file)
    typed = {
        "account_no": account_no,
        "ifsc": ifsc,
        "holder_name": holder_name,
        "bank_name": bank_name,
        "branch": branch,
    }
    try:
        return bank_proof.read_proof(
            db, code, proof.data if proof else None, proof.filename if proof else None, typed, ctx.user_id
        )
    except suppliers.SupplierError as exc:
        raise _refused(exc, db) from None


@router.post("/{code}/bank-candidates/{candidate_id}/document-check")
def check_candidate_document(code: str, candidate_id: int, db: Db, ctx: Finance) -> dict[str, Any]:
    """Finance: are the account and IFSC of a pending change on the document that came with it (yes or no)."""
    try:
        return bank_proof.check_candidate(db, ctx.slug, code, candidate_id, ctx.user_id)
    except suppliers.SupplierError as exc:
        raise _refused(exc, db) from None


@router.get("/{code}/bank-candidates")
def list_candidates(code: str, db: Db, ctx: Reader) -> dict[str, Any]:
    try:
        return {"candidates": suppliers.candidates(db, code)}
    except suppliers.SupplierError as exc:
        raise _refused(exc, db) from None


class Activation(BaseModel):
    reason: str = ""


@router.post("/{code}/activate")
def activate(code: str, body: Activation, db: Db, ctx: Activator) -> dict[str, Any]:
    """The configured activator makes a new supplier active in one audited step."""
    try:
        return supplier_status.activate(
            db, ctx.slug, code, user_actor(ctx.user_id), body.reason, today=business_today()
        )
    except supplier_status.SupplierStatusError as exc:
        db.rollback()
        raise HTTPException(exc.status, str(exc)) from None
