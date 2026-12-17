"""The Excel form the invitation mail carries, read back the way the quote reader reads it: the same lines as the PDF,
in the same order, and the supplier's figures land in the columns the reader takes them from.

The reader (`sourcing/replies.py` `_attachment_text` -> `platform/parsing.py` `parse_document`) turns the sheet into a
table, and `ai_steps/quote_reading.py` reads the values under the headings. This test fills the form in as a supplier
would and proves that a reading made from those cells becomes the right quote lines."""

import io
import uuid
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock

import openpyxl
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.ai_steps.quote_reading import QuoteReading, ReadLine, RfqLine, build_proposal, evidence_problems, match_line
from p2p.formulas.money import format_qty
from p2p.platform import parsing, routing, storage, tenants
from p2p.sourcing import quote_sheet, replies, rfq_document, service

TODAY = date(2026, 11, 6)  # a Friday
LINES = [("RM-06", "10"), ("RM-08", "25.5"), ("SEAL-1", "4")]


def _world(db: Session) -> None:
    x = db.execute
    x(text("insert into company (code, legal_name, short_name) values ('C1', 'CBC Private Limited', 'CBC')"))
    x(text("insert into location (code, name, is_stock_location) values ('WH-BLR', 'Bengaluru store', true)"))
    x(text("insert into item_category (code, name, buyer_user, min_quotes) values ('C1', 'Spares', 'U8', 2)"))
    x(
        text(
            "insert into item (code, name, category_code, base_uom, purchase_uom, gst_rate_before, attributes, active, "
            "stocked) values ('RM-06', 'Bearing', 'C1', 'NOS', 'NOS', 18, '{\"spec_ref\": \"IS 6206\"}', true, true), "
            "('RM-08', 'Shaft steel', 'C1', 'KG', 'KG', 18, '{}', true, true), "
            "('SEAL-1', 'Oil seal', 'C1', 'NOS', 'NOS', 18, '{}', true, true)"
        )
    )
    for code, name in (("S1", "Alpha Traders"), ("S2", "Bravo Supplies")):
        x(
            text("insert into supplier (code, legal_name, trade_name, status) values (:c, :n, null, 'active')"),
            {"c": code, "n": name},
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
            {"c": code, "n": f"Contact {code}", "e": f"{code.lower()}@supplier.example"},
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
        _world(session)
        yield session
    routing.clear_engine_cache()


def _rfq(db: Session) -> tuple[dict, list[dict], str]:
    db.execute(
        text(
            "insert into request (no, ship_to_location, type, channel, status, total_value) "
            "values ('R-1', 'WH-BLR', 'goods', 'planning', 'approved', '50000')"
        )
    )
    for n, (item, qty) in enumerate(LINES, start=1):
        db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, qty, uom, category_code, need_by, status) "
                "values ('R-1', :n, :i, :q, :u, 'C1', '2026-11-20', 'open')"
            ),
            {"n": n, "i": item, "q": qty, "u": "KG" if item == "RM-08" else "NOS"},
        )
    db.commit()
    (rfq_no,) = service.source_request(db, db.info["slug"], "R-1", as_of=TODAY, dispatch=False).rfqs
    db.commit()
    rfq = dict(db.execute(text("select * from rfq where no = :n"), {"n": rfq_no}).mappings().one())
    return rfq, rfq_document.lines(db, rfq_no, TODAY), rfq_no


def _table(sheet: bytes, name: str) -> list[list[str]]:
    """The sheet read the way the reply reader reads an attachment: the platform's own parser."""
    parsed = parsing.parse_document(sheet, name)
    (table,) = parsed.tables
    return table.rows


def _fill(sheet: bytes, prices: dict[int, str]) -> bytes:
    """A supplier fills in unit price, discount, GST rate and the estimated delivery date for each line."""
    wb = openpyxl.load_workbook(io.BytesIO(sheet))
    ws = wb.active
    assert ws is not None
    row = next(r for r in range(1, ws.max_row + 1) if ws.cell(row=r, column=1).value == "Line")
    for offset, (line_no, price) in enumerate(prices.items(), start=1):
        assert ws.cell(row=row + offset, column=1).value == line_no
        ws.cell(row=row + offset, column=6).value = price  # Unit price (Rs)
        ws.cell(row=row + offset, column=7).value = 2  # Discount %
        ws.cell(row=row + offset, column=8).value = 18  # GST %
        ws.cell(row=row + offset, column=9).value = TODAY + timedelta(days=5)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_the_form_reads_back_as_the_request_lines_in_the_page_s_order(db: Session) -> None:
    rfq, lines, rfq_no = _rfq(db)
    sheet = quote_sheet.build(rfq, lines, "CBC", {"code": "S1", "name": "Alpha Traders"})

    rows = _table(sheet, service.form_name(rfq_no))

    heading = next(i for i, row in enumerate(rows) if row[: len(quote_sheet.HEADERS)] == quote_sheet.HEADERS)
    asked = [RfqLine(ln["line_no"], ln["item_code"], ln["description"], ln["qty"]) for ln in lines]
    for row, line in zip(rows[heading + 1 : heading + 1 + len(lines)], lines, strict=True):
        assert match_line(row[1], asked) == RfqLine(
            line["line_no"], line["item_code"], line["description"], line["qty"]
        )
        assert row[1].startswith(line["description"]) and line["item_code"] in row[1]
        assert row[2] == format_qty(line["qty"])
        assert row[4] == f"{line['need_by']:%d %b %Y}"


