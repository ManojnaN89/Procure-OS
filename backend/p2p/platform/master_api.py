"""Supplier documents and contracts: adding, verifying, storing, pricing and activating; and what the master-data
screens read (items, their bills of materials, the places)."""

from collections.abc import Callable
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile as FormFile

from p2p.formulas.calendar import IST, business_now, business_today
from p2p.formulas.orders import current_gst_rate
from p2p.masters import bom_edit, bulk, categories, item_inventory, prospects, supplier_status, suppliers
from p2p.masters import documents_and_contracts as masters
from p2p.masters.importer import UPLOAD_TABLES
from p2p.masters.schema import upload_title
from p2p.platform import audit, erp_mode, files, ratelimit, routing
from p2p.platform.demand_api import confirmed_columns, uploaded_table
from p2p.platform.permissions import PermissionDenied, can, can_anywhere, reads, require, require_any
from p2p.platform.rows import rows as read_rows
from p2p.platform.sod import user as user_actor
from p2p.platform.supplier_portal_auth import PortalError, policy_for
from p2p.suppliers import portal_details

router = APIRouter(prefix="/api", tags=["masters"])
Db = Annotated[Session, Depends(routing.tenant_session)]
MasterImporter = Annotated[routing.TenantContext, Depends(require("admin.erp"))]
# the Planner of a company with no ERP adds and changes items and bills of materials by file (the Admin loads them all)
MasterFileUploader = Annotated[
    routing.TenantContext, Depends(require_any("admin.erp", "master.edit", what="load master data files"))
]
PLANNER_KINDS = ("item", "bom")


def _planner_only(db: Session, ctx: routing.TenantContext) -> bool:
    return not can(db, ctx.user_id, "admin.erp")


@router.get("/masters/imports/kinds")
def master_import_kinds(db: Db, ctx: MasterFileUploader) -> list[dict[str, str]]:
    kinds = [s for s in UPLOAD_TABLES.values() if not _planner_only(db, ctx) or s.name in PLANNER_KINDS]
    return [{"kind": s.name, "title": upload_title(s.name)} for s in kinds]


def _may_load_kind(db: Db, ctx: routing.TenantContext, kind: str) -> None:
    """The Planner loads items and bills only, and only where no ERP owns them: with an ERP they are read only here."""
    if not _planner_only(db, ctx):
        return
    if kind not in PLANNER_KINDS:
        raise HTTPException(403, "You may load items and bills of material only.")
    if erp_mode.has_erp(db):
        raise HTTPException(409, "Items and bills of material come from the ERP: change them there, not here.")


_BULK_SELECTIONS = TypeAdapter(dict[int, bulk.Selection])


@router.post("/masters/imports/bulk", dependencies=[ratelimit.limited("upload")])
async def upload_master_batch(request: Request, db: Db, ctx: MasterImporter, dry_run: bool = True) -> dict[str, Any]:
    """Check or apply the uploaded files. The signed-in company is the only source of mappings and records."""
    size = request.headers.get("content-length", "")
    if size.isascii() and size.isdecimal() and int(size) > bulk.MAX_TOTAL + 512 * 1024:
        raise HTTPException(413, "Choose files up to 75 MB in total.")
    async with request.form(max_files=bulk.MAX_FILES, max_fields=1, max_part_size=256 * 1024) as form:
        uploads = [
            (value.filename or "", value.file)
            for key, value in form.multi_items()
            if key == "files" and isinstance(value, FormFile)
        ]
        raw = form.get("selections", "{}")
        if not isinstance(raw, str):
            raise HTTPException(422, "Table and column selections must be a JSON object.")
        try:
            selections = _BULK_SELECTIONS.validate_json(raw)
        except ValidationError:
            raise HTTPException(422, "Choose a table and valid file columns for each selection.") from None
        with TemporaryDirectory() as folder:
            try:
                sources = await run_in_threadpool(bulk.stage, Path(folder), uploads)
                plan = await run_in_threadpool(
                    bulk.run, db, sources, selections, actor=user_actor(ctx.user_id), dry_run=dry_run
                )
            except bulk.BulkError as exc:
                raise HTTPException(exc.status, str(exc)) from None
    return {"dry_run": dry_run, "files": plan, "tables": master_import_kinds(db, ctx)}


