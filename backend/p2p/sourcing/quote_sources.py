"""Resolve source documents through the RFQ, quote or draft that owns them."""

from dataclasses import dataclass
from html import escape
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.sourcing.quote_preview import ReadingMarks


class SourceMissing(Exception):
    pass


@dataclass
class StoredFile:
    name: str
    key: str


@dataclass
class QuoteSource:
    id: str
    name: str
    stored: StoredFile | None = None
    preview: dict[str, Any] | None = None
    excerpt: str = ""
    marks: ReadingMarks | None = None


def _files(db: Session, ids: list[int], doc_type: str) -> dict[int, StoredFile]:
    if not ids:
        return {}
    return {
        row.id: StoredFile(row.filename, row.storage_key)
        for row in db.execute(
            text("select id, filename, storage_key from document where id = any(:ids) and doc_type = :kind"),
            {"ids": ids, "kind": doc_type},
        )
    }


def _email(db: Session, rfq: str, email_id: int, reading: dict[str, Any]) -> list[QuoteSource]:
    mail = (
        db.execute(
            text("""
            select subject, from_addr, body_text, raw_document_id, attachment_ids
            from email_message
            where id = :id and direction = 'in' and linked_type = 'rfq' and linked_id = :rfq
        """),
            {"id": email_id, "rfq": rfq},
        )
        .mappings()
        .first()
    )
    if mail is None:
        return []
    original = _files(db, [mail["raw_document_id"]], "email_raw") if mail["raw_document_id"] else {}
    marks = ReadingMarks.from_reading(reading)
    sources = [
        QuoteSource(
            "email",
            "Supplier email",
            original.get(mail["raw_document_id"]),
            {
                "type": "email",
                "subject": marks.html(mail["subject"] or ""),
                "sender": mail["from_addr"] or "",
                "html": marks.html(mail["body_text"] or ""),
            },
        )
    ]
    ids = [int(value) for value in (mail["attachment_ids"] or [])]
    attachments = _files(db, ids, "email_attachment")
    excerpts = reading.get("attachment_text", {})
    for identity in ids:
        if stored := attachments.get(identity):
            excerpt = marks.html(excerpts.get(str(identity), ""))
            sources.append(
                QuoteSource(
                    str(identity),
                    stored.name,
                    stored,
                    excerpt=excerpt if "<mark>" in excerpt else "",
                    marks=marks if str(identity) in excerpts or "attachment_text" not in reading else None,
                )
            )
    return sources


def _table(columns: dict[str, str], rows: list[dict[str, Any]]) -> str:
    def value(row: dict[str, Any], key: str) -> str:
        result = row.get(key)
        if isinstance(result, bool):
            return "Yes" if result else "No"
        return escape(str(result)) if result is not None else "—"

    headers = "".join(f'<th scope="col">{label}</th>' for label in columns.values())
    body = "".join("<tr>" + "".join(f"<td>{value(row, key)}</td>" for key in columns) + "</tr>" for row in rows)
    return f"<table><thead><tr>{headers}</tr></thead><tbody>{body}</tbody></table>"


def _form(
    columns: dict[str, str], lines: list[dict[str, Any]], terms: dict[str, Any], labels: dict[str, str]
) -> dict[str, Any]:
    facts = "".join(
        f"<dt>{label}</dt><dd>{escape(str(terms[key]))}</dd>"
        for key, label in labels.items()
        if terms.get(key) is not None
    )
    return {"type": "html", "html": f"<dl>{facts}</dl>{_table(columns, lines)}"}