def test_a_filled_in_form_becomes_the_right_quote_lines_through_the_reader(db: Session) -> None:
    rfq, lines, rfq_no = _rfq(db)
    sheet = quote_sheet.build(rfq, lines, "CBC", {"code": "S1", "name": "Alpha Traders"})
    filled = _fill(sheet, {1: "1850.5", 2: "96", 3: "42"})

    rows = _table(filled, service.form_name(rfq_no))
    heading = next(i for i, row in enumerate(rows) if row[: len(quote_sheet.HEADERS)] == quote_sheet.HEADERS)
    asked = [RfqLine(ln["line_no"], ln["item_code"], ln["description"], ln["qty"]) for ln in lines]
    reading = QuoteReading(
        intent="quote",
        confidence=0.95,
        lines=[
            ReadLine(
                item=row[1],
                unit_price=Decimal(row[5]),
                discount_pct=Decimal(row[6]),
                gst_rate=Decimal(row[7]),
                delivery_on=datetime.fromisoformat(row[8]).date(),
            )
            for row in rows[heading + 1 : heading + 1 + len(lines)]
        ],
    )

    assert evidence_problems(reading, replies._quote_table(rows)) == []
    proposal = build_proposal(reading, asked, received_on=TODAY)

    assert proposal.problems == []
    assert [(p.rfq_line_no, p.unit_price, p.gst_rate, p.discount_pct, p.delivery_days) for p in proposal.lines] == [
        (1, Decimal("1850.5"), Decimal("18"), Decimal("2"), 5),
        (2, Decimal("96"), Decimal("18"), Decimal("2"), 5),
        (3, Decimal("42"), Decimal("18"), Decimal("2"), 5),
    ]


def test_the_sheet_carries_no_formula_and_no_macro(db: Session) -> None:
    rfq, lines, rfq_no = _rfq(db)

    wb = openpyxl.load_workbook(io.BytesIO(quote_sheet.build(rfq, lines, "CBC")))

    assert not any(
        isinstance(cell.value, str) and cell.value.startswith("=")
        for ws in wb.worksheets
        for row in ws.iter_rows()
        for cell in row
    )
    assert not wb.vba_archive  # a plain workbook, as the reply reader expects


@pytest.mark.parametrize("new_layout", [False, True])
def test_the_attachment_reader_accepts_legacy_and_optional_columns(
    monkeypatch: pytest.MonkeyPatch, new_layout: bool
) -> None:
    if new_layout:
        rfq = {"no": "RFQ-TEST-1", "due_date": date(2026, 11, 13), "delivery_terms": "EXW Pune", "revision": 2}
        line = {
            "line_no": 1,
            "description": "Bearing",
            "item_code": "RM-06",
            "qty": Decimal("10"),
            "uom": "NOS",
            "need_by": date(2026, 11, 20),
        }
        wb = openpyxl.load_workbook(io.BytesIO(quote_sheet.build(rfq, [line], "Example Works")))
        ws = wb.active
        assert ws is not None
        assert ws["A3"].value == "Revision: 2 | Incoterms 2020: EXW Pune"
        assert "13 Nov 2026, 11:59 pm IST" in ws["A2"].value
        filled = {
            "F5": "1850.5",
            "G5": 2,
            "H5": 18,
            "I5": date(2026, 11, 11),
            "J5": 2,
            "K5": "Ready",
            "L5": "7.5",
            "M5": "012345",
            "N5": "Example B-6206",
            "O5": "QUO-001",
            "P5": date(2026, 11, 6),
            "Q5": "27AAAAX0000X1Z0",
            "R5": "UDYAM-MH-00-0000000",
        }
        for coordinate, value in filled.items():
            ws[coordinate] = value
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        assert ws is not None
        ws.append(
            [
                "Line",
                "Item",
                "Quantity",
                "Unit",
                "Needed by",
                "Unit price (Rs)",
                "Discount %",
                "GST %",
                "Delivery days",
                "Minimum order",
                "Remarks",
            ]
        )
        ws.append([1, "Bearing (RM-06)", "10", "NOS", "20 Nov 2026", "1850.5", 2, 18, 5, 2, "Ready"])
    workbook = io.BytesIO()
    wb.save(workbook)
    db = MagicMock()
    db.execute.return_value.first.return_value = ("quote.xlsx", "storage-key")
    monkeypatch.setattr(storage, "get_storage", lambda: MagicMock(get=lambda *_: workbook.getvalue()))

    notes: list[str] = []
    excerpts, optional = replies._attachment_text(db, "example", [7], notes)

    assert not notes
    assert "1850.5 | 2 | 18" in excerpts[7] and "2 | Ready | Estimated delivery:" in excerpts[7]
    if new_layout:
        assert "Estimated delivery: 2026-11-11" in excerpts[7]
        assert "QUO-001" not in excerpts[7]
        assert optional == {
            7: {
                "1": {
                    "max_qty": "7.5",
                    "hsn": "012345",
                    "make_model": "Example B-6206",
                    "quotation_no": "QUO-001",
                    "quotation_date": "2026-11-06 00:00:00",
                    "supplier_gstin": "27AAAAX0000X1Z0",
                    "udyam_number": "UDYAM-MH-00-0000000",
                }
            }
        }
    else:
        assert "Estimated delivery: 5 days" in excerpts[7]
        assert optional == {}