@router.post("/masters/imports/{kind}", dependencies=[ratelimit.limited("upload")])
async def upload_master_file(
    kind: str,
    file: UploadFile,
    db: Db,
    ctx: MasterFileUploader,
    dry_run: bool = False,
    columns: Annotated[str | None, Form()] = None,
) -> dict[str, Any]:
    if (spec := UPLOAD_TABLES.get(kind)) is None:
        raise HTTPException(404, "Choose a master table from the list.")
    _may_load_kind(db, ctx, kind)
    confirmed = confirmed_columns(columns, dry_run=dry_run)
    async with uploaded_table(file) as (path, uploaded):
        try:
            report, matching = await run_in_threadpool(
                bulk.upload_file,
                db,
                path,
                spec,
                actor=user_actor(ctx.user_id),
                dry_run=dry_run,
                source_name=uploaded,
                confirmed=confirmed,
            )
        except bulk.BulkError as exc:
            raise HTTPException(exc.status, str(exc)) from None
    if matching.status == "invalid_file":
        raise HTTPException(422, matching.reason)
    return {
        "dry_run": dry_run,
        "file_name": uploaded,
        "column_matching": matching.view(),
        "mapping_version": matching.version,
        "loaded": report.loaded.get(kind, 0),
        "added": report.added.get(kind, 0),
        "changed": report.changed.get(kind, 0),
        "already_loaded": report.unchanged.get(kind, 0),
        "rejected": [{"line": p.line, "reason": p.reason} for p in report.rejected],
        "warnings": [p.reason for p in report.warnings],
    }


def _date(value: Any, field: str, *, required: bool = False) -> date | None:
    if value in (None, ""):
        if required:
            raise HTTPException(422, f"{field} is required")
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise HTTPException(422, f"{field} must be a date like 2026-11-20") from None


def _number(value: Any, field: str, *, required: bool = False) -> Decimal | None:
    if value in (None, ""):
        if required:
            raise HTTPException(422, f"{field} is required")
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise HTTPException(422, f"{field} is not a number") from None
    if not number.is_finite():
        raise HTTPException(422, f"{field} is not a number")
    return number


def _guard(call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return call()
    except masters.AwardActivationRefused as exc:
        raise HTTPException(exc.status, str(exc)) from None
    except masters.MasterError as exc:
        message = str(exc)
        if "does not exist" in message:
            raise HTTPException(404, message) from None
        raise HTTPException(403 if message.startswith("segregation") else 409, message) from None


@router.post("/vendors/{vendor_id}/documents")
def add_document(
    vendor_id: str,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("supplier.documents"))],
) -> dict[str, Any]:
    issued, expires = _date(payload.get("issued_on"), "issued_on"), _date(payload.get("expires_on"), "expires_on")
    return _guard(
        lambda: {
            "id": masters.add_document(
                db,
                vendor_id,
                str(payload.get("type") or ""),
                payload.get("number") or None,
                issued,
                expires,
                ctx.user_id,
            ),
            "verified": False,
        }
    )


@router.post("/vendors/{vendor_id}/documents/{doc_id}/verify")
def verify_document(
    vendor_id: str,
    doc_id: int,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("supplier.verify_docs"))],
) -> dict[str, Any]:
    verified = payload.get("verified", True) is not False

    def go() -> dict[str, Any]:
        masters.set_verified(db, vendor_id, doc_id, verified, ctx.user_id)
        return {"id": doc_id, "verified": verified}

    return _guard(go)


@router.post("/contracts")
def create_contract(
    payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("contract.manage"))]
) -> dict[str, Any]:
    try:
        data = {
            "supplier_code": str(payload["supplier_code"]),
            "type": payload.get("type") or "rate_contract",
            "valid_from": _date(payload.get("valid_from"), "valid_from", required=True),
            "valid_to": _date(payload.get("valid_to"), "valid_to"),
            "max_value": _number(payload.get("max_value"), "max_value"),
            "payment_terms_code": payload.get("payment_terms_code") or None,
            "delivery_terms": payload.get("delivery_terms") or None,
            "freight_terms": payload.get("freight_terms") or None,
            "warranty_months": payload.get("warranty_months") or None,
            "sla_text": payload.get("sla_text") or None,
        }
    except KeyError:
        raise HTTPException(422, "a contract needs a supplier_code and a valid_from date") from None
    return _guard(lambda: {"id": masters.create_contract(db, data, ctx.user_id), "status": "draft"})


@router.post("/contracts/{code}/prices")
def add_price(
    code: str,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("contract.manage"))],
) -> dict[str, Any]:
    try:
        data = {
            "item_code": str(payload["item_code"]),
            "price": _number(payload.get("price"), "price", required=True),
            "uom": payload.get("uom") or None,
            "min_qty": _number(payload.get("min_qty"), "min_qty"),
            "valid_from": _date(payload.get("valid_from"), "valid_from"),
            "valid_to": _date(payload.get("valid_to"), "valid_to"),
            "lead_days": int(payload["lead_days"]) if payload.get("lead_days") not in (None, "") else None,
            "location_code": payload.get("location_code") or None,
            "region_code": payload.get("region_code") or None,
        }
    except (KeyError, ValueError):
        raise HTTPException(422, "a price needs an item_code and a price") from None
    if data["location_code"] and data["region_code"]:
        raise HTTPException(422, "a price applies at one location or in one region, not both")
    for table, value in (("location", data["location_code"]), ("region", data["region_code"])):
        if value and db.execute(text(f"select 1 from {table} where code = :c"), {"c": value}).first() is None:  # noqa: S608
            raise HTTPException(422, f"there is no {table} {value}")
    return _guard(lambda: {"id": masters.add_price(db, code, data, ctx.user_id)})


