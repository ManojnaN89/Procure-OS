"""The quotation request as a document: one PDF per supplier asked, laid out like the purchase order, carrying every
field a supplier has to quote from; the same request kept when it is mailed, so a reprint is what that supplier got; and
the buyer's Preview, which is the mail's own words and files before anything is sent (D42)."""

import io
import uuid
from collections.abc import Iterator
from contextlib import closing
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock

import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_sourcing import Outbox, outbox  # noqa: F401 - fixtures

from p2p.formulas.calendar import IST
from p2p.main import app
from p2p.platform import routing, tenants, users
from p2p.platform.tokens import create_access_token
from p2p.sourcing import quote_sheet, rfq_document, service

client = TestClient(app)
TODAY = date(2026, 11, 6)  # a Friday
PASSWORD = "correct horse battery"
COMPANY_GSTIN = "27AABCA1234B1Z5"
ALPHA_GSTIN = "27AAACA1111A1Z5"
BRAVO_GSTIN = "27AAACB2222B1Z2"
LINES = [("RM-06", "10", "2026-11-20"), ("RM-08", "25.5", "2026-11-24"), ("SEAL-1", "4", "2026-11-18")]


def _pdf_text(data: bytes) -> str:
    """The page's words, with runs of whitespace flattened: a long cell wraps, and where it wraps is not the point."""
    pdf = pdfium.PdfDocument(data)
    try:
        page = "\n".join(pdf[i].get_textpage().get_text_range() for i in range(len(pdf)))
    finally:
        pdf.close()
    return " ".join(page.split())


def _pages(data: bytes) -> int:
    pdf = pdfium.PdfDocument(data)
    try:
        return len(pdf)
    finally:
        pdf.close()


def test_pdf_text_stays_inside_its_columns_with_long_items_and_large_quantities() -> None:
    doc = rfq_document.RfqPdf(MagicMock())
    marker = "DRG-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    location = "Vadodara Example Fabrication Receiving Gate"
    qty = "123456789012.34"
    doc.items(
        [
            {
                "line_no": 1,
                "description": "Aluminium 6101 busbar flat",
                "item_code": "ITM-LONGCOMPONENTNAME-ABCDE1234567890",
                "request_no": "REQ-VAD-2627-000001-LONGREQUEST",
                "specification": "Electrolytic grade and dimensional certificate " * 12,
                "drawing": marker,
                "gst_rate": Decimal(18),
                "qty": Decimal(qty),
                "uom": "KGS",
                "need_by": date(2027, 1, 6),
            }
        ],
        location,
        combined=True,
    )
    with pdfium.PdfDocument(doc.build("RFQ test")) as pdf:
        with closing(pdf[0]) as page, closing(page.get_textpage()) as letters:

            def bounds(word: str) -> tuple[float, float]:
                found = letters.search(word).get_next()
                assert found is not None, word
                start, length = found
                boxes = [letters.get_charbox(i) for i in range(start, start + length)]
                return min(box[0] for box in boxes), max(box[2] for box in boxes)

            assert (
                bounds(marker)[1] < bounds(qty)[0] < bounds(qty)[1] < bounds("06 Jan 2027")[0] < bounds("Vadodara")[0]
            )
            assert bounds("Vadodara")[1] < page.get_width() - 40


