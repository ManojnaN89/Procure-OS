"""Quote-reading coverage with synthetic files and a stand-in for the tenant session."""

import io
import json
import sys
from contextlib import nullcontext
from datetime import date
from decimal import Decimal
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import openpyxl
import pytest

from p2p.ai_steps.quote_reading import QuoteReading, ReadLine, RfqLine
from p2p.ai_steps.runner import StepResult
from p2p.platform import parsing, storage, ui_api
from p2p.sourcing import quote_sheet, replies
from p2p.suppliers import portal_quotes

TODAY = date(2026, 12, 3)
RFQ = "RFQ-SYNTH"
LINE = RfqLine(1, "B-001", "Bearing", Decimal(10), Decimal(18))


def _reply_session(monkeypatch, attachments, *, body=""):
    draft = {}
    db = Mock()

    def execute(statement, params):
        sql = str(statement)
        if "from email_message" in sql:
            return Mock(
                mappings=lambda: Mock(
                    first=lambda: {
                        "linked_type": "rfq",
                        "linked_id": RFQ,
                        "from_addr": "seller@supplier.example",
                        "auth": {"verdict": "pass"},
                        "received_on": TODAY,
                        "subject": "Quotation",
                        "body_text": body,
                        "attachment_ids": list(attachments),
                    }
                )
            )
        if "select 1 from quote_draft" in sql:
            return Mock(first=lambda: None)
        if "from rfq where" in sql:
            return Mock(first=lambda: ("sent", TODAY, "STORE"))
        if "from document" in sql:
            return Mock(first=lambda: (attachments[params["i"]][0], params["i"]))
        if "insert into quote_draft" in sql:
            draft.update(params)
            return Mock(scalar_one=lambda: 51)
        raise AssertionError(sql)

    db.execute.side_effect = execute
    get = Mock(side_effect=lambda _, key: attachments[key][1])
    monkeypatch.setattr(storage, "get_storage", lambda: SimpleNamespace(get=get))
    monkeypatch.setattr(
        replies,
        "sender_of",
        lambda *_: replies.Sender("seller@supplier.example", "SYNTH", 1),
    )
    monkeypatch.setattr(replies, "_rfq_lines", lambda *_: [LINE])
    monkeypatch.setattr(replies, "_buyer_user", lambda *_: 1)
    audit = Mock()
    monkeypatch.setattr(replies.audit, "record", audit)
    return db, draft, audit, get


@pytest.mark.parametrize("long", [False, True])
def test_email_prioritises_late_commercial_pages_and_names_everything_omitted(monkeypatch, long):
    attachments = {1: ("offer.pdf", b"%PDF-example")}
    pages = {1: "Bearing unit price INR 119.75", 2: "Payment terms and validity"}
    expected = []
    if long:
        pages = {
            **dict.fromkeys(range(1, 24), "Technical drawing " * 10),
            24: pages[1],
            25: pages[2],
        }
        attachments[2] = ("appendix.txt", b"Synthetic appendix")
        expected = [
            "Pages 1-23 of offer.pdf were not read. Check the payment, validity and deviation terms.",
            "appendix.txt was not read. Check the payment, validity and deviation terms.",
        ]
    db, draft, audit, get = _reply_session(monkeypatch, attachments)
    # The two commercial pages fit exactly. There is no budget for the later attachment.
    base = len("--- attachment offer.pdf ---\n")
    budget = base + len("Page 24\nBearing unit price INR 119.75\nPage 25\nPayment terms and validity")
    monkeypatch.setattr(replies, "MAX_ATTACHMENT_CHARS", budget)
    monkeypatch.setattr(parsing, "parse_document", lambda *_: parsing.ParsedDocument("", pages=pages))

    def read(_, __, ___, source, **kwargs):
        assert "Bearing unit price INR 119.75" in source
        assert "Payment terms and validity" in source
        assert "Technical drawing" not in source
        return StepResult(
            "ok",
            QuoteReading(
                intent="quote",
                confidence=1,
                lines=[
                    ReadLine(
                        item="Bearing",
                        unit_price=Decimal("119.75"),
                        gst_rate=Decimal(18),
                    ),
                ],
            ),
            False,
            [],
        )

    monkeypatch.setattr(replies, "run_step", read)
    assert replies.read_reply(db, "synthetic", 7, Mock(), as_of=TODAY) == 51

    assert draft["st"] == ("needs_person" if long else "pending")
    assert json.loads(draft["pb"]) == expected
    assert audit.call_args.kwargs["reason"] == (" ".join(expected) or None)
    assert get.call_count == 1


