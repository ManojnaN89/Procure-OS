"""Database-free boundaries of supplier portal validation and projection."""

import io
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import openpyxl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from p2p.platform import master_api, permissions, routing, supplier_portal_api
from p2p.platform.supplier_portal_auth import PortalError
from p2p.sourcing import quote_preview
from p2p.sourcing.legacy_workbook import sheet_rows
from p2p.suppliers import portal, portal_details, portal_quotes


def test_staff_bank_route_accepts_the_vendor_screen_request_without_an_idempotency_key(monkeypatch) -> None:
    # Given a staff bank form and a recording submission service
    app = FastAPI()
    app.include_router(master_api.router)
    app.dependency_overrides[routing.tenant_context] = lambda: routing.TenantContext("synthetic", 1, "Buyer")
    app.dependency_overrides[routing.tenant_session] = lambda: None
    monkeypatch.setattr(permissions, "can_anywhere", lambda *_: True)
    keys: list[str] = []

    def submit(db, tenant, supplier, user_id, fields, reason, key, *, proof):
        keys.append(key)
        return {"changed": False, "proposal": None}

    monkeypatch.setattr(portal_details, "submit_buyer_bank", submit)
    client = TestClient(app)
    path = "/api/vendors/SUP-TEST/bank"
    payload = {"account_no": "123456789012", "ifsc": "ABCD0123456", "reason": "Updated details"}

    # When the vendor screen submits without a header and another client supplies one
    first = client.post(path, json=payload)
    second = client.post(path, json=payload)
    keyed = client.post(path, json=payload, headers={"Idempotency-Key": "staff-retry-key"})

    # Then the service receives a fresh key for each headerless request and retains the explicit key
    assert [first.status_code, second.status_code, keyed.status_code] == [200, 200, 200]
    first_key, second_key, supplied_key = keys
    assert first_key and second_key and first_key != second_key
    assert supplied_key == "staff-retry-key"


def test_date_only_invitation_closes_at_the_next_company_midnight() -> None:
    # Given an India-time RFQ due on November 6
    row = {"due_date": date(2026, 11, 6), "revision": 2, "status": "sent", "declined": False}
    cutoff = portal.cutoff_at(row["due_date"])

    # When the two sides of the cutoff are checked
    portal.require_open(row, 2, cutoff - timedelta(milliseconds=1))

    # Then the preceding millisecond passes and equality is closed
    assert cutoff == datetime(2026, 11, 6, 18, 30, tzinfo=UTC)
    with pytest.raises(PortalError, match="closed"):
        portal.require_open(row, 2, cutoff)


def test_workbook_preserves_tokens_and_code_removes_gst_to_the_paisa() -> None:
    # Given a quote sheet with explicit labels and exact decimal tokens
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Quotation"
    sheet.append(["Quotation"])
    sheet.append(["Line", "Quantity", "Unit price", "GST %", "Price includes GST", "Currency"])
    sheet.append([1, "10", "118.00", "18%", "yes", "INR"])
    file = io.BytesIO()
    workbook.save(file)

    # When the supplier reviews the transcribed offer
    tokens = portal_quotes._workbook_tokens(file.getvalue())
    lines, evidence = portal_quotes._make_lines({1}, tokens)
    offer = portal_quotes._canonical(lines, date(2026, 11, 6))[0]

    # Then the raw price is linked to its cell and the canonical quote excludes GST
    assert {
        "line_no": 1,
        "field": "unit_price",
        "token": "118.00",
        "locator": {"sheet": "Quotation", "cell": "C3"},
    } in evidence
    assert offer.qty == Decimal("10")
    assert offer.unit_price == Decimal("100.00")
    missing, evidence = portal_quotes._make_lines({1}, [token for token in tokens if token["field"] != "unit_price"])
    assert missing[0].unit_price is None
    assert {"line_no": 1, "field": "unit_price", "code": "missing"} in portal_quotes._validate(
        missing, {1: Decimal(10)}
    )
    assert all(entry["field"] != "unit_price" for entry in evidence)


def test_the_maximum_file_passes_and_one_byte_over_is_refused() -> None:
    # Given a PDF at the fixture policy's size
    maximum = 5_000_000
    data = b"%PDF-" + b"0" * (maximum - 5)

    # When it and a one-byte-larger file are checked
    assert portal_details.validate_proof(("proof.pdf", data), maximum) == ".pdf"
    assert portal_quotes._check_file(data, "quote.pdf", maximum)[0] == ".pdf"

    # Then both writers enforce the same exclusive oversize boundary
    with pytest.raises(PortalError) as proof:
        portal_details.validate_proof(("proof.pdf", data + b"0"), maximum)
    with pytest.raises(PortalError) as quote:
        portal_quotes._check_file(data + b"0", "quote.pdf", maximum)
    assert proof.value.status == quote.value.status == 413