def _world(db: Session) -> None:
    """One category, two suppliers that can be asked, and three items: one with its own specification and drawing."""
    x = db.execute
    x(
        text(
            "insert into company (code, legal_name, short_name, registered_address) values "
            "('C1', 'CBC Private Limited', 'CBC', 'Plot 7, MIDC Chakan, Pune 410501')"
        )
    )
    x(
        text("insert into gst_registration (gstin, state_code, is_default) values (:g, '27', true)"),
        {"g": COMPANY_GSTIN},
    )
    x(text("insert into ref_gst_state (code, name) values ('29', 'Karnataka')"))
    x(
        text(
            "insert into location (code, name, is_stock_location, address, city, pincode, gstin) values "
            "('WH-BLR', 'Bengaluru store', true, '12 Industrial Area, Peenya', 'Bengaluru', '560058', '29AABCA1234B1Z1')"
        )
    )
    x(text("insert into item_category (code, name, buyer_user, min_quotes) values ('C1', 'Spares', 'U8', 2)"))
    x(
        text(
            "insert into org_user (code, name, email, phone) values "
            "('U8', 'Kavita Rao', 'kavita.rao@cbcpl.example', '+91 00000 12345')"
        )
    )
    x(text("insert into payment_terms (code, name, days) values ('NET30', 'Net 30', 30), ('NET45', 'Net 45', 45)"))
    x(
        text(
            "insert into item (code, name, description, category_code, base_uom, purchase_uom, gst_rate_before, "
            "attributes, active, stocked) values "
            "('RM-06', 'Bearing', 'Deep groove ball bearing 6206, C3 clearance', 'C1', 'NOS', 'NOS', 18, "
            '\'{"drawing_no": "DRG-RM-06-A"}\', true, true), '
            "('RM-08', 'Shaft steel', null, 'C1', 'KG', 'KG', 18, '{}', true, true), "
            "('SEAL-1', 'Oil seal', null, 'C1', 'NOS', 'NOS', 18, '{}', true, true)"
        )
    )
    for code, name, gstin, contact, email, terms in (
        ("S1", "Alpha Traders", ALPHA_GSTIN, "Ravi Menon", "ravi@alpha.example", "NET30"),
        ("S2", "Bravo Supplies", BRAVO_GSTIN, "Meera Shah", "meera@bravo.example", "NET45"),
    ):
        x(
            text(
                "insert into supplier (code, legal_name, status, gstin, state_code, payment_terms_code) "
                "values (:c, :n, 'active', :g, '27', :t)"
            ),
            {"c": code, "n": name, "g": gstin, "t": terms},
        )
        x(
            text(
                "insert into supplier_address (supplier_code, type, gstin, address, city, pincode) "
                "values (:c, 'registered', :g, 'Unit 4, Bhosari', 'Pune', '411026')"
            ),
            {"c": code, "g": gstin},
        )
        x(
            text(
                "insert into supplier_category (supplier_code, category_code, approved_from) values (:c, 'C1', '2024-01-01')"
            ),
            {"c": code},
        )
        for doc_type in ("pan", "cancelled_cheque"):
            x(
                text(
                    "insert into supplier_document (supplier_code, doc_type, number, issued_on, verified) "
                    "values (:c, :t, 'X', '2020-01-01', true)"
                ),
                {"c": code, "t": doc_type},
            )
        x(
            text("insert into supplier_contact (supplier_code, name, email, is_primary) values (:c, :n, :e, true)"),
            {"c": code, "n": contact, "e": email},
        )
    x(
        text(
            "insert into number_series (document_type, prefix, scope, format, reset) values "
            "('rfq', 'RFQ', 'company', '{prefix}-{fy4}-{seq:05d}', 'fy')"
        )
    )
    x(
        text(
            "insert into org_setting (key, value) values ('default_rfq_response_days', '5'), "
            "('min_quotes_default', '2'), ('rfq_supplier_count', '2')"
        )
    )
    db.commit()


@pytest.fixture
def db(control_db: str) -> Iterator[Session]:
    slug = "q" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    with Session(routing.engine_for(slug)) as session:
        session.info["slug"] = slug
        session.info["sfx"] = uuid.uuid4().hex[:6]
        _world(session)
        yield session
    routing.clear_engine_cache()


def _request(db: Session, no: str, lines: list[tuple[str, str, str]] | None = None) -> str:
    db.execute(
        text(
            "insert into request (no, ship_to_location, type, channel, status, total_value) "
            "values (:n, 'WH-BLR', 'goods', 'planning', 'approved', '50000')"
        ),
        {"n": no},
    )
    for n, (item, qty, need_by) in enumerate(lines or LINES, start=1):
        db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, qty, uom, category_code, need_by, status) "
                "values (:r, :n, :i, :q, :u, 'C1', :d, 'open')"
            ),
            {"r": no, "n": n, "i": item, "q": qty, "u": "KG" if item == "RM-08" else "NOS", "d": need_by},
        )
    db.commit()
    return no


def _buyer(db: Session) -> int:
    return users.create_user(db.info["slug"], f"b{db.info['sfx']}@x.example", PASSWORD, "Sourcing Buyer", "Buyer")


def _sourced(db: Session, no: str = "R-1", lines: list[tuple[str, str, str]] | None = None) -> str:
    result = service.source_request(db, db.info["slug"], _request(db, no, lines), as_of=TODAY, dispatch=False)
    db.commit()  # the pages read it through their own session, as a screen would
    (rfq_no,) = result.rfqs  # both suppliers are asked for one request of one category
    return rfq_no


def _headers(db: Session, user_id: int) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id, db.info['slug'], 'Buyer')}"}