def _portal(db: Session, rfq: str, quote: str, supplier: str) -> list[QuoteSource]:
    row = (
        db.execute(
            text("""
            select d.file_id, d.lines, d.valid_until, d.remarks
            from supplier_portal_quote_draft d join quote q
              on q.no = d.quote_id and q.rfq_no = d.rfq_no and q.supplier_code = d.supplier_code
            where d.rfq_no = :rfq and d.quote_id = :quote and d.supplier_code = :supplier and d.state = 'submitted'
            order by d.revision desc limit 1
        """),
            {"rfq": rfq, "quote": quote, "supplier": supplier},
        )
        .mappings()
        .first()
    )
    if row is None:
        return []
    columns = {
        "line_no": "Line",
        "qty": "Quantity",
        "unit_price": "Quoted unit price",
        "currency": "Currency",
        "gst_rate": "GST %",
        "price_includes_gst": "Includes GST",
        "delivery_on": "Delivery date",
    }
    preview = _form(columns, row["lines"], dict(row), {"valid_until": "Valid until", "remarks": "Remarks"})
    sources = [QuoteSource("submission", "Portal submission", preview=preview)]
    if row["file_id"] and (stored := _files(db, [row["file_id"]], "portal_quote").get(row["file_id"])):
        sources.append(QuoteSource(str(row["file_id"]), stored.name, stored))
    return sources


def _entered(db: Session, quote: dict[str, Any]) -> QuoteSource:
    rows = db.execute(
        text("""
            select l.rfq_line_no, r.description, l.qty, l.unit_price, l.discount_pct, l.gst_rate, l.delivery_days,
                   l.offered_brand, l.moq, l.deviation
            from quote_line l join rfq_line r on r.rfq_no = :rfq and r.line_no = l.rfq_line_no
            where l.quote_no = :quote order by l.rfq_line_no
        """),
        {"rfq": quote["rfq_no"], "quote": quote["no"]},
    ).mappings()
    columns = {
        "rfq_line_no": "Line",
        "description": "Item",
        "qty": "Quantity",
        "unit_price": "Unit price (INR)",
        "discount_pct": "Discount %",
        "gst_rate": "GST %",
        "delivery_days": "Delivery days",
        "offered_brand": "Brand",
        "moq": "Minimum order",
        "deviation": "Deviation",
    }
    terms = {
        "valid_until": "Valid until",
        "payment_terms_code": "Payment terms",
        "delivery_terms": "Delivery terms",
        "freight": "Freight (INR)",
        "packing_forwarding": "Packing (INR)",
        "warranty_months": "Warranty (months)",
        "deviations": "Deviations",
        "remarks": "Remarks",
    }
    return QuoteSource("entry", "Recorded quote", preview=_form(columns, [dict(row) for row in rows], quote, terms))


def for_supplier(db: Session, rfq: str, quote: str, supplier: str) -> list[QuoteSource]:
    sources = _portal(db, rfq, quote, supplier)
    if not sources:
        raise SourceMissing
    return sources


def for_quote(db: Session, rfq: str, quote: str) -> list[QuoteSource]:
    row = (
        db.execute(
            text("""
            select q.*, coalesce(q.email_id, (
                select d.email_id from quote_draft d
                where d.rfq_no = q.rfq_no and d.supplier_code = q.supplier_code
                  and (d.quote_no = q.no or q.document_ref = 'mail:' || d.email_id::text)
                order by d.id desc limit 1
            )) as source_email_id from quote q where q.no = :quote and q.rfq_no = :rfq
        """),
            {"quote": quote, "rfq": rfq},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise SourceMissing
    if row["channel"] == "portal":
        sources = _portal(db, rfq, quote, row["supplier_code"])
    elif row["source_email_id"]:
        sources = _email(db, rfq, row["source_email_id"], {})
    else:
        sources = []
    return sources or [_entered(db, dict(row))]


def for_draft(db: Session, rfq: str, draft: int) -> list[QuoteSource]:
    row = (
        db.execute(
            text("select email_id, reading from quote_draft where id = :id and rfq_no = :rfq"),
            {"id": draft, "rfq": rfq},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise SourceMissing
    sources = _email(db, rfq, row["email_id"], row["reading"] or {})
    if not sources:
        raise SourceMissing
    return sources
