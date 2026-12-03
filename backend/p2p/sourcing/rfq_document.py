"""The quotation request as a printable document (PDF), one per supplier asked.

Laid out like the purchase order (orders/document.py, whose `Pdf` this extends): the company's letterhead with its GSTIN
and logo when it has one, the two parties, the lines with what the supplier has to price, the commercial terms and how to
reply. Everything on the page is read from the RFQ as it is stored and from the item master, so the same RFQ always gives
the same page; nothing here computes a figure and no model writes a word.

The document of a supplier is rendered once, when the request is mailed to them, and kept (a reprint is those bytes);
before that it is drawn live, which is what the buyer's Preview shows. The wording of the conditions and of the reply
instructions lives here; the email's wording lives in sourcing/templates.py.
"""

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from io import BytesIO
from typing import Any
from urllib.parse import quote, urlencode

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from reportlab.platypus import Image, KeepTogether, SimpleDocTemplate, Table, TableStyle
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST
from p2p.formulas.money import format_qty
from p2p.formulas.orders import current_gst_rate
from p2p.orders.document import Pdf, supplier_address
from p2p.platform import files, labels, outbox, public_url, storage
from p2p.sourcing import line_scope, templates

log = logging.getLogger(__name__)

DOC_TYPE = "rfq_document"  # the stored document of one supplier's copy of the request
PDF_CONTENT_TYPE = "application/pdf"
LOGO_DOC_TYPE = "company_logo"  # the tenant's logo, when it has uploaded one
FOOTER = "System generated document"
DRAWING_KEYS = ("drawing_no", "drawing_number", "drawing", "spec_ref", "specification", "spec")

INSTRUCTIONS = (
    "Use {form} or attach your own quotation. Give the price, discount, GST rate, estimated delivery date and "
    "quantity offered for each line. Include payment days, validity and warranty. "
    "We compare total cost and terms. Any order will follow in writing."
)

CONDITIONS = (
    "This request is not an order and does not commit {company} to buy. We may split the quantities between suppliers, "
    "buy part of them only, or accept no quotation, without giving a reason. The prices, terms and any other "
    "information in this request are confidential and are given to you only to quote for it."
)


class RfqDocumentError(Exception):
    pass


@dataclass(frozen=True)
class Supplier:
    """What the page says about the supplier it is addressed to."""

    code: str
    name: str
    address: str
    gstin: str | None
    contact: str | None
    email: str | None


@dataclass(frozen=True)
class Delivery:
    name: str
    address: str
    gstin: str | None
    state: str


@dataclass(frozen=True)
class Invitation:
    header: templates.QuoteHeader
    delivery: Delivery
    company_gstin: str | None
    contact: str
    payment: str
    validity_days: str
    terms: tuple[str, ...]
    reply: str