@router.post("/contracts/{code}/activate")
def activate_contract(
    code: str, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("contract.activate"))]
) -> dict[str, Any]:
    def go() -> dict[str, Any]:
        masters.activate(db, code, ctx.user_id, today=business_today())
        return {"id": code, "status": "active"}

    return _guard(go)


@router.post("/contracts/{code}/versions/submit")
def submit_price_version(
    code: str, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("contract.manage"))]
) -> dict[str, Any]:
    """Send the draft prices of an active contract to be activated by someone else."""
    return _guard(lambda: {"proposal": masters.submit_version(db, code, ctx.user_id)})


@router.post("/contracts/{code}/versions/activate")
def activate_price_version(
    code: str,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("contract.activate"))],
) -> dict[str, Any]:
    def go() -> dict[str, Any]:
        try:
            return masters.activate_version(db, code, ctx.user_id, payload.get("note") or None)
        except PermissionDenied as exc:
            raise HTTPException(403, str(exc)) from None

    return _guard(go)


@router.post("/contracts/{code}/versions/withdraw")
def withdraw_price_version(
    code: str,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("contract.manage"))],
) -> dict[str, Any]:
    """The maker drops the draft prices (and the activation they wait for)."""
    return _guard(
        lambda: {"dropped": masters.withdraw_version(db, code, ctx.user_id, str(payload.get("reason") or ""))}
    )


@router.post("/contracts/{code}/versions/reject")
def reject_price_version(
    code: str,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("contract.activate"))],
) -> dict[str, Any]:
    reason = str(payload.get("reason") or "")
    return _guard(lambda: {"dropped": masters.withdraw_version(db, code, ctx.user_id, reason, rejected=True)})


# ---- supplier records: the onboarding form, edits and bank details ---------------------------------

SUPPLIER_FIELDS = (
    "legal_name", "trade_name", "legal_form", "pan", "gst_reg_type", "gstin", "msme_category", "udyam_no",
    "agreed_payment_days", "payment_terms_code", "contact_name", "email", "phone", "address", "city", "pincode",
    "account_no", "ifsc",
)  # fmt: skip
FILE_TYPES = (".pdf", ".png", ".jpg", ".jpeg")
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
SupplierVerifier = Annotated[routing.TenantContext, Depends(require(prospects.VERIFY))]
SupplierActivator = Annotated[routing.TenantContext, Depends(require(supplier_status.ACTIVATE))]
SupplierOnboarding = Annotated[routing.TenantContext, Depends(require_any(prospects.VERIFY, supplier_status.ACTIVATE))]


class SupplierSelection(BaseModel):
    supplier_codes: list[str] = Field(min_length=1)


class SupplierIdentityChecks(SupplierSelection):
    method: str
    note: str
    document_ids: list[int] = Field(default_factory=list)


class SupplierActivations(SupplierSelection):
    reason: str


@router.get("/supplier-onboarding/queue")
def supplier_onboarding_queue(db: Db, ctx: SupplierOnboarding, include_suppliers: bool = True) -> dict[str, Any]:
    return supplier_status.onboarding_queue(db, ctx.user_id, business_today(), include_suppliers=include_suppliers)


@router.post("/supplier-onboarding/verify")
def verify_suppliers(body: SupplierIdentityChecks, db: Db, ctx: SupplierVerifier) -> dict[str, Any]:
    try:
        results = prospects.check_many(
            db, body.supplier_codes, ctx.user_id, method=body.method, document_ids=body.document_ids, note=body.note
        )
    except prospects.ProspectError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return {"results": results}


@router.post("/supplier-onboarding/activate")
def activate_suppliers(body: SupplierActivations, db: Db, ctx: SupplierActivator) -> dict[str, Any]:
    try:
        results = supplier_status.activate_many(
            db, ctx.slug, body.supplier_codes, user_actor(ctx.user_id), body.reason, today=business_today()
        )
    except supplier_status.SupplierStatusError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return {"results": results}


def _supplier_call(call: Callable[[], dict[str, Any]], db: Session) -> dict[str, Any]:
    try:
        return call()
    except suppliers.SupplierError as exc:
        db.rollback()
        raise HTTPException(suppliers.http_status(exc), str(exc)) from None


@router.get("/payment-terms")
def payment_terms(db: Db, ctx: Ctx) -> list[dict[str, Any]]:
    rows = db.execute(text("select code, name, days, advance_pct from payment_terms order by days, code")).mappings()
    return [{"code": r["code"], "name": r["name"], "days": r["days"], "advance_pct": r["advance_pct"]} for r in rows]