@pytest.mark.parametrize("heading", ["Sr. No.", "S.No.", "Sl. No.", "Item No."])
def test_portal_price_tables_accept_supplier_line_headings(monkeypatch, heading):
    parsed = parsing.ParsedDocument("", tables=[parsing.ParsedTable([[heading, "Rate"], ["1", "119.75"]], page=4)])
    monkeypatch.setattr(parsing, "parse_document", lambda *_: parsed)

    lines, evidence = portal_quotes.extract(None, RFQ, b"%PDF-example", ".pdf", {1})

    assert lines[0].unit_price == Decimal("119.75")
    assert evidence == [{"line_no": 1, "field": "unit_price", "token": "119.75", "locator": {"page": 4}}]


def test_portal_fallback_reads_a_table_on_its_page_and_reports_skipped_pages(
    monkeypatch,
):
    base_models = ModuleType("docling.datamodel.base_models")
    base_models.DocumentStream = SimpleNamespace
    monkeypatch.setitem(sys.modules, base_models.__name__, base_models)
    technical = SimpleNamespace(text="Technical drawing " * 10, prov=[SimpleNamespace(page_no=1)])
    frame = SimpleNamespace(
        columns=["Product", "Unit price"],
        values=SimpleNamespace(tolist=lambda: [["B-001", "119.75"]]),
    )
    table = SimpleNamespace(prov=[SimpleNamespace(page_no=8)], export_to_dataframe=lambda _: frame)
    doc = SimpleNamespace(
        iterate_items=lambda: [(technical, 0)],
        tables=[table],
        export_to_markdown=lambda: "Full text",
    )
    monkeypatch.setattr(
        parsing,
        "_docling",
        lambda: SimpleNamespace(convert=lambda _: SimpleNamespace(document=doc)),
    )
    monkeypatch.setattr(replies, "MAX_ATTACHMENT_CHARS", 45)
    monkeypatch.setattr(replies.capabilities, "is_on", lambda *_: True)
    monkeypatch.setattr(replies, "Session", lambda *_, **__: nullcontext(Mock()))

    def extract(_, messages, schema, **kwargs):
        assert json.loads(messages[1]["content"])["pages"] == {"8": "Product | Unit price\nB-001 | 119.75"}
        return SimpleNamespace(
            value=schema(
                lines=[
                    {
                        "line_no": 1,
                        "fields": [
                            {
                                "field": "unit_price",
                                "token": "119.75",
                                "locator": {"page": 8},
                            }
                        ],
                    }
                ]
            )
        )

    monkeypatch.setattr(ui_api, "assistant_gateway", lambda: SimpleNamespace(extract=extract))
    notes = []
    lines, evidence = portal_quotes.extract(
        SimpleNamespace(db=Mock()),
        RFQ,
        b"%PDF-example",
        ".pdf",
        {1},
        filename="technical-offer.pdf",
        notes=notes,
    )

    assert lines[0].unit_price == Decimal("119.75")
    assert evidence[0]["locator"] == {"page": 8}
    assert notes == ["Page 1 of technical-offer.pdf was not read. Check the payment, validity and deviation terms."]


def test_email_reads_the_completed_excel_form_exactly_without_a_model(monkeypatch):
    raw = quote_sheet.build(
        {"no": RFQ, "due_date": TODAY},
        [
            {
                "line_no": 1,
                "description": "Bearing",
                "item_code": "B-001",
                "qty": Decimal(10),
                "uom": "NOS",
                "need_by": TODAY,
            }
        ],
        "Synthetic Works",
    )
    workbook = openpyxl.load_workbook(io.BytesIO(raw))
    sheet = workbook.active
    for cell, value in {
        "F5": "119.75",
        "G5": "2.50%",
        "H5": 0.18,
        "I5": date(2026, 12, 10),
        "O5": "OFFER-123",
        "B7": "included",
        "B8": "17.15",
        "B9": "30",
        "B10": date(2026, 12, 31),
        "B11": 12,
    }.items():
        sheet[cell] = value
    sheet["H5"].number_format = "0.00%"
    data = io.BytesIO()
    workbook.save(data)
    db, draft, _, _ = _reply_session(
        monkeypatch,
        {1: ("quote.xlsx", data.getvalue())},
        body="Please see the attached form.",
    )
    monkeypatch.setattr(replies, "_payment_code", lambda *_: "NET30")
    monkeypatch.setattr(replies.input_policy, "gst_rates", lambda *_: [Decimal(18)])
    step = Mock(side_effect=AssertionError("The workbook should be read without a model"))
    monkeypatch.setattr(replies, "run_step", step)

    assert replies.read_reply(db, "synthetic", 7, Mock(), as_of=TODAY) == 51

    step.assert_not_called()
    assert draft["st"] == "pending"
    assert draft["m"] is None
    offer = json.loads(draft["pr"])
    line = offer["lines"][0]
    assert (
        line["rfq_line_no"],
        Decimal(line["unit_price"]),
        Decimal(line["discount_pct"]),
        Decimal(line["gst_rate"]),
    ) == (1, Decimal("119.75"), Decimal("2.50"), Decimal(18))
    assert (line["delivery_on"], line["delivery_days"]) == ("2026-12-10", 7)
    assert (offer["payment_days"], offer["valid_until"], offer["warranty_months"]) == (
        30,
        "2026-12-31",
        12,
    )
    assert offer["freight_included"] and Decimal(offer["packing_forwarding"]) == Decimal("17.15")
    evidence = json.loads(draft["rd"])
    assert evidence["quote_sheet_fields"]["1"]["1"]["quotation_no"] == "OFFER-123"
    assert "119.75" in evidence["attachment_text"]["1"]