# reportlab ships no type information, so its Canvas arrives as Any: the subclass carries a bare ignore.
class _FooterCanvas(canvas.Canvas):  # type: ignore[misc]
    """Draws the footer on every page, with the page count over the pages the document turned out to have: the count is
    only known at the end, so each page's state is kept and drawn in `save`."""

    def __init__(self, *args: Any, footer: str, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.footer_text = footer
        self._states: list[dict[str, Any]] = []

    def showPage(self) -> None:
        self._states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total = len(self._states)
        for state in self._states:
            self.__dict__.update(state)
            self._draw_footer(total)
            super().showPage()
        super().save()

    def _draw_footer(self, total: int) -> None:
        self.setFont("Helvetica", 7)
        self.setFillColorRGB(0.42, 0.42, 0.42)
        self.drawString(15 * mm, 10 * mm, self.footer_text)
        self.drawRightString(195 * mm, 10 * mm, f"Page {self.getPageNumber()} of {total}")


class RfqPdf(Pdf):
    """The order layout, plus what only a quotation request carries: the letterhead with our GSTIN and logo, and the
    numbered footer. Nothing of the order's own layout is changed."""

    # SimpleDocTemplate's frame has 6 pt of padding on both sides.
    TABLE_WIDTH = A4[0] - 30 * mm - 12

    def __init__(self, db: Session, *, gstin: str | None = None, logo: bytes | None = None) -> None:
        super().__init__(db)
        self.gstin = gstin
        self.logo = logo

    def letterhead(self, title: str, dated: str) -> None:
        """The company's logo (when it has one), name, address and GSTIN, then the document's title and dates."""
        name, address = (self.company[0], self.company[1]) if self.company else ("Our company", "")
        block = [self.p(name or "Our company", self.heading)]
        if address:
            block.append(self.p(address, self.small))
        if self.gstin:
            block.append(self.p(f"GSTIN {self.gstin}", self.small))
        if self.logo:
            self.add(_logo_table(self._logo_flowable(), block))
        else:
            self.add(*block)
        self.space(4)
        self.add(KeepTogether([self.p(title, ParagraphStyle("h2", parent=self.heading, fontSize=13)), self.p(dated)]))
        self.space(3)

    def _logo_flowable(self) -> Any:
        data = self.logo or b""
        width, height = ImageReader(BytesIO(data)).getSize()
        scale = min(37 * mm / width, 16 * mm / height)
        return Image(BytesIO(data), width=width * scale, height=height * scale)

    def parties(self, left: tuple[str, list[str]], right: tuple[str, list[str]]) -> None:
        boxes = [[self.p(label, self.bold), *(self.p(row) for row in rows if row)] for label, rows in (left, right)]
        self.add(self.table([boxes], (0.5, 0.5)))
        self.space(3)

    def table(self, rows: list[list[Any]], shares: tuple[float, ...], *, header: bool = False) -> Any:
        table = Table(rows, colWidths=[self.TABLE_WIDTH * share for share in shares],
                      repeatRows=int(header), splitInRow=1, hAlign="LEFT")  # fmt: skip
        table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("BOX", (0, 0), (-1, -1), 0.45, colors.HexColor("#b7c4d3")),
            ("INNERGRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#dce3eb")),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eaf0f6")),
        ]))  # fmt: skip
        return table

    def items(self, lines_: list[dict[str, Any]], place: str, *, combined: bool) -> None:
        heading = ParagraphStyle("item_heading", parent=self.small, fontName="Helvetica-Bold")
        number = ParagraphStyle("item_quantity", parent=self.small, alignment=TA_RIGHT)
        rows = [
            [
                self.p(label, heading)
                for label in ("Line", "Item and specification", "Qty / unit", "Needed by", "Deliver to")
            ]
        ]
        for ln in lines_:
            detail = [str(ln["description"] or "")]
            if ln["item_code"]:
                detail.append(str(ln["item_code"]))
            if combined and ln["request_no"]:
                detail.append(f"Request: {ln['request_no']}")
            if ln["specification"]:
                detail.append(f"Specification: {ln['specification']}")
            if ln["drawing"]:
                detail.append(f"Drawing/spec: {ln['drawing']}")
            if ln["gst_rate"] is not None:
                detail.append(f"GST {format_qty(ln['gst_rate'])}% extra")
            rows.append([
                self.p(ln["line_no"], self.small),
                self.p("\n".join(detail), self.small),
                self.p("\n".join(filter(None, (format_qty(ln["qty"]), ln["uom"]))), number),
                self.p(f"{ln['need_by']:%d %b %Y}" if ln["need_by"] else "", self.small),
                self.p(place, self.small),
            ])  # fmt: skip
        self.add(self.table(rows, (0.07, 0.49, 0.16, 0.12, 0.16), header=True))
        self.space(3)

    def build(self, title: str) -> bytes:
        # The parent's build gives no hook for a footer, so the page is set up here with the same margins it uses.
        buffer = BytesIO()
        SimpleDocTemplate(
            buffer, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm, bottomMargin=15 * mm,
            title=title, author=str(self.company[0]) if self.company else "",
        ).build(self.story, canvasmaker=_footer_canvas(FOOTER))  # fmt: skip
        return buffer.getvalue()


def _footer_canvas(footer: str) -> Any:
    return lambda *args, **kwargs: _FooterCanvas(*args, footer=footer, **kwargs)


def _logo_table(logo: Any, block: list[Any]) -> Any:
    table = Table([[logo, block]], colWidths=[43 * mm, RfqPdf.TABLE_WIDTH - 43 * mm], hAlign="LEFT")
    table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    return table


# ---- what the page is made of ------------------------------------------------------------------------------------


def _setting(db: Session, key: str, default: str) -> str:
    value = db.execute(text("select value from org_setting where key = :k"), {"k": key}).scalar()
    return str(value) if value not in (None, "") else default


def _tenant(db: Session) -> str:
    return outbox.tenant_of(db)


def _company_gstin(db: Session, place_gstin: str | None) -> str | None:
    """Our GSTIN: the company's default registration, else the delivery place's own."""
    default = db.execute(text("select gstin from gst_registration where is_default order by gstin limit 1")).scalar()
    return str(default or place_gstin or "") or None