@router.post("/vendors")
def create_vendor(
    payload: dict[str, Any], db: Db, ctx: Annotated[routing.TenantContext, Depends(require("supplier.propose"))]
) -> dict[str, Any]:
    """Save a new supplier as a draft. It cannot be used until its documents are verified and a person activates it."""
    bank = payload["bank"] if isinstance(payload.get("bank"), dict) else {}  # the onboarding screen nests the account
    data = {k: payload.get(k) for k in SUPPLIER_FIELDS if payload.get(k) not in (None, "")}
    data.update({k: v for k, v in bank.items() if k in ("account_no", "ifsc") and v})
    return _supplier_call(lambda: {"id": suppliers.create_supplier(db, data, ctx.user_id), "status": "draft"}, db)


@router.put("/vendors/{vendor_id}")
def update_vendor(
    vendor_id: str,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("supplier.propose"))],
) -> dict[str, Any]:
    data = {k: payload.get(k) for k in SUPPLIER_FIELDS if k in payload and k not in ("account_no", "ifsc")}
    return _supplier_call(
        lambda: {"id": vendor_id, "changed": suppliers.update_supplier(db, vendor_id, data, ctx.user_id)}, db
    )


@router.post("/vendors/{vendor_id}/bank", response_model=None)
async def change_vendor_bank(
    vendor_id: str,
    request: Request,
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("supplier.propose"))],
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=200)] = None,
) -> dict[str, Any] | JSONResponse:
    """Edit draft bank details or submit a change for Finance review."""
    try:
        proof = None
        if request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
            await run_in_threadpool(ratelimit.take, "upload", f"{ctx.slug}:{ctx.user_id}")
            version = await run_in_threadpool(policy_for, db, business_now().astimezone(IST).date())
            async with request.form(max_files=1) as form:
                payload = dict(form)
                if not isinstance(file := form.get("file"), FormFile):
                    raise HTTPException(422, "A proof file is required")
                proof = (file.filename or "", await file.read(version.policy.max_upload_bytes + 1))
        else:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise HTTPException(422, "Bank details are required")
        data = {name: payload.get(name) for name in ("account_no", "ifsc", "proof_type")}
        reason = str(payload.get("reason") or "")
        return await run_in_threadpool(
            _supplier_call,
            lambda: portal_details.submit_buyer_bank(
                db,
                ctx.slug,
                vendor_id,
                ctx.user_id,
                data,
                reason,
                key if key is not None else uuid4().hex,
                proof=proof,
            ),
            db,
        )
    except PortalError as exc:
        return JSONResponse({"detail": str(exc), "code": exc.code}, status_code=exc.status)
    except ValueError:
        raise HTTPException(422, "Invalid bank details") from None


