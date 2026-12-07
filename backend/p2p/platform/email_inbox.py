"""Recipient-scoped access to the tenant's sent mail."""

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from fastapi import HTTPException, Response
from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_now
from p2p.platform import audit, crypto, storage
from p2p.platform.sod import Actor

_RECIPIENT = """
    r.email_id = e.id and (
        (:kind = 'staff' and r.user_id = :principal) or
        (:kind = 'supplier' and r.supplier_code = :supplier and
            (not e.inbox_is_code or (r.contact_id = :contact and r.address = :address)))
    )
"""
_VISIBLE = f"""
    e.direction = 'out' and e.status = 'sent' and e.inbox_body is not null
    and exists (select 1 from email_inbox_recipient r where {_RECIPIENT})
"""  # noqa: S608 - the recipient predicate is fixed SQL
_PREVIEW = {"application/pdf", "image/gif", "image/jpeg", "image/png", "image/webp", "text/plain"}


@dataclass(frozen=True)
class Reader:
    kind: str
    principal: int
    actor: Actor
    supplier: str | None = None
    contact: int | None = None
    address: str | None = None

    def params(self) -> dict[str, Any]:
        return {
            "kind": self.kind, "principal": self.principal, "supplier": self.supplier,
            "contact": self.contact, "address": self.address,
        }  # fmt: skip


def _message(db: Session, reader: Reader, email_id: int) -> RowMapping:
    row = (
        db.execute(
            text(f"""
            select e.id, e.subject, e.from_addr, e.sent_at, e.linked_type, e.linked_id, e.status, e.inbox_body,
                seen.read_at is null as unread, e.attachment_ids,
                array(select distinct r.address from email_inbox_recipient r
                    where {_RECIPIENT} order by r.address) as recipients
            from email_message e
            left join email_inbox_read seen on seen.email_id = e.id
                and seen.principal_kind = :kind and seen.principal_id = :principal
            where e.id = :id and {_VISIBLE}
        """),  # noqa: S608 - visibility predicates are fixed
            {"id": email_id, **reader.params()},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise HTTPException(404, "Email not found")
    return row


def listing(db: Session, reader: Reader, q: str, before: int | None, limit: int) -> dict[str, Any]:
    cursor = _message(db, reader, before)["sent_at"] if before is not None else None
    rows = (
        db.execute(
            text(f"""
            select e.id, e.subject, e.from_addr, e.sent_at, e.linked_type, e.linked_id,
                jsonb_array_length(e.attachment_ids) as attachment_count, seen.read_at is null as unread
            from email_message e
            left join email_inbox_read seen on seen.email_id = e.id
                and seen.principal_kind = :kind and seen.principal_id = :principal
            where {_VISIBLE}
                and (cast(:before as integer) is null or (e.sent_at, e.id) < (cast(:cursor as timestamptz), :before))
                and (:q = '' or
                    strpos(lower(concat_ws(' ', e.subject, e.from_addr, e.linked_id, e.body_text)), lower(:q)) > 0)
            order by e.sent_at desc, e.id desc limit :limit
        """),  # noqa: S608 - visibility predicate is fixed
            {"q": q.strip(), "cursor": cursor, "before": before, "limit": limit + 1, **reader.params()},
        )
        .mappings()
        .all()
    )
    return {
        "items": [dict(row) for row in rows[:limit]],
        "next_before_id": rows[limit - 1]["id"] if len(rows) > limit else None,
    }


def _preview_type(content_type: str) -> str | None:
    media_type = content_type.partition(";")[0].strip().lower()
    return media_type if media_type in _PREVIEW else None


def detail(db: Session, reader: Reader, email_id: int) -> dict[str, Any]:
    message = dict(_message(db, reader, email_id))
    sealed = json.loads(crypto.decrypt(message.pop("inbox_body")))
    ids = message.pop("attachment_ids")
    docs = (
        db.execute(
            text("select id, filename, content_type, size from document where id = any(:ids) order by id"),
            {"ids": ids},
        )
        .mappings()
        .all()
        if ids
        else []
    )
    return {
        **message,
        "body_text": sealed["body"],
        "body_html": sealed.get("html"),
        "attachments": [{**doc, "previewable": bool(_preview_type(doc["content_type"]))} for doc in docs],
    }


def mark_read(db: Session, reader: Reader, email_id: int) -> None:
    _message(db, reader, email_id)
    changed = db.execute(
        text(
            "insert into email_inbox_read (email_id, principal_kind, principal_id, read_at) "
            "values (:id, :kind, :principal, :now) on conflict do nothing returning email_id"
        ),
        {"id": email_id, "kind": reader.kind, "principal": reader.principal, "now": business_now()},
    ).scalar_one_or_none()
    if changed is not None:
        audit.record(db, reader.actor, "email.read", "email_message", email_id)
    db.commit()


def attachment(db: Session, reader: Reader, tenant: str, email_id: int, file_id: int, *, preview: bool) -> Response:
    row = _message(db, reader, email_id)
    if file_id not in row["attachment_ids"]:
        raise HTTPException(404, "Attachment not found")
    doc = db.execute(
        text("select filename, content_type, storage_key from document where id = :id"), {"id": file_id}
    ).first()
    if doc is None:
        raise HTTPException(404, "Attachment not found")
    try:
        data = storage.get_storage().get(tenant, doc.storage_key)
    except storage.StorageError:
        raise HTTPException(404, "Attachment not found") from None
    media_type = _preview_type(doc.content_type) if preview else None
    if media_type == "application/pdf" and not data.startswith(b"%PDF-"):
        media_type = None
    disposition = "inline" if media_type else "attachment"
    return Response(
        data,
        media_type=media_type or "application/octet-stream",
        headers={
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(doc.filename, safe='')}",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