def _logo(db: Session) -> bytes | None:
    """The tenant's logo when it has uploaded one (`company_logo`), else nothing: a missing logo never stops a page."""
    row = db.execute(
        text("select storage_key from document where doc_type = :t order by id desc limit 1"), {"t": LOGO_DOC_TYPE}
    ).first()
    if row is None:
        return None
    try:
        return storage.get_storage().get(_tenant(db), str(row[0]))
    except (storage.StorageError, RuntimeError):
        log.warning("the company logo could not be read; the request is drawn without it", exc_info=True)
        return None


def supplier(db: Session, rfq_no: str, supplier_code: str) -> Supplier:
    """The supplier a copy of the request goes to: name, address, GSTIN and the contact it was mailed to."""
    row = db.execute(
        text(
            "select s.code, coalesce(s.trade_name, s.legal_name), s.gstin, rs.email, "
            "(select c.name from supplier_contact c where c.supplier_code = s.code and c.email = rs.email "
            " order by c.is_primary desc nulls last, c.id limit 1) as contact "
            "from rfq_supplier rs join supplier s on s.code = rs.supplier_code "
            "where rs.rfq_no = :n and rs.supplier_code = :s"
        ),
        {"n": rfq_no, "s": supplier_code},
    ).first()
    if row is None:
        raise RfqDocumentError(f"{supplier_code} was not asked to quote on {rfq_no}")
    return Supplier(
        code=str(row[0]),
        name=str(row[1] or row[0]),
        address=supplier_address(db, supplier_code),
        gstin=str(row[2]) if row[2] else None,
        contact=str(row[4]) if row[4] else None,
        email=str(row[3]) if row[3] else None,
    )


def delivery_place(db: Session, rfq: dict[str, Any]) -> tuple[str, str, str | None]:
    """Where the goods go: the RFQ's delivery location, else its request's; name, address as one line, its GSTIN."""
    place = _delivery(db, rfq)
    return place.name, place.address, place.gstin


def _delivery(db: Session, rfq: dict[str, Any]) -> Delivery:
    row = db.execute(
        text(
            "select l.name, l.address, l.city, l.pincode, l.gstin, gs.code, gs.name, l.state_code "
            "from location l left join ref_gst_state gs on gs.code = coalesce(nullif(left(l.gstin, 2), ''), l.state_code) "
            "where l.code = coalesce("
            "cast(:loc as text), (select r.ship_to_location from request r where r.no = :req))"
        ),
        {"loc": rfq.get("delivery_location"), "req": rfq.get("request_no")},
    ).first()
    if row is None:
        return Delivery("as agreed", "", None, "To be confirmed")
    state_code = row[5] or (row[4][:2] if row[4] else row[7])
    state = f"{row[6]} ({state_code})" if row[6] else state_code
    return Delivery(str(row[0] or "as agreed"), ", ".join(str(x) for x in row[1:4] if x), row[4],
                    state or "To be confirmed")  # fmt: skip


def _buyer(db: Session, code: Any) -> tuple[str | None, str | None, str | None]:
    """Our buyer for this request: name, email and phone, or nothing when the RFQ names nobody."""
    if not code:
        return None, None, None
    row = db.execute(text("select name, email, phone from org_user where code = :c"), {"c": code}).first()
    if row is None:
        return None, None, None
    name, email, phone = row
    return name or None, email or None, phone or None


def revision(db: Session, rfq_no: str) -> int:
    """The initial invitation is revision 1. Each audited extension advances the revision, as on the portal."""
    return int(db.execute(
        text("select 1 + count(*) from audit_event where entity = 'rfq' and entity_id = :n and action = 'rfq.extend'"),
        {"n": rfq_no},
    ).scalar_one())  # fmt: skip


def quote_header(
    db: Session, rfq: dict[str, Any], supplier_code: str | None = None, *, delivery: Delivery | None = None
) -> templates.QuoteHeader:
    place = delivery or _delivery(db, rfq)
    city = db.execute(
        text("select a.city from supplier_address a join supplier s on s.code = a.supplier_code "
             "where s.code = :c and nullif(trim(a.city), '') is not null "
             "order by (a.gstin = s.gstin) desc nulls last, (a.type = 'registered') desc nulls last, a.id limit 1"),
        {"c": supplier_code},
    ).scalar() if supplier_code else None  # fmt: skip
    return templates.quote_header(
        {**rfq, "revision": rfq.get("revision") or revision(db, str(rfq["no"]))},
        place=place.name if place.name != "as agreed" else None,
        city=city,
        close_time=_setting(db, "rfq_close_time", templates.DEFAULT_CLOSE_TIME),
    )