@router.get("/vendors/{vendor_id}/profile", dependencies=[reads("suppliers")])
def vendor_profile(vendor_id: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    """What the edit form and the documents list need: the record as entered, the bank account (masked) and the files."""
    row = db.execute(text("select * from supplier where code = :c"), {"c": vendor_id}).mappings().first()
    if row is None:
        raise HTTPException(404, "Not found")
    contact = (
        db.execute(
            text(
                "select name, email, phone from supplier_contact where supplier_code = :c "
                "order by is_primary desc nulls last, id limit 1"
            ),
            {"c": vendor_id},
        )
        .mappings()
        .first()
    )
    address = (
        db.execute(
            text("select address, city, pincode from supplier_address where supplier_code = :c order by id limit 1"),
            {"c": vendor_id},
        )
        .mappings()
        .first()
    )
    bank = (
        db.execute(
            text(
                "select id, account_no, ifsc, coalesce(verified, false) as verified, submitted_by, verification_method, "
                "verified_at from supplier_bank_account where supplier_code = :c order by id limit 1"
            ),
            {"c": vendor_id},
        )
        .mappings()
        .first()
    )
    # the one who verifies sees the whole number to check it against the proof; everyone else sees the last four digits
    can_verify = (
        bank is not None
        and not bank["verified"]
        and bank["submitted_by"] != str(ctx.user_id)
        and suppliers.is_finance(db, ctx.user_id)
    )
    attached = db.execute(
        text(
            "select linked_id, id, filename from document where linked_type = 'supplier_document' and linked_id in "
            "(select id::text from supplier_document where supplier_code = :c) order by id"
        ),
        {"c": vendor_id},
    ).all()
    fields = {
        k: row[k]
        for k in (
            "legal_name", "trade_name", "legal_form", "pan", "gst_reg_type", "gstin", "msme_category", "udyam_no",
            "agreed_payment_days", "payment_terms_code",
        )
    }  # fmt: skip
    return {
        "id": vendor_id,
        "status": row["status"],
        "fields": {
            **fields,
            "contact_name": contact["name"] if contact else None,
            "email": contact["email"] if contact else None,
            "phone": contact["phone"] if contact else None,
            "address": address["address"] if address else None,
            "city": address["city"] if address else None,
            "pincode": address["pincode"] if address else None,
        },
        "frozen_fields": ["pan", "gstin", "gst_reg_type", "msme_category", "udyam_no"]
        if row["status"] != "draft"
        else [],
        "bank": None
        if bank is None
        else {
            "id": bank["id"],
            "account": suppliers.mask(bank["account_no"]),
            "ifsc": bank["ifsc"],
            "verified": bank["verified"],
            "method": bank["verification_method"],
            "verified_at": bank["verified_at"].isoformat() if bank["verified_at"] else None,
            **({"account_no": bank["account_no"]} if can_verify else {}),
        },  # fmt: skip
        "can_verify_bank": can_verify,
        "bank_methods": suppliers.verification_methods(db) if can_verify else [],
        "files": {str(a[0]): {"id": a[1], "filename": a[2]} for a in attached},
        "can_edit": can_anywhere(db, ctx.user_id, "supplier.propose"),
        "can_add_documents": can_anywhere(db, ctx.user_id, "supplier.documents"),
        "categories": categories.categories_of(db, vendor_id),
        "identity": prospects.identity(db, vendor_id),
    }


@router.post("/vendors/{vendor_id}/bank/{account_id}/verify", dependencies=[ratelimit.limited("upload")])
async def verify_vendor_bank(
    vendor_id: str,
    account_id: int,
    method: Annotated[str, Form()],
    file: UploadFile,
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("supplier.verify_bank"))],
) -> dict[str, Any]:
    """Finance verifies an unverified bank account: how it was checked and the proof (PDF or picture)."""
    name = file.filename or "file"
    if not name.lower().endswith(FILE_TYPES):
        raise HTTPException(422, "the proof must be a PDF, PNG or JPG file")
    data = await file.read(files.MAX_BYTES + 1)
    if len(data) > files.MAX_BYTES:
        raise HTTPException(413, "File is too large")
    proof = suppliers.Evidence(ctx.slug, data, name, file.content_type or "application/octet-stream")
    return _supplier_call(
        lambda: suppliers.verify_bank(db, vendor_id, account_id, method.strip(), proof, ctx.user_id), db
    )


@router.post(
    "/vendors/{vendor_id}/documents/{doc_id}/file", status_code=201, dependencies=[ratelimit.limited("upload")]
)
async def attach_document_file(
    vendor_id: str,
    doc_id: int,
    file: UploadFile,
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("supplier.documents"))],
) -> dict[str, Any]:
    """Keep the scan of a supplier document (PDF or picture) with the document record."""
    found = db.execute(
        text("select 1 from supplier_document where id = :i and supplier_code = :s"), {"i": doc_id, "s": vendor_id}
    ).first()
    if found is None:
        raise HTTPException(404, f"document {doc_id} of {vendor_id} does not exist")
    name = file.filename or "file"
    if not name.lower().endswith(FILE_TYPES):
        raise HTTPException(422, "a document scan must be a PDF, PNG or JPG file")
    data = await file.read(files.MAX_BYTES + 1)
    if len(data) > files.MAX_BYTES:
        raise HTTPException(413, "File is too large")
    saved = files.save_file(
        db, ctx.slug, data, filename=name, content_type=file.content_type or "application/octet-stream",
        doc_type="supplier_document", uploaded_by=ctx.user_id, linked_type="supplier_document", linked_id=str(doc_id),
    )  # fmt: skip
    audit.record(
        db,
        user_actor(ctx.user_id),
        "supplier.document_file",
        "supplier",
        vendor_id,
        after={"doc": doc_id, "file": saved.id},
    )
    db.commit()
    return {"id": saved.id, "filename": saved.filename}


# ---- master data the screens read: items, their bills of materials, the places -----------------------------

MasterView = Annotated[routing.TenantContext, Depends(require("master.view"))]
# the places are also what a request's ship-to list is drawn from, so a requester reads them
PlacesView = Annotated[
    routing.TenantContext, Depends(require_any("master.view", "request.create", "request.view_own", what="see places"))
]

_ITEM_FIELDS = (
    "i.code, i.name, i.description, i.category_code, c.name as category_name, i.kind, i.base_uom, i.purchase_uom, i.moq, "
    "i.standard_price, i.make_or_buy, i.hsn_sac, i.abc_class, i.gst_rate_before, i.gst_rate_after, "
    "i.gst_rate_change_date, i.low_level_code, i.lot_size_min, "
    "coalesce(il.lead_days_override, i.default_lead_days) as lead_days, "
    "il.safety_stock, coalesce((select sum(s.on_hand) from stock_level s where s.item_code = i.code "
    "and (:loc = '' or s.location_code = :loc)), 0) as on_hand, "
    "exists (select 1 from bom b where b.parent_item_code = i.code and b.status = 'active' "
    "and b.effective_from <= :today and (b.effective_to is null or b.effective_to >= :today)) as has_bom, "
    "i.batch_controlled, coalesce(c.certificate_required, false) as certificate_required, i.shelf_life_days"
)
_ITEM_FROM = (
    " from item i left join item_location il on il.item_code = i.code and il.location_code = :loc "
    "left join item_category c on c.code = i.category_code"
)