def test_email_fills_only_missing_values_from_prose_when_the_sheet_is_incomplete(
    monkeypatch,
):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(quote_sheet.HEADERS)
    sheet.append([1, "Bearing", "10", "NOS", "", "119.75", "", "18"])
    sheet.append([2, "Seal", "10", "NOS", "", "", "", "18"])
    data = io.BytesIO()
    workbook.save(data)
    db, draft, _, _ = _reply_session(
        monkeypatch,
        {1: ("quote.xlsx", data.getvalue())},
        body="Bearing at 903.00 and seal at 45.25.",
    )
    seal = RfqLine(2, "S-001", "Seal", Decimal(10), Decimal(18))
    monkeypatch.setattr(replies, "_rfq_lines", lambda *_: [LINE, seal])
    monkeypatch.setattr(replies.input_policy, "gst_rates", lambda *_: [Decimal(18)])

    def read(_, __, ___, source, **kwargs):
        assert "119.75" not in source  # Only the email body is sent for transcription.
        return StepResult(
            "ok",
            QuoteReading(
                intent="quote",
                confidence=1,
                lines=[
                    ReadLine(item="Bearing", unit_price=Decimal("903.00")),
                    ReadLine(item="Seal", unit_price=Decimal("45.25")),
                ],
            ),
            False,
            [],
        )

    monkeypatch.setattr(replies, "run_step", read)
    assert replies.read_reply(db, "synthetic", 7, Mock(), as_of=TODAY) == 51

    assert draft["st"] == "pending"
    assert [Decimal(line["unit_price"]) for line in json.loads(draft["pr"])["lines"]] == [
        Decimal("119.75"),
        Decimal("45.25"),
    ]


def test_an_oversized_commercial_page_is_flagged_as_partly_read():
    parsed = parsing.ParsedDocument("", pages={1: "Technical drawing", 2: "Unit price 119.75 " + "terms " * 10})
    notes = []

    pages = replies._offer_pages(parsed, "offer.pdf", 27, notes)

    assert set(pages) == {2}
    assert len(pages[2]) <= 27
    assert notes == [
        "Part of page 2 of offer.pdf was not read. Check the payment, validity and deviation terms.",
        "Page 1 of offer.pdf was not read. Check the payment, validity and deviation terms.",
    ]


def test_a_form_with_only_some_lines_priced_is_a_partial_quote_and_the_blank_lines_are_not_quoted(monkeypatch):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(quote_sheet.HEADERS)
    sheet.append([1, "Bearing", "10", "NOS", "", "119.75", "", "18"])
    sheet.append([2, "Seal", "10", "NOS", "", "", "", "18"])
    data = io.BytesIO()
    workbook.save(data)
    db, draft, _, _ = _reply_session(monkeypatch, {1: ("quote.xlsx", data.getvalue())}, body="We cannot offer seals.")
    seal = RfqLine(2, "S-001", "Seal", Decimal(10), Decimal(18))
    monkeypatch.setattr(replies, "_rfq_lines", lambda *_: [LINE, seal])
    monkeypatch.setattr(replies.input_policy, "gst_rates", lambda *_: [Decimal(18)])
    monkeypatch.setattr(
        replies,
        "run_step",
        lambda *_a, **_k: StepResult("ok", QuoteReading(intent="quote", confidence=1, lines=[]), False, []),
    )

    assert replies.read_reply(db, "synthetic", 7, Mock(), as_of=TODAY) == 51

    assert draft["st"] == "pending", draft["pb"]
    assert [line["rfq_line_no"] for line in json.loads(draft["pr"])["lines"]] == [1]
    assert json.loads(draft["a"]) == ["Not quoted (left blank on the form): line 2"]
    assert json.loads(draft["pb"]) == []