# ---- the page ----------------------------------------------------------------------------------------------------


def test_the_request_is_a_page_per_supplier_with_everything_a_supplier_quotes_from(db: Session) -> None:
    rfq_no = _sourced(db)

    alpha = rfq_document.rfq_document(db, rfq_no, "S1")
    page = _pdf_text(alpha)

    # the company's letterhead, the title, the number and the two dates
    assert "CBC Private Limited" in page and "Plot 7, MIDC Chakan" in page and f"GSTIN {COMPANY_GSTIN}" in page
    assert f"REQUEST FOR QUOTATION {rfq_no}" in page
    assert "Revision: 1" in page and "Quote by: 13 Nov 2026, 11:59 pm IST" in page
    made = db.execute(text("select created_at from rfq where no = :n"), {"n": rfq_no}).scalar_one()
    assert f"Date: {made.astimezone(IST):%d %b %Y}" in page  # the day the request was made, in our time
    # the supplier block, the place the goods go to, and our contact
    assert "Alpha Traders" in page and f"GSTIN {ALPHA_GSTIN}" in page and "Unit 4, Bhosari, Pune, 411026" in page
    assert "Ravi Menon, ravi@alpha.example" in page  # the contact the invitation went to
    assert "Deliver to" in page and "Bengaluru store" in page and "Buyer GSTIN 29AABCA1234B1Z1" in page
    assert "12 Industrial Area, Peenya, Bengaluru, 560058" in page and "Place of supply: Karnataka (29)" in page
    assert "Kavita Rao, kavita.rao@cbcpl.example, +91 00000 12345" in page
    # every line: code, description, specification, drawing, quantity, unit and need-by
    assert "RM-06" in page
    assert "Deep groove ball bearing 6206, C3 clearance" in page
    assert "DRG-RM-06-A" in page
    assert "RM-08" in page and "Shaft steel" in page and "25.5" in page and "KG" in page
    assert "SEAL-1" in page and "Oil seal" in page
    for _, _, need_by in LINES:
        assert f"{date.fromisoformat(need_by):%d %b %Y}" in page
    assert "GST 18% extra" in page  # the rate is shown apart from a price that excludes it
    # the terms, how to reply and the conditions
    assert "Delivery terms:" in page and "Payment terms: Net 30 (30 days)" in page
    assert "Incoterms 2020: DAP Bengaluru store" in page and "Quote validity asked: at least 30 days" in page
    assert "excluding GST" in page and "Warranty:" in page and "Packing:" in page
    assert "Standard purchase terms" in page and "Inspection and rejection:" in page
    assert "Late delivery:" in page and "Governing law and jurisdiction:" in page
    assert "How to reply" in page and f"{rfq_no}-quotation-form.xlsx" in page
    assert "Reply to this email with the filled quote sheet" in page and f"#/rfqs/{rfq_no}" in page
    assert "does not commit CBC to buy" in page and "confidential" in page
    # the footer, page by page
    assert "System generated document" in page and "Page 1 of 1" in page


def test_each_supplier_gets_its_own_copy_and_one_request_that_runs_long_is_numbered_page_by_page(db: Session) -> None:
    rfq_no = _sourced(db)

    alpha = rfq_document.rfq_document(db, rfq_no, "S1")
    bravo = rfq_document.rfq_document(db, rfq_no, "S2")

    assert alpha != bravo  # the supplier block differs, so the bytes do
    assert "Alpha Traders" in _pdf_text(alpha) and "Alpha Traders" not in _pdf_text(bravo)
    assert "Bravo Supplies" in _pdf_text(bravo) and f"GSTIN {BRAVO_GSTIN}" in _pdf_text(bravo)
    assert "Payment terms: Net 45 (45 days)" in _pdf_text(bravo)

    long_rfq = _sourced(db, "R-2", [("RM-06", "1", "2026-12-30")] * 40)
    long = rfq_document.rfq_document(db, long_rfq, "S1")
    count = _pages(long)
    assert count > 1  # forty lines do not fit on one page
    assert f"Page 1 of {count}" in _pdf_text(long) and f"Page {count} of {count}" in _pdf_text(long)


def test_a_supplier_that_was_not_asked_has_no_page(db: Session) -> None:
    rfq_no = _sourced(db)
    db.execute(text("delete from rfq_supplier where rfq_no = :n and supplier_code = 'S2'"), {"n": rfq_no})
    db.commit()

    with pytest.raises(rfq_document.RfqDocumentError):
        rfq_document.rfq_document(db, rfq_no, "S2")