def _q4(value: Any) -> str | None:
    """A quantity as text with four places: a JSON number is a float, and a float is never a quantity."""
    return None if value is None else f"{Decimal(value):.4f}"


def _money(value: Any) -> str | None:
    return None if value is None else f"{Decimal(value):.2f}"


def _marked(row: Any, source: str | None, synced_at: str | None, today: date, *, prices: bool) -> dict[str, Any]:
    """One item as the screens read it. The platform-owned fields (GST rate, HSN, ABC class) are shown, not edited."""
    batch = bool(row["batch_controlled"])
    return {
        "code": row["code"],
        "name": row["name"],
        "description": row["description"],
        "category_code": row["category_code"],
        "category_name": row["category_name"],
        "kind": row["kind"],
        "base_uom": row["base_uom"],
        "purchase_uom": row["purchase_uom"],
        "moq": row["moq"],
        **({"standard_price": _money(row["standard_price"])} if prices else {}),
        "gst_rate": _money(
            current_gst_rate(row["gst_rate_before"], row["gst_rate_after"], row["gst_rate_change_date"], today)
        ),
        "hsn_sac": row["hsn_sac"],
        "abc_class": row["abc_class"],
        "make_or_buy": row["make_or_buy"],
        "lead_days": row["lead_days"],
        "lot_size_min": _q4(row["lot_size_min"]),
        "low_level_code": row["low_level_code"],
        "safety_stock": _q4(row["safety_stock"]),
        "on_hand": _q4(row["on_hand"]),
        "has_bom": row["has_bom"],
        # a certificate belongs to a batch, so a non-batch item never asks for one
        "batch_controlled": batch,
        "certificate_required": batch and bool(row["certificate_required"]),
        "shelf_life_days": None if row["shelf_life_days"] is None else int(row["shelf_life_days"]),
        "source": source,
        "synced_at": synced_at,
    }


def _plant(db: Session, location: str | None) -> str:
    """The place an item is looked at: the one asked for, else the first plant of the company; '' for none."""
    if location:
        return location
    row = db.execute(text("select code from location where type = 'plant' order by code limit 1")).first()
    return str(row[0]) if row else ""


def _erp_mark(db: Session) -> tuple[str | None, str | None]:
    """The source of the master data and when the ERP last synced."""
    row = db.execute(
        text(
            "select finished_at from erp_sync_run where status = 'done' and finished_at is not null "
            "order by finished_at desc limit 1"
        )
    ).first()
    return ("erp", row[0].isoformat()) if row else (None, None)


def _active_bom(db: Session, parent: str, today: date) -> Any:
    """The bill of materials in force today: active, started, not ended, the highest version."""
    return (
        db.execute(
            text(
                "select id, parent_item_code, version, status, effective_from, bom_type, batch_qty, yield_pct from bom "
                "where parent_item_code = :p and status = 'active' and effective_from <= :d "
                "and (effective_to is null or effective_to >= :d) order by version desc limit 1"
            ),
            {"p": parent, "d": today},
        )
        .mappings()
        .first()
    )


def _bom_tree(db: Session, parent: str, today: date) -> dict[str, Any] | None:
    """The parts of a parent, level by level (1 are its own components), as the planner reads them."""
    head = _active_bom(db, parent, today)
    if head is None:
        return None
    lines = _bom_lines(db, int(head["id"]), 1, frozenset({parent}), today)
    return {
        "parent_item_code": head["parent_item_code"],
        "version": head["version"],
        "status": head["status"],
        "effective_from": head["effective_from"],
        "bom_type": head["bom_type"],
        "batch_qty": _q4(head["batch_qty"]) if head["batch_qty"] else None,
        "yield_pct": _q4(head["yield_pct"]),
        "lines": lines,
    }


def _bom_lines(db: Session, bom_id: int, level: int, seen: frozenset[str], today: date) -> list[dict[str, Any]]:
    rows = db.execute(
        text(
            "select l.line_no, l.component_item_code, i.name as component_name, l.qty_per, l.uom, l.scrap_pct, "
            "i.make_or_buy from bom_line l left join item i on i.code = l.component_item_code "
            "where l.bom_id = :b order by l.line_no"
        ),
        {"b": bom_id},
    ).mappings()
    out: list[dict[str, Any]] = []
    for r in rows:
        component = str(r["component_item_code"])
        out.append(
            {
                "line_no": r["line_no"],
                "component_item_code": component,
                "component_name": r["component_name"],
                "qty_per": _q4(r["qty_per"]),
                "uom": r["uom"],
                "scrap_pct": _q4(r["scrap_pct"]),
                "make_or_buy": r["make_or_buy"],
                "level": level,
            }
        )
        if level < 10 and component not in seen:  # a part that is made shows what it is made of
            child = _active_bom(db, component, today)
            if child is not None:
                out.extend(_bom_lines(db, int(child["id"]), level + 1, seen | {component}, today))
    return out


