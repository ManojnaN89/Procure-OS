"""Uploading and downloading files. Every file belongs to one tenant and is only served to a logged-in user of it."""

import hashlib
import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import audit, permissions, ratelimit, routing, storage
from p2p.platform.sod import user as user_actor

MAX_BYTES = 25 * 1024 * 1024

router = APIRouter(prefix="/api/files", tags=["files"])

# The screen group whose readers may download each kind of document; any other kind goes to whoever opens a record.
DOCUMENT_SCREEN = {
    "invoice_document": "invoices", "invoice_evidence": "invoices", "payment_evidence": "payments",
    "supplier_document": "suppliers", "bank_verification": "suppliers", "coa": "stock_read",
    "lot_certificate": "stock_read",
    "po_version": "orders_read", "email_raw": "orders_read", "email_attachment": "orders_read",
    "portal_quote": "quotations",
    "inspection_photo": "receiving",
}  # fmt: skip
# What a person may upload here; services store their own kinds (an invoice's PDF, a supplier's documents).
UPLOAD_TYPES = {"attachment", "invoice_evidence", "lot_certificate"}


class FileOut(BaseModel):
    id: int
    filename: str
    content_type: str
    size: int
    sha256: str


def safe_filename(name: str) -> str:
    """Keep the name readable but harmless in a header and on disk."""
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"[^\w.\- ]+", "_", name).strip(" .")
    return (name if name.strip("_. ") else "file")[:150]


def save_file(
    db: Session,
    tenant: str,
    data: bytes,
    *,
    filename: str,
    content_type: str,
    doc_type: str,
    uploaded_by: int | None,
    linked_type: str | None = None,
    linked_id: str | None = None,
    commit: bool = True,
) -> FileOut:
    """Store the bytes, add the document row and audit it. Used by the upload route and by services (email, parsing).
    `commit=False` leaves the row in the caller's transaction (the email outbox)."""
    if len(data) > MAX_BYTES:
        raise ValueError("file is too large")
    digest = hashlib.sha256(data).hexdigest()
    key = storage.get_storage().put(tenant, data)
    name = safe_filename(filename)
    doc_id = int(
        db.execute(
            text(
                "insert into document (doc_type, filename, content_type, size, sha256, storage_key, linked_type, linked_id, "
                "uploaded_by) values (:dt, :fn, :ct, :sz, :h, :k, :lt, :li, :u) returning id"
            ),
            {
                "dt": doc_type,
                "fn": name,
                "ct": content_type,
                "sz": len(data),
                "h": digest,
                "k": key,
                "lt": linked_type,
                "li": linked_id,
                "u": uploaded_by,
            },
        ).scalar_one()
    )
    actor = user_actor(uploaded_by) if uploaded_by is not None else audit.SYSTEM
    audit.record(
        db, actor, "file.upload", "document", doc_id, after={"filename": name, "size": len(data), "sha256": digest}
    )
    if commit:
        db.commit()
    return FileOut(id=doc_id, filename=name, content_type=content_type, size=len(data), sha256=digest)


@router.post("", status_code=201, dependencies=[ratelimit.limited("upload")])
async def upload(
    file: UploadFile,
    ctx: Annotated[routing.TenantContext, Depends(routing.tenant_context)],
    db: Annotated[Session, Depends(routing.tenant_session)],
    doc_type: str = "attachment",
) -> FileOut:
    if doc_type not in UPLOAD_TYPES:
        raise HTTPException(422, f"doc_type must be one of {', '.join(sorted(UPLOAD_TYPES))}")
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "File is too large")
    return save_file(
        db,
        ctx.slug,
        data,
        filename=file.filename or "file",
        content_type=file.content_type or "application/octet-stream",
        doc_type=doc_type,
        uploaded_by=ctx.user_id,
    )


def _may_read(db: Session, user_id: int, doc_type: str, linked_type: str | None, linked_id: str | None) -> None:
    """Someone else's file: the document's screen, and the record it is on as the track page would show it (a request
    of another location is refused). A file of no known kind and on no readable record is the uploader's alone."""
    from p2p.invoices import track  # noqa: PLC0415 - the track pages build on the email and file services

    screen = DOCUMENT_SCREEN.get(doc_type)
    if screen is not None:
        permissions.need_screen(db, user_id, screen)
    on_record = linked_type in track._READS and linked_id  # noqa: SLF001 - the record kinds the Reader knows
    if on_record and not track.Reader(db, user_id).can_read(str(linked_type), str(linked_id)):
        raise HTTPException(403, "You may not read the record this file belongs to")
    if screen is None and not on_record:
        if not linked_type:
            raise HTTPException(403, "Only the person who uploaded this file may download it")
        permissions.need_screen(db, user_id, "trace")


@router.get("/{file_id}")
def download(
    file_id: int,
    ctx: Annotated[routing.TenantContext, Depends(routing.tenant_context)],
    db: Annotated[Session, Depends(routing.tenant_session)],
) -> Response:
    row = db.execute(
        text("""
            select d.filename, d.content_type, d.storage_key, d.doc_type, d.uploaded_by, d.linked_type, d.linked_id,
                (
                    select e.linked_id from email_message e where d.linked_type = 'email' and e.message_id = d.linked_id
                    and e.direction = 'in' and e.linked_type = 'rfq' limit 1
                ) as rfq_reply
            from document d where d.id = :i
        """),
        {"i": file_id},
    ).first()
    if row is None or row.doc_type == "email_attachment_out":  # outgoing attachments are scoped by their email
        raise HTTPException(404, "File not found")
    if row.rfq_reply and row.doc_type in {"email_raw", "email_attachment"}:
        permissions.need_screen(db, ctx.user_id, "quotations")
        from p2p.invoices import track  # noqa: PLC0415 - the track pages build on the email and file services

        # and the RFQ itself, in the caller's locations and departments, as the assistant reads it
        if not track.Reader(db, ctx.user_id).has("rfq", str(row.rfq_reply), *permissions.SCREENS["quotations"]):
            raise HTTPException(403, "You may not read the record this file belongs to")
    elif row.uploaded_by != ctx.user_id:  # other readers need the screen and the record the document belongs to
        _may_read(db, ctx.user_id, row.doc_type, row.linked_type, row.linked_id)
    try:
        data = storage.get_storage().get(ctx.slug, row[2])
    except storage.StorageError:
        raise HTTPException(404, "File not found") from None
    return Response(
        data,
        media_type=row[1],
        headers={"Content-Disposition": f'attachment; filename="{row[0]}"', "X-Content-Type-Options": "nosniff"},
    )