def invitation(db: Session, rfq: dict[str, Any], supplier_code: str) -> Invitation:
    place = _delivery(db, rfq)
    name, email, phone = _buyer(db, rfq.get("buyer"))
    hints = urlencode({"company": _tenant(db), "supplier": supplier_code})
    link = public_url.url(f"/portal.html?{hints}#/rfqs/{quote(str(rfq['no']), safe='')}")
    packing = _setting(db, "rfq_packing_terms", "pack for transport and list any packing charge")
    warranty = _setting(db, "rfq_warranty_terms", "state the months covered")
    return Invitation(
        header=quote_header(db, rfq, supplier_code, delivery=place),
        delivery=place,
        company_gstin=_company_gstin(db, place.gstin),
        contact=", ".join(value for value in (name or "Procurement", email, phone) if value),
        payment=str(rfq.get("payment_terms_proposed") or payment_terms(db, supplier_code)),
        validity_days=_setting(db, "rfq_quote_validity_days", "30"),
        terms=tuple(term.format(packing=packing.rstrip("."), warranty=warranty.rstrip("."))
                    for term in templates.STANDARD_TERMS),
        reply=templates.REPLY.format(link=link),
    )  # fmt: skip


def drawing_ref(attributes: Any) -> str | None:
    """The drawing or specification reference an item carries in its `attributes` (a JSON object stored as text)."""
    if not attributes:
        return None
    try:
        found = json.loads(attributes) if isinstance(attributes, str) else dict(attributes)
    except (TypeError, ValueError):
        return None
    if not isinstance(found, dict):
        return None
    for key in DRAWING_KEYS:
        value = found.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def lines(db: Session, rfq_no: str, on: date, supplier_code: str | None = None) -> list[dict[str, Any]]:
    """The RFQ's lines with what the item master adds to them: its own description, its drawing and its GST rate. Both
    the PDF and the Excel form are made from this list, so the two name the lines the same way. Given a supplier, only
    the lines it is asked for (line_scope)."""
    out: list[dict[str, Any]] = []
    for row in db.execute(
        text(
            "select l.*, i.description as item_description, i.attributes, i.gst_rate_before, i.gst_rate_after, "
            "i.gst_rate_change_date from rfq_line l left join item i on i.code = l.item_code "
            "where l.rfq_no = :n order by l.line_no"
        ),
        {"n": rfq_no},
    ).mappings():
        found = dict(row)
        description = str(found["description"] or found["item_code"] or "")
        spec = str(found["item_description"] or "").strip()
        found["specification"] = spec if spec and spec != description else None
        found["drawing"] = drawing_ref(found["attributes"])
        found["gst_rate"] = current_gst_rate(
            found["gst_rate_before"], found["gst_rate_after"], found["gst_rate_change_date"], on
        )
        out.append(found)
    return line_scope.for_supplier(db, rfq_no, supplier_code, out) if supplier_code else out


def _rfq(db: Session, rfq_no: str) -> dict[str, Any]:
    found = db.execute(text("select * from rfq where no = :n"), {"n": rfq_no}).mappings().first()
    if found is None:
        raise RfqDocumentError(f"{rfq_no} does not exist")
    return dict(found)


# ---- the page ----------------------------------------------------------------------------------------------------


def rfq_document(
    db: Session,
    rfq_no: str,
    supplier_code: str,
    *,
    rfq: dict[str, Any] | None = None,
    details: Invitation | None = None,
) -> bytes:
    """The request as one supplier gets it."""
    rfq = rfq if rfq is not None else _rfq(db, rfq_no)
    who = supplier(db, rfq_no, supplier_code)
    details = details or invitation(db, rfq, supplier_code)
    place = details.delivery
    made = rfq["created_at"].astimezone(IST)
    lines_ = lines(db, rfq_no, made.date(), supplier_code)
    company = db.execute(text("select coalesce(short_name, legal_name) from company limit 1")).scalar() or "our company"

    doc = RfqPdf(db, gstin=details.company_gstin, logo=_logo(db))
    doc.letterhead(
        f"{labels.label(db, 'rfq').upper()} {rfq_no}",
        f"Date: {made:%d %b %Y}   |   Revision: {details.header.revision}   |   Quote by: {details.header.closing}",
    )
    doc.parties(
        (
            "To",
            [
                who.name,
                who.address,
                f"GSTIN {who.gstin}" if who.gstin else "",
                ", ".join(x for x in (who.contact, who.email) if x),
            ],
        ),
        (
            "Deliver to",
            [
                place.name,
                place.address,
                f"Buyer GSTIN {place.gstin or details.company_gstin or 'to be confirmed'}",
                f"Place of supply: {place.state}",
            ],
        ),
    )
    doc.add(
        doc.p(f"Our contact: {details.contact}"),
        doc.p(templates.VALIDITY.format(days=details.validity_days), doc.small),
    )
    doc.space(3)

    doc.items(lines_, place.name, combined=rfq["type"] == "combined")

    doc.add(
        doc.p(f"Incoterms 2020: {details.header.incoterms}"),
        doc.p(f"Delivery terms: {rfq.get('delivery_terms') or 'See the Incoterm above'}", doc.small),
        doc.p(f"Payment terms: {details.payment}. Confirm or state your proposed terms.", doc.small),
        doc.p("Standard purchase terms", doc.bold),
        doc.p("\n".join(details.terms), doc.small),
    )
    doc.space(4)
    doc.add(
        doc.p("How to reply", doc.bold),
        doc.p(details.reply, doc.small),
        doc.p(INSTRUCTIONS.format(form=f"{rfq_no}-quotation-form.xlsx"), doc.small),
    )
    doc.space(2)
    doc.add(doc.p("Conditions", doc.bold), doc.p(CONDITIONS.format(company=company), doc.small))
    return doc.build(f"Request for quotation {rfq_no} {supplier_code}")