@router.get("/masters/items")
def list_items(
    db: Db,
    ctx: MasterView,
    search: str | None = None,
    make_or_buy: str | None = None,
    location: str | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=200)] = 50,
    overview: bool = False,
    category: str | None = None,
    stocked: bool | None = None,
    below_reorder: bool = False,
) -> dict[str, Any]:
    """The item master: make or buy, lead time, usable stock, BOM, batch control and its certificate requirement."""
    today = business_today()
    place = (location or "") if overview else _plant(db, location)
    where = ["i.active is not false"]
    params: dict[str, Any] = {"loc": place, "today": today}
    if search:
        where.append("(i.code ilike :q or i.name ilike :q)")
        params["q"] = f"%{search}%"
    if make_or_buy:
        where.append("i.make_or_buy = :mb")
        params["mb"] = make_or_buy
    if category:
        where.append("i.category_code = :category")
        params["category"] = category
    directory = item_inventory.places_for(db, ctx.user_id) if overview else []
    places = [row["code"] for row in directory if location is None or row["code"] == location]
    cte = ""
    join = ""
    fields = _ITEM_FIELDS
    if overview:
        params["places"] = places
        cte = "with item_open_orders as (" + item_inventory.OPEN_ORDERS + ") "
        join = item_inventory.STOCK_JOIN
        fields += ", stock.*, coalesce(i.stocked, c.stocked, false) as stocked"
        if location:
            where.append("stock.place_count > 0")
        if stocked is not None:
            where.append("coalesce(i.stocked, c.stocked, false) = :stocked")
            params["stocked"] = stocked
        if below_reorder:
            where.append("stock.below_reorder")
    clause = " where " + " and ".join(where)
    count_join = join if location or below_reorder else ""
    count_sql = (cte if count_join else "") + "select count(*)" + _ITEM_FROM + count_join + clause
    total = int(db.execute(text(count_sql), params).scalar_one())
    source, synced_at = _erp_mark(db)
    found = (
        db.execute(
            text(cte + "select " + fields + _ITEM_FROM + join + clause + " order by i.code limit :size offset :offset"),
            {**params, "size": size, "offset": (page - 1) * size},
        )
        .mappings()
        .all()
    )
    prices = can_anywhere(db, ctx.user_id, "price.view")
    items = [_marked(r, source, synced_at, today, prices=prices) for r in found]
    if overview:
        suppliers = item_inventory.suppliers(db, [item["code"] for item in items], places, today) if items else {}
        for item, row in zip(items, found, strict=True):
            main = next(iter(suppliers.get(item["code"], [])), None)
            item.update(item_inventory.summary(row), main_supplier=main)
    return {
        "items": items,
        "total": total,
        "page": page,
        "size": size,
        **(
            {
                "plants": [place for place in directory if place["type"] == "plant"],
                "categories": read_rows(db, "select code, name from item_category order by name, code"),
            }
            if overview
            else {}
        ),
    }


@router.get("/masters/items/{code}")
def get_item(code: str, db: Db, ctx: MasterView, location: str | None = None, overview: bool = False) -> dict[str, Any]:
    """One item with the bill of materials in force, when it has one."""
    today = business_today()
    directory = item_inventory.places_for(db, ctx.user_id) if overview else []
    places = [place["code"] for place in directory]
    place = _plant(db, location)
    sql = "select " + _ITEM_FIELDS + _ITEM_FROM + " where i.code = :code"
    if overview:
        sql = (
            "with item_open_orders as (" + item_inventory.OPEN_ORDERS + ") "
            "select "
            + _ITEM_FIELDS
            + ", stock.*, coalesce(i.stocked, c.stocked, false) as stocked"
            + _ITEM_FROM
            + item_inventory.STOCK_JOIN
            + " where i.code = :code"
        )
    params = {"loc": (location or "") if overview else place, "today": today, "code": code, "places": places}
    row = db.execute(text(sql), params).mappings().first()
    if row is None:
        raise HTTPException(404, f"There is no item {code}.")
    source, synced_at = _erp_mark(db)
    prices = can_anywhere(db, ctx.user_id, "price.view")
    item = {**_marked(row, source, synced_at, today, prices=prices), "bom": _bom_tree(db, code, today)}
    if overview:
        related = item_inventory.suppliers(db, [code], places, today).get(code, [])
        deliveries = item_inventory.supplier_orders(db, code, places, today)
        item.update(item_inventory.summary(row), **item_inventory.activity(db, code, places, today))
        item["suppliers"] = [{**supplier, **deliveries.get(supplier["code"], {})} for supplier in related]
        item["planning_place"] = next((p for p in directory if p["code"] == place), None)
        if prices:
            price_places = [loc for loc in places if can(db, ctx.user_id, "price.view", location=loc)]
            item.update(item_inventory.prices(db, code, price_places, today))
    return item


