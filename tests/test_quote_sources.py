"""Quote previews use original bytes and the owning RFQ and supplier session."""

import io
from decimal import Decimal

import docx
import openpyxl
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_supplier_portal import PATH, QUOTE_TERMS, START, _invite, _login, client
from test_supplier_portal import portal_world as portal_world

from p2p.main import app
from p2p.platform import users
from p2p.platform.tokens import create_access_token
from p2p.sourcing.quote_preview import ROW_LIMIT, ReadingMarks, file_preview


def _workbook(note: str) -> bytes:
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Quotation"
    sheet.append(
        ["Line", "Quantity", "Unit price", "GST %", "Currency", "Price includes GST", "Estimated delivery date"]
    )
    sheet.append([1, 10, 118, 18, "INR", "Yes", "2026-11-15"])
    book.create_sheet("Notes").append([note])
    with io.BytesIO() as buffer:
        book.save(buffer)
        return buffer.getvalue()


def test_document_preview_escapes_content_and_highlights_figures() -> None:
    # Given a Word quotation with a heading, literal HTML and a price
    doc = docx.Document()
    doc.add_heading("Quotation", level=1)
    doc.add_paragraph("Seal <strong>offer</strong> Rs 1,250.50")
    with io.BytesIO() as buffer:
        doc.save(buffer)
        result = file_preview(buffer.getvalue(), "quote.docx", ReadingMarks(numbers={Decimal("1250.50")}))

    # Then the heading retains its structure and only the source price is highlighted
    assert result["type"] == "html"
    assert "<h1>Quotation</h1>" in result["html"]
    assert "&lt;strong&gt;offer&lt;/strong&gt; Rs <mark>1,250.50</mark>" in result["html"]
    plaintext = file_preview(b"Original\n<img src=x>\n", "quote.txt", ReadingMarks())
    assert plaintext["html"] == "Original\n&lt;img src=x&gt;\n"
    assert file_preview(b"unsupported", "quote.zip", ReadingMarks())["type"] == "unsupported"


def test_spreadsheet_preview_limits_rows_and_preserves_sheet_names() -> None:
    # Given a workbook with more rows than the preview and a literal tag in a cell
    book = openpyxl.load_workbook(io.BytesIO(_workbook("<offer>")))
    for number in range(ROW_LIMIT):
        book["Quotation"].append([number])
    with io.BytesIO() as buffer:
        book.save(buffer)
        result = file_preview(buffer.getvalue(), "quote.xlsx", ReadingMarks(numbers={Decimal(118)}))

    # Then both sheets are available and only the first sheet is truncated
    quote, notes = result["sheets"]
    assert [quote["name"], notes["name"]] == ["Quotation", "Notes"]
    assert quote["limited"] and not notes["limited"]
    assert quote["html"].count("<tr>") == ROW_LIMIT + 1
    assert '<td class="num"><mark>118</mark></td>' in quote["html"]
    assert "&lt;offer&gt;" in notes["html"]


def _submit(rfq, headers, workbook):
    response = client.post(
        f"{PATH}/rfqs/{rfq}/quotes",
        headers={**headers, "Idempotency-Key": "upload"},
        data={"rfq_revision": "1", **{name: str(value) for name, value in QUOTE_TERMS.items()}},
        files={"file": ("Supplier quotation.xlsx", workbook)},
    )
    assert response.status_code == 201, response.text
    draft = response.json()
    response = client.post(
        f"{PATH}/quotes/{draft['id']}/submit",
        headers={**headers, "Idempotency-Key": "submit"},
        json={"revision": draft["revision"]},
    )
    assert response.status_code == 200, response.text
    return f"/rfqs/{rfq}/quotes/{response.json()['quote_id']}/source"


def test_quote_sources_are_scoped_to_tenant_rfq_and_submitting_supplier(portal_world):
    # Given equal RFQ, quote and document IDs in two tenants, and a second supplier invited to the same RFQ
    make, _, sent = portal_world
    apex, birch = make(), make("birch")
    rfq = "RFQ-SHARED"
    for company in (apex, birch):
        _invite(company, rfq, "A")
    apex.db.execute(
        text("insert into rfq_supplier (rfq_no, supplier_code, invited_at) values (:rfq, 'B', :now)"),
        {"rfq": rfq, "now": START},
    )
    apex.db.commit()
    _invite(apex, "RFQ-OTHER", "A")
    apex_supplier, birch_supplier, other_supplier = _login(apex, sent), _login(birch, sent), _login(apex, sent, "B")
    apex_book, birch_book = _workbook("Apex quotation"), _workbook("Birch quotation")
    path = _submit(rfq, apex_supplier, apex_book)
    assert path == _submit(rfq, birch_supplier, birch_book)

    # When each supplier asks to see its submitted source
    apex_sources = client.get(PATH + path, headers=apex_supplier)
    birch_sources = client.get(PATH + path, headers=birch_supplier)
    assert apex_sources.status_code == birch_sources.status_code == 200
    submission, document = apex_sources.json()["documents"]
    assert apex_sources.json() == birch_sources.json()
    assert submission["id"] == "submission"
    assert document["name"] == "Supplier quotation.xlsx"
    metadata = client.get(PATH + path, params={"document": "submission"}, headers=apex_supplier)
    assert "118.00" in metadata.json()["html"]
    preview = client.get(PATH + path, params={"document": document["id"]}, headers=apex_supplier)
    assert preview.json()["type"] == "workbook"
    assert "Apex quotation" in preview.json()["sheets"][1]["html"]

    # Then both previews and downloads remain scoped, including when the caller can already read the RFQ
    params = {"document": document["id"], "mode": "download"}
    assert client.get(PATH + path, params=params, headers=apex_supplier).content == apex_book
    assert client.get(PATH + path, params=params, headers=birch_supplier).content == birch_book
    assert client.get(PATH + path, headers=other_supplier).status_code == 404
    assert client.get(PATH + path, params=params, headers=other_supplier).status_code == 404
    assert client.get(PATH + path, params=params).status_code == 401
    assert (
        client.get(PATH + path.replace(f"/rfqs/{rfq}/", "/rfqs/RFQ-OTHER/"), headers=apex_supplier).status_code == 404
    )

    staff = TestClient(app)
    for company, book in ((apex, apex_book), (birch, birch_book)):
        response = staff.get("/api" + path, params=params, headers=company.headers("Buyer", "read"))
        assert response.status_code == 200, response.text
        assert response.content == book
        assert response.headers["cache-control"] == "no-store"
    assert staff.get("/api" + path, params=params, headers=apex_supplier).status_code == 401
    requester = users.create_user(
        apex.slug, "reader@fixture.example", "synthetic test phrase", "Requester", "Requester"
    )
    requester_headers = {"Authorization": "Bearer " + create_access_token(requester, apex.slug, "Requester")}
    assert staff.get("/api" + path, params=params, headers=requester_headers).status_code == 403
    assert (
        staff.get("/api" + path, params={"document": "999999"}, headers=apex.headers("Buyer", "read")).status_code
        == 404
    )
