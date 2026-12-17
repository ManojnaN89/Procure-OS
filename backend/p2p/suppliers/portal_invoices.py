"""Invoices a signed-in supplier sends through the portal, and what became of them.

An uploaded invoice is read like one mailed to the invoice mailbox: it becomes an invoice draft that AP checks and books
(nothing is booked by the upload itself). The upload is audited with the order the supplier chose, which is how the
portal lists it against that order.
"""

from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text

from p2p.ai_steps.gateway import Gateway
from p2p.formulas.calendar import IST
from p2p.invoices import reading
from p2p.platform import audit, files
from p2p.platform.supplier_portal_auth import PortalContext
from p2p.suppliers import portal

UPLOAD = "supplier_portal.invoice_upload"

# What the supplier is told about an invoice draft and a booked invoice (never the internal reason for a hold).
DRAFT_WORDS = {"pending": "with_accounts", "needs_person": "with_accounts", "dismissed": "returned"}
INVOICE_WORDS = {
    "blocked": "on_hold",
    "held": "on_hold",
    "approved": "approved",
    "part_paid": "part_paid",
    "paid": "paid",
    "cancelled": "returned",
}


def send(
    ctx: PortalContext, po_no: str, file: tuple[str, bytes], *, key: str, now: datetime, gateway: Gateway
) -> dict[str, Any]:
    """Store the supplier's invoice for one of its orders and read it into a draft for AP."""
    name, data = file
    if Path(name).suffix.lower() not in reading.SUPPORTED:
        raise portal.invalid("Upload the invoice as a PDF or an image (PNG, JPG, TIF or BMP)")
    if not data:
        raise portal.invalid("The file is empty")
    portal.order(ctx, po_no)  # one of this supplier's issued orders, else not found

    def write() -> dict[str, Any]:
        stored = files.save_file(
            ctx.db, ctx.tenant, data, filename=name, content_type=_content_type(name),
            doc_type="invoice_document", uploaded_by=None, linked_type="invoice_draft", linked_id=None,
        )  # fmt: skip
        draft_id = reading.read_document(
            ctx.db, ctx.tenant, data, name, source="upload", gateway=gateway, as_of=now.astimezone(IST).date(),
            document_id=stored.id, supplier_code=ctx.supplier, received_at=now,
        )  # fmt: skip
        audit.record(
            ctx.db, ctx.actor, UPLOAD, "invoice_draft", draft_id,
            after={"po_no": po_no, "document_id": stored.id, "file": name},
            rule_version=str(ctx.policy_version.revision),
        )  # fmt: skip
        return {"id": draft_id, "po_no": po_no, "status": "with_accounts"}

    return portal.replay(
        ctx.db, ctx.actor, f"invoice/{po_no}", key, [po_no, name], write,
        file=data, policy_revision=ctx.policy_version.revision,
    )  # fmt: skip


def _content_type(name: str) -> str:
    suffix = Path(name).suffix.lower()
    if suffix == ".pdf":
        return "application/pdf"
    return {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".tif": "image/tiff", ".tiff": "image/tiff"}.get(
        suffix, f"image/{suffix.lstrip('.')}"
    )


def for_order(ctx: PortalContext, po_no: str) -> list[dict[str, Any]]:
    """The supplier's invoices for one order: files it sent here, and invoices booked against the order however
    they came (mail, upload by AP), newest first."""
    portal.order(ctx, po_no)
    params = {"s": ctx.supplier, "po": po_no}
    sent = ctx.db.execute(
        text("""
            select d.id, d.filename, d.status, d.received_at, i.no as invoice, i.supplier_invoice_no,
                   i.status as invoice_status, i.total
            from audit_event a
            join invoice_draft d on d.id = cast(a.entity_id as bigint)
            left join invoice i on i.no = d.invoice_no and i.supplier_code = d.supplier_code
            where a.action = :upload and a.entity = 'invoice_draft' and a.after ->> 'po_no' = :po
              and d.supplier_code = :s
        """),
        {**params, "upload": UPLOAD},
    ).mappings()
    rows = [_row(r) for r in sent]
    booked = {row["invoice"] for row in rows if row["invoice"]}
    for r in ctx.db.execute(
        text("""
            select i.no as invoice, i.supplier_invoice_no, i.status as invoice_status, i.total, i.received_at,
                   null::text as filename, null::text as status, null::bigint as id
            from invoice i
            where i.supplier_code = :s and i.type = 'invoice'
              and exists (select 1 from invoice_line l where l.invoice_no = i.no and l.po_no = :po)
        """),
        params,
    ).mappings():
        if r["invoice"] not in booked:
            rows.append(_row(r))
    return sorted(rows, key=lambda row: row["received_at"] or date.min.isoformat(), reverse=True)


def _row(r: Any) -> dict[str, Any]:
    status = (
        INVOICE_WORDS.get(r["invoice_status"], "booked")
        if r["invoice"]
        else DRAFT_WORDS.get(r["status"], "with_accounts")
    )
    return {
        "id": r["id"],
        "file": r["filename"],
        "invoice": r["invoice"],
        "invoice_no": r["supplier_invoice_no"],
        "total": str(r["total"]) if r["total"] is not None else None,
        "status": status,
        "received_at": r["received_at"].isoformat() if r["received_at"] else None,
    }