@router.get("/masters/locations")
def list_locations(db: Db, ctx: PlacesView, stock: bool = True) -> list[dict[str, Any]]:
    """The places of the company: how many items are held there and how much, usable only; where they came from.
    `stock=false` leaves the two stock figures out (a caller that only names the places skips summing the stock)."""
    source, synced_at = _erp_mark(db)
    figures = (
        "(select count(*) from stock_level s where s.location_code = l.code) as items, "
        "coalesce((select sum(s.on_hand) from stock_level s where s.location_code = l.code), 0) as on_hand "
        if stock
        else "0 as items, 0 as on_hand "
    )
    rows = db.execute(
        text(
            "select l.code, l.name, l.type, l.city, l.state_code, " + figures + "from location l order by l.code"  # noqa: S608 - a fixed fragment
        )
    ).mappings()
    return [
        {
            "code": r["code"],
            "name": r["name"],
            "type": r["type"],
            "city": r["city"],
            "state_code": r["state_code"],
            **({"items": int(r["items"]), "on_hand_usably": _q4(r["on_hand"])} if stock else {}),
            "source": source,
            "synced_at": synced_at,
        }
        for r in rows
    ]


@router.get("/bom")
def list_boms(db: Db, ctx: MasterView) -> list[dict[str, Any]]:
    """Every parent item with its newest bill of materials (the version in force when it has one)."""
    source, synced_at = _erp_mark(db)
    rows = db.execute(
        text(
            "select distinct on (b.parent_item_code) b.parent_item_code, i.name as parent_name, b.version, "
            "b.status, b.effective_from, b.source, "
            "(select count(*) from bom_line l where l.bom_id = b.id) as lines "
            "from bom b left join item i on i.code = b.parent_item_code "
            "order by b.parent_item_code, b.version desc"
        )
    ).mappings()
    return [
        {
            "parent_item_code": r["parent_item_code"],
            "parent_name": r["parent_name"],
            "version": r["version"],
            "status": r["status"],
            "effective_from": r["effective_from"],
            "lines": int(r["lines"]),
            "source": r["source"] or source,
            "synced_at": synced_at,
        }
        for r in rows
    ]


@router.get("/bom/{parent_item_code}")
def get_bom(parent_item_code: str, db: Db, ctx: MasterView) -> dict[str, Any]:
    """The bill of materials of one parent in force today, its parts level by level."""
    tree = _bom_tree(db, parent_item_code, business_today())
    if tree is None:
        raise HTTPException(404, f"There is no bill of materials in force for {parent_item_code}.")
    return {**tree, **_bom_editable(db, ctx)}


def _bom_editable(db: Session, ctx: routing.TenantContext) -> dict[str, Any]:
    """Whether this person may change the bill here, and why not when they may not."""
    reason = bom_edit.read_only_reason(db)
    if reason is None and not can(db, ctx.user_id, "master.edit"):
        reason = "Only a person who may change items and bills of material (the Planner) changes a bill."
    return {"editable": reason is None, "read_only_reason": reason}


@router.get("/bom/{parent_item_code}/versions")
def bom_versions(parent_item_code: str, db: Db, ctx: MasterView) -> list[dict[str, Any]]:
    """Every version of one parent's bill, newest first: a change makes a new version and the old one stays."""
    return bom_edit.versions(db, parent_item_code)


class BomLineIn(BaseModel):
    line_no: int | None = None
    component_item_code: str
    qty_per: str
    scrap_pct: str = "0"


class BomChange(BaseModel):
    lines: list[BomLineIn]
    effective_from: date | None = None
    reason: str = ""


@router.put("/bom/{parent_item_code}")
def change_bom(
    parent_item_code: str,
    payload: BomChange,
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("master.edit"))],
) -> dict[str, Any]:
    """A new version of the bill from a date (today by default): quantities, scrap, components added or taken off.
    Refused where the ERP keeps the bills; the version before stays for history."""
    try:
        return bom_edit.save_version(
            db,
            user_actor(ctx.user_id),
            parent_item_code,
            [line.model_dump() for line in payload.lines],
            effective_from=payload.effective_from,
            reason=payload.reason,
        )
    except bom_edit.BomEditError as exc:
        db.rollback()
        raise HTTPException(exc.status, str(exc)) from None