def payment_terms(db: Session, supplier_code: str) -> str:
    """The terms the supplier is on, else the company's standard terms, else 'as agreed'."""
    row = db.execute(
        text(
            "select t.name, t.days from supplier s left join payment_terms t on t.code = s.payment_terms_code "
            "where s.code = :c"
        ),
        {"c": supplier_code},
    ).first()
    if row and row[0]:
        return f"{row[0]} ({row[1]} days)" if row[1] else str(row[0])
    standard = db.execute(text("select value from org_setting where key = 'default_payment_terms'")).scalar()
    return str(standard) if standard else "as agreed"


# ---- the copy that was mailed, and the one the buyer previews -----------------------------------------------------


@dataclass(frozen=True)
class Stored:
    id: int
    filename: str


def filename(rfq_no: str, supplier_code: str, version: int = 1) -> str:
    suffix = f"-rev{version}" if version > 1 else ""
    return f"{rfq_no}-{supplier_code}{suffix}.pdf"


def stored(db: Session, rfq_no: str, supplier_code: str, versions: Sequence[int] = (1,)) -> Stored | None:
    """The document of this supplier's copy of the request, when it has been mailed already."""
    row = db.execute(
        text(
            "select id, filename from document where doc_type = :t and linked_type = 'rfq' and linked_id = :n "
            "and filename = any(:names) order by id desc limit 1"
        ),
        {"t": DOC_TYPE, "n": rfq_no, "names": [filename(rfq_no, supplier_code, version) for version in versions]},
    ).first()
    return Stored(int(row[0]), str(row[1])) if row else None


def keep(db: Session, rfq_no: str, supplier_code: str, data: bytes | None = None, *, version: int = 1) -> int | None:
    """Keep this supplier's copy of the request and return the document id, so a reprint is the bytes it was sent (the
    caller commits). `data` is the page already drawn for the mail. None when the page cannot be made: the supplier still
    gets the Excel form and the email."""
    already = stored(db, rfq_no, supplier_code, (version,))
    if already is not None:
        return already.id
    if data is None:
        try:
            data = rfq_document(db, rfq_no, supplier_code)
        except Exception:  # noqa: BLE001 - a fault in the page must not stop the request going out
            log.warning("the request for %s with %s could not be drawn", rfq_no, supplier_code, exc_info=True)
            return None
    saved = files.save_file(
        db, _tenant(db), data, filename=filename(rfq_no, supplier_code, version), content_type=PDF_CONTENT_TYPE,
        doc_type=DOC_TYPE, uploaded_by=None, linked_type="rfq", linked_id=rfq_no, commit=False,
    )  # fmt: skip
    return saved.id


def document_bytes(db: Session, rfq_no: str, supplier_code: str) -> bytes:
    """What the supplier was sent once it was sent, else the request as it stands now (the buyer's Preview)."""
    already = stored(db, rfq_no, supplier_code, range(1, revision(db, rfq_no) + 1))
    if already is not None:
        try:
            return storage.get_storage().get(_tenant(db), str(_storage_key(db, already.id)))
        except (storage.StorageError, RuntimeError):
            log.warning("the stored request %s could not be read; it is drawn again", already.filename, exc_info=True)
    return rfq_document(db, rfq_no, supplier_code)


def _storage_key(db: Session, doc_id: int) -> str:
    return str(db.execute(text("select storage_key from document where id = :i"), {"i": doc_id}).scalar_one())