def test_gst_inclusive_prices_round_directly_to_the_paisa() -> None:
    # Given a net price just below the halfway point between two paisa values
    line = portal_quotes.Line(
        line_no=1,
        qty=Decimal("1"),
        unit_price=Decimal("2.11"),
        gst_rate=Decimal("4.20"),
        currency="INR",
        price_includes_gst=True,
    )

    # When the supplier submits the reviewed offer
    offer = portal_quotes._canonical([line], date(2026, 11, 6))[0]

    # Then the net unit price rounds down in one step
    assert offer.unit_price == Decimal("2.02")


def test_portal_errors_are_non_cacheable_and_do_not_echo_submitted_values() -> None:
    # Given the standalone Step 9 router
    app = FastAPI()
    app.include_router(supplier_portal_api.router)
    client = TestClient(app)

    # When a request misses authentication or sends an invalid credential body
    missing = client.get("/api/supplier-portal/details")
    malformed = client.post("/api/supplier-portal/auth/verify", json={"code": "synthetic-value"})

    # Then errors have the public envelope and no-store header
    assert missing.status_code == 401
    assert missing.json()["code"] == "invalid_session"
    assert malformed.status_code == 422
    assert malformed.json()["code"] == "invalid_input"
    assert "synthetic-value" not in malformed.text
    assert missing.headers["cache-control"] == malformed.headers["cache-control"] == "no-store"


def test_pdf_table_uses_page_evidence_and_leaves_missing_price_blank(monkeypatch) -> None:
    # Given parsed PDF tables on a known page and no price on the second line
    from p2p.platform.parsing import ParsedDocument, ParsedTable

    parsed = ParsedDocument(
        "",
        tables=[
            ParsedTable(
                [
                    ["Line", "Quantity", "Unit price", "GST %", "Price includes GST", "Currency"],
                    ["1", "10", "118.00", "18%", "Yes", "INR"],
                    ["2", "10", "", "18%", "Yes", "INR"],
                ],
                page=3,
            )
        ],
    )
    monkeypatch.setattr(portal_quotes.parsing, "parse_document", lambda data, name: parsed)

    # When the file is transcribed
    lines, evidence = portal_quotes.extract(None, "RFQ-SYNTH", b"%PDF-synthetic", ".pdf", {1, 2})

    # Then one line is grounded on its page and the missing price has no evidence
    assert lines[0].unit_price == Decimal("118.00")
    assert lines[1].unit_price is None
    assert {"line_no": 1, "field": "unit_price", "token": "118.00", "locator": {"page": 3}} in evidence
    assert not any(e["line_no"] == 2 and e["field"] == "unit_price" for e in evidence)


def test_legacy_workbook_reads_shared_labels_and_numbers_with_cell_evidence(monkeypatch) -> None:
    # Given a BIFF8 quote sheet using a shared label, an RK quantity and an IEEE price
    import struct

    def record(kind: int, data: bytes) -> bytes:
        return struct.pack("<HH", kind, len(data)) + data

    sheet = b"".join(
        [
            record(0x00FD, struct.pack("<HHHI", 0, 0, 0, 0)),
            record(0x00FD, struct.pack("<HHHI", 0, 1, 0, 1)),
            record(0x00FD, struct.pack("<HHHI", 0, 2, 0, 2)),
            record(0x027E, struct.pack("<HHHI", 1, 0, 0, (1 << 2) | 2)),
            record(0x027E, struct.pack("<HHHI", 1, 1, 0, (10 << 2) | 2)),
            record(0x0203, struct.pack("<HHHQ", 1, 2, 0, 0x405D800000000000)),
            record(0x000A, b""),
        ]
    )

    # When the cells are read and converted to evidence
    rows = sheet_rows(sheet, 0, ["Line", "Quantity", "Unit price"])
    tokens = portal_quotes._table_tokens(rows, sheet="Quote", page=None)
    lines, evidence = portal_quotes._make_lines({1}, tokens)
    monkeypatch.setattr(quote_preview, "workbook_rows", lambda _: iter([("Quote", rows)]))
    preview = quote_preview.file_preview(b"synthetic", "quote.xls", quote_preview.ReadingMarks())

    # Then the original cell coordinates and exact values survive transcribing the workbook
    assert lines[0].qty == Decimal("10")
    assert lines[0].unit_price == Decimal("118")
    assert '<td class="num">118</td>' in preview["sheets"][0]["html"]
    assert {
        "line_no": 1,
        "field": "unit_price",
        "token": "118",
        "locator": {"sheet": "Quote", "cell": "C2"},
    } in evidence