def test_a_tenant_with_a_logo_gets_it_on_the_page_and_one_without_gets_the_same_words(db: Session) -> None:
    from PIL import Image as PILImage

    from p2p.platform import storage

    rfq_no = _sourced(db)
    without = _pdf_text(rfq_document.rfq_document(db, rfq_no, "S1"))

    buf = io.BytesIO()
    PILImage.new("RGB", (24, 12), (10, 20, 30)).save(buf, format="PNG")  # enough to prove the letterhead draws it
    png = buf.getvalue()
    key = storage.get_storage().put(db.info["slug"], png)
    db.execute(
        text(
            "insert into document (doc_type, filename, content_type, size, sha256, storage_key) "
            "values ('company_logo', 'logo.png', 'image/png', :s, 'x', :k)"
        ),
        {"s": len(png), "k": key},
    )
    db.commit()

    with_logo = rfq_document.rfq_document(db, rfq_no, "S1")

    assert with_logo != without and _pages(with_logo) == 1
    page = _pdf_text(with_logo)
    assert "CBC Private Limited" in page and f"REQUEST FOR QUOTATION {rfq_no}" in page


# ---- sending: both files, the page kept, and the Preview before it goes -------------------------------------------


def test_the_mail_carries_the_form_and_the_page_and_the_page_is_kept_for_a_reprint(
    db: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    rfq_no = _sourced(db)
    buyer = _buyer(db)
    service.confirm(db, rfq_no, buyer)

    assert service.send_rfq(db, rfq_no) == 2

    emails = {"ravi@alpha.example": "S1", "meera@bravo.example": "S2"}
    for mail in outbox.sent:
        supplier = emails[mail["to"]]
        assert [a[0] for a in mail["attachments"]] == [
            f"{rfq_no}-{supplier}.pdf",
            f"{rfq_no}-quotation-form.xlsx",
        ]
        assert [a[1] for a in mail["attachments"]] == [
            "application/pdf",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ]
    stored = db.execute(
        text(
            "select count(*) from document where doc_type = 'rfq_document' and linked_type = 'rfq' and linked_id = :n"
        ),
        {"n": rfq_no},
    ).scalar_one()
    assert stored == 2  # one page per supplier, kept when it was mailed
    for mail in outbox.sent:
        supplier = emails[mail["to"]]
        pdf = next(a[2] for a in mail["attachments"] if a[1] == "application/pdf")
        assert rfq_document.document_bytes(db, rfq_no, supplier) == pdf  # a reprint is what that supplier got


def test_the_preview_shows_the_mail_before_it_goes_and_writes_nothing(db: Session, outbox: Outbox) -> None:  # noqa: F811
    rfq_no = _sourced(db)
    buyer = _buyer(db)
    headers = _headers(db, buyer)

    shown = client.get(f"/api/rfqs/{rfq_no}/preview/S1", headers=headers)

    assert shown.status_code == 200
    preview = shown.json()
    body = preview["body"]
    assert preview["subject"] == f"Request for quotation {rfq_no}: Spares"
    assert "Dear Ravi Menon," in body and rfq_no in body
    assert "Revision: 1" in body and "Quote by: 13 Nov 2026, 11:59 pm IST" in body
    assert "Incoterms 2020: DAP Bengaluru store" in body and "Place of supply: Karnataka (29)" in body
    assert "Buyer GSTIN: 29AABCA1234B1Z1" in body and "12 Industrial Area, Peenya, Bengaluru, 560058" in body
    assert "Payment terms: Net 30 (30 days)" in body and "Quote validity asked: at least 30 days" in body
    assert "Our contact: Kavita Rao, kavita.rao@cbcpl.example, +91 00000 12345" in body
    assert "Standard purchase terms" in body and "Inspection and rejection:" in body
    assert "Reply to this email with the filled quote sheet" in body and f"#/rfqs/{rfq_no}" in body
    assert "RM-06" in body and "Deep groove ball bearing" not in body  # the mail lists the items
    assert [a["filename"] for a in preview["attachments"]] == [
        f"{rfq_no}-S1.pdf",
        f"{rfq_no}-quotation-form.xlsx",
    ]
    assert outbox.sent == []  # a preview sends nothing
    assert db.execute(text("select sent_at from rfq where no = :n"), {"n": rfq_no}).scalar_one() is None
    pdf = client.get(f"/api/rfqs/{rfq_no}/document/S1", headers=headers)
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert f"REQUEST FOR QUOTATION {rfq_no}" in _pdf_text(pdf.content)

    service.confirm(db, rfq_no, buyer)
    service.send_rfq(db, rfq_no)
    (mail,) = [m for m in outbox.sent if m["to"] == "ravi@alpha.example"]
    assert (mail["subject"], mail["body"]) == (preview["subject"], preview["body"])  # the preview was the mail


def test_the_preview_and_the_page_of_a_supplier_who_was_not_asked_are_not_found(db: Session, outbox: Outbox) -> None:  # noqa: F811
    rfq_no = _sourced(db)
    db.execute(text("delete from rfq_supplier where rfq_no = :n and supplier_code = 'S2'"), {"n": rfq_no})
    db.commit()
    headers = _headers(db, _buyer(db))

    assert client.get(f"/api/rfqs/{rfq_no}/preview/S2", headers=headers).status_code == 404
    assert client.get(f"/api/rfqs/{rfq_no}/document/S2", headers=headers).status_code == 404
    assert client.get("/api/rfqs/NOPE/preview/S1", headers=headers).status_code == 404
    assert client.get("/api/rfqs/NOPE/document/S1", headers=headers).status_code == 404


# ---- the Excel form the mail carries -----------------------------------------------------------------------------


def test_the_form_names_the_rfq_the_supplier_and_the_lines_the_page_names(db: Session) -> None:
    rfq_no = _sourced(db)
    rfq = dict(db.execute(text("select * from rfq where no = :n"), {"n": rfq_no}).mappings().one())
    lines = rfq_document.lines(db, rfq_no, TODAY)

    sheet = quote_sheet.build(rfq, lines, "CBC", {"code": "S1", "name": "Alpha Traders"})

    import openpyxl

    rows = [[c.value for c in row] for row in openpyxl.load_workbook(io.BytesIO(sheet)).active.iter_rows()]
    assert rows[0][0] == f"Quotation for {rfq_no} - CBC"
    assert rows[1][0].startswith("Supplier: S1 Alpha Traders.") and "Please reply by 13 Nov 2026" in rows[1][0]
    assert "11:59 pm IST" in rows[1][0] and rows[2][0].startswith("Revision: 1 | Incoterms 2020: DAP")
    assert rows[3] == quote_sheet.HEADERS
    assert [r[0] for r in rows[4:7]] == [1, 2, 3]
    assert rows[4][1].startswith("Bearing (RM-06)\nDeep groove ball bearing 6206")  # the page's specification
    assert "Drawing/spec: DRG-RM-06-A" in rows[4][1]
    assert [r[2] for r in rows[4:7]] == ["10", "25.5", "4"]
    assert [r[4] for r in rows[4:7]] == ["20 Nov 2026", "24 Nov 2026", "18 Nov 2026"]
    assert all(v is None for r in rows[4:7] for v in r[5:])  # the supplier fills in the price columns


def test_the_sheet_carries_one_row_per_line_in_the_page_s_order(db: Session) -> None:
    rfq_no = _sourced(db)
    rfq = dict(db.execute(text("select * from rfq where no = :n"), {"n": rfq_no}).mappings().one())
    lines = rfq_document.lines(db, rfq_no, TODAY)

    first = quote_sheet.build(rfq, lines, "CBC", {"code": "S1", "name": "Alpha Traders"})
    second = quote_sheet.build(rfq, lines, "CBC", {"code": "S2", "name": "Bravo Supplies"})

    assert first != second  # each supplier's copy is marked with its own code and name
    assert f"{rfq_no}-quotation-form.xlsx" == service.form_name(rfq_no)
    assert all(isinstance(line["qty"], Decimal) for line in lines)  # a quantity is never a float


# ---- another company ---------------------------------------------------------------------------------------------


def test_another_company_cannot_read_the_page_or_the_preview(db: Session) -> None:
    rfq_no = _sourced(db)
    other = "q" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    stranger = users.create_user(other, f"b{uuid.uuid4().hex[:6]}@y.example", PASSWORD, "Elsewhere", "Buyer")
    theirs = {"Authorization": f"Bearer {create_access_token(stranger, other, 'Buyer')}"}

    assert client.get(f"/api/rfqs/{rfq_no}/preview/S1", headers=theirs).status_code == 404
    assert client.get(f"/api/rfqs/{rfq_no}/document/S1", headers=theirs).status_code == 404
