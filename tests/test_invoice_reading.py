"""Invoices read from documents: the QR code by code, the rest by a scripted model whose every value is checked against
the text, who may be read at all, the mapping to order lines, and what a person (or the gate) does with the draft."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import invoice_documents as docs
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_ai_steps import Scripted
from test_invoices import PASSWORD, S1_GSTIN, _goods, _headers, _row, ledger  # noqa: F401 - fixtures
from test_non_po_invoices import _enter, bills  # noqa: F401 - fixtures
from test_orders import shop  # noqa: F401 - fixtures
from test_receiving import store  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.agents import autonomy
from p2p.ai_steps import invoice_reading as step
from p2p.ai_steps.adapters import ServerError
from p2p.ai_steps.evidence import numbers_in
from p2p.ai_steps.gateway import Gateway
from p2p.ai_steps.invoice_reading import InvoiceReading, ReadLine
from p2p.formulas import charge_rows
from p2p.formulas.gstin import gstin_check_char
from p2p.invoices import einvoice, notes, reading
from p2p.invoices import service as invoices
from p2p.main import app
from p2p.platform import emails, sod, ui_api, users, worker
from p2p.platform.mailbox import IncomingMail

D = Decimal
client = TestClient(app)
TODAY = date(2026, 11, 6)
S1_MAIL = "Alpha Traders <s1@supplier.example>"
S2_GSTIN = "29CCCCC0000C1ZG"
Spec, Row = docs.Spec, docs.Row


# ---- a scripted model --------------------------------------------------------------------------


def _gateway(*cheap: str, strong: tuple[str, ...] = ()) -> tuple[Gateway, Scripted]:
    provider = Scripted({"cheap": list(cheap), "strong": list(strong)})
    gw = Gateway(
        {"fake": provider},
        {"invoice_reading": [("fake", "cheap")], "invoice_reading.strong": [("fake", "strong")]},
        sleep=lambda s: None,
    )
    return gw, provider


def _says(spec: Spec, **over: Any) -> str:
    """What a model that read the document correctly would answer."""
    taxable, cgst, sgst, igst = spec.amounts()
    fields: dict[str, Any] = {
        "document_type": "credit_note" if spec.credit_note else "debit_note" if spec.debit_note else "invoice",
        "supplier_name": spec.supplier_name, "supplier_gstin": spec.gstin, "buyer_gstin": spec.buyer_gstin,
        "invoice_number": spec.number, "invoice_date": spec.on, "po_numbers": [spec.po_no] if spec.po_no else [],
        "ref_invoice_no": spec.ref_invoice, "freight": spec.freight or None, "taxable_total": taxable,
        "cgst": cgst or None, "sgst": sgst or None, "igst": igst or None, "total": spec.total, "confidence": 0.95,
        "lines": [
            ReadLine(description=r.description, qty=r.qty, unit_price=r.price, gst_rate=r.rate, taxable=r.qty * r.price)
            for r in spec.rows
        ],
    }  # fmt: skip
    fields.update(over)
    return InvoiceReading(**fields).model_dump_json()


def _read(
    db: Session, data: bytes, gw: Gateway, *, name: str = "inv.pdf", sender: str | None = S1_MAIL, **kw: Any
) -> int:
    return reading.read_document(
        db, db.info["slug"], data, name, source=kw.pop("source", "upload"), gateway=gw, as_of=TODAY, sender=sender, **kw
    )


def _draft(db: Session, draft_id: int) -> dict[str, Any]:
    db.expire_all()
    return dict(db.execute(text("select * from invoice_draft where id = :i"), {"i": draft_id}).mappings().one())


def _spec(po_no: str, **kw: Any) -> Spec:
    return Spec(po_no=po_no, **kw)


# ---- the QR code and the rows, no database ----------------------------------------------------


def test_the_irn_is_recomputed_from_the_invoice_and_a_changed_detail_breaks_it() -> None:
    spec = Spec()
    qr = einvoice.parse_qr_text(docs.qr_text(spec))
    assert qr is not None and qr.irn_ok and qr.signed
    assert (qr.seller_gstin, qr.doc_no, qr.doc_date, qr.total, qr.item_count) == (
        spec.gstin,
        spec.number,
        spec.on,
        D("1180"),
        1,
    )
    for field in ("doc_no", "doc_type", "doc_date", "seller_gstin"):
        changed = {"doc_no": "AT/2627/0102", "doc_type": "CRN", "doc_date": date(2027, 4, 2), "seller_gstin": S2_GSTIN}
        other = einvoice.parse_qr_text(docs.qr_text(spec, irn=spec.irn_value, **{field: changed[field]}))
        assert other is not None and not other.irn_ok, field


def test_the_irn_follows_the_financial_year_so_a_date_either_side_of_march_gives_another_one() -> None:
    a = einvoice.irn_of("27AAAAA0000A1Z2", date(2027, 3, 31), "INV", "X-1")
    b = einvoice.irn_of("27AAAAA0000A1Z2", date(2027, 4, 1), "INV", "X-1")
    assert a != b and len(a) == 64


def test_a_qr_code_that_is_not_an_e_invoice_is_not_one() -> None:
    assert einvoice.parse_qr_text("https://example.com/pay?x=1") is None
    assert einvoice.parse_qr_text('{"hello": "world"}') is None
    assert einvoice.parse_qr_text("a.b") is None


def test_the_code_is_found_on_a_pdf_and_on_a_picture_and_a_document_without_one_has_none() -> None:
    spec = Spec()
    assert einvoice.find_einvoice(docs.make(spec, qr=True), "a.pdf") is not None
    assert einvoice.find_einvoice(docs.make(spec, qr=True, kind="png"), "a.png") is not None
    assert einvoice.find_einvoice(docs.make(spec), "a.pdf") is None
    assert einvoice.find_einvoice(b"not a document", "a.pdf") is None


def test_rows_are_found_by_their_arithmetic_and_totals_taxes_and_charges_are_not_rows() -> None:
    source = "\n".join(
        docs.text_lines(
            Spec(
                rows=[Row("Ball bearing 6205", D(40), D("125")), Row("Seal 25mm", D(4), D("37.5"), D(12))],
                freight=D(100),
            )
        )
    )

    rows, charges = reading.parse_rows(source, [])

    assert [(r.description, r.qty, r.unit_price, r.taxable, r.gst_rate) for r in rows] == [
        ("Ball bearing 6205", D(40), D("125.00"), D("5000.00"), D(18)),
        ("Seal 25mm", D(4), D("37.50"), D("150.00"), D(12)),
    ]
    assert charges == {"freight": (D("100.00"), None)}


def test_a_freight_row_that_is_a_line_of_the_order_is_a_row_not_a_charge_on_the_qr_path() -> None:
    row = "Freight charges   10   100.00   1000.00   18"
    ordered = reading.Candidate("PO-1", 1, None, "Freight charges", D(10), D(100), D(18))
    goods = reading.Candidate("PO-1", 2, "RM-1", "Ball bearing 6205", D(10), D(100), D(18))

    rows, charges = reading.parse_rows(row, ["PO-1"], [goods, ordered])
    assert [(r.description, r.taxable) for r in rows] == [("Freight charges", D("1000.00"))] and charges == {}

    rows, charges = reading.parse_rows(row, ["PO-1"], [goods])  # the order has no such line: a charge, as before
    assert rows == [] and "freight" in charges
    rows, charges = reading.parse_rows(row, [])
    assert rows == [] and "freight" in charges


def test_a_row_whose_numbers_do_not_multiply_is_not_taken_as_a_line() -> None:
    rows, _ = reading.parse_rows("1 Bearing 10 100.00 999.00 18\n2 Seal 3 10.00 30.00", [])
    assert [r.description for r in rows] == ["Seal"]


def test_a_small_number_in_the_description_does_not_make_a_wrong_row() -> None:
    rows, _ = reading.parse_rows("1 Socket set 1/2 inch 2 450.00 900.00 18", [])

    assert [(r.description, r.qty, r.unit_price, r.taxable) for r in rows] == [
        ("Socket set 1/2 inch", D(2), D("450.00"), D("900.00"))
    ]


def test_a_table_row_the_page_text_already_has_is_not_added_again() -> None:
    page = "Item  Qty  Rate  Amount\n1 Seal 25mm  4  37.50  150.00\nTotal 150.00"
    table = [
        ["Item", "Qty", "Rate", "Amount"],
        ["1", "Seal 25mm", "4", "37.50", "150.00"],
        ["2", "Gasket", "2", "10", "20"],
    ]

    merged = reading.merge_tables(page, table)

    assert merged.count("Seal 25mm") == 1 and "Gasket | 2 | 10 | 20" in merged


# ---- an e-invoice: no model ------------------------------------------------------------------


def test_an_e_invoice_is_read_by_code_with_no_model_call_and_a_person_confirms_it(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    gw, provider = _gateway("{}")
    spec = _spec(po_no)

    draft_id = _read(ledger, docs.make(spec, qr=True), gw)

    draft = _draft(ledger, draft_id)
    assert provider.calls == []  # code read all of it
    assert (draft["status"], draft["path"], draft["supplier_code"], draft["problems"], draft["assumptions"]) == (
        "pending", "qr", "S1", [], [],
    )  # fmt: skip
    proposal = draft["proposal"]
    assert (proposal["invoice_number"], proposal["invoice_date"], proposal["irn"]) == (
        spec.number,
        "2026-11-06",
        spec.irn_value,
    )
    assert [(ln["po_no"], ln["po_line_no"], ln["qty"], ln["unit_price"]) for ln in proposal["lines"]] == [
        (po_no, 1, "10", "100.00")
    ]
    assert (
        ledger.execute(text("select count(*) from invoice")).scalar_one() == 0
    )  # nothing is entered until a person says

    done = reading.confirm_draft(ledger, draft_id, 1, as_of=TODAY)

    assert (done.status, done.result) == ("approved", "matched")
    row = _row(ledger, done.no)
    assert (row["supplier_invoice_no"], row["irn"], row["total"], row["channel"]) == (
        spec.number,
        spec.irn_value,
        D("1180.00"),
        "upload",
    )
    after = _draft(ledger, draft_id)
    assert (after["status"], after["invoice_no"], after["decided_by"]) == ("applied", done.no, "user:1")
    assert (
        ledger.execute(text("select count(*) from audit_event where action = 'invoice_draft.confirm'")).scalar_one()
        == 1
    )


def test_two_lines_charges_and_in_state_tax_are_all_read_by_code(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    ledger.execute(text("update po set supplier_gstin = :g where no = :p"), {"g": S1_GSTIN, "p": po_no})
    ledger.commit()
    # one order line is open, so a second invoice row has nothing to map to: build the invoice from that one line, with freight
    spec = _spec(po_no, freight=D(100))
    gw, provider = _gateway("{}")

    draft = _draft(ledger, _read(ledger, docs.make(spec, qr=True), gw))

    assert provider.calls == [] and draft["path"] == "qr"
    assert draft["proposal"]["charges"] == [{"type": "freight", "amount": "100.00", "rate": "18"}]
    assert "taxed at 18%" in " ".join(draft["assumptions"]) and draft["status"] == "pending"


def test_a_photographed_e_invoice_is_read_through_ocr_and_its_code_with_no_model(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    gw, provider = _gateway("{}")

    draft = _draft(ledger, _read(ledger, docs.make(_spec(po_no), qr=True, kind="png"), gw, name="photo.png"))

    assert provider.calls == [] and (draft["status"], draft["path"], draft["problems"]) == ("pending", "qr", [])


def test_an_altered_irn_is_stopped_before_any_model_and_says_why(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no)
    forged = docs.pdf(docs.text_lines(spec), docs.qr_array(docs.qr_text(spec, doc_no="AT/2627/9999")))
    gw, provider = _gateway(_says(spec))

    draft = _draft(ledger, _read(ledger, forged, gw))

    assert provider.calls == []
    assert draft["status"] == "needs_person" and draft["proposal"] is None
    assert "IRN" in draft["problems"][0] and "altered" in draft["problems"][0]


def test_a_code_for_another_invoice_number_than_the_page_prints_is_flagged_for_ap(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no)  # the page prints AT/2627/0101
    other = "AT/2627/0102"
    code = docs.qr_array(docs.qr_text(spec, doc_no=other, irn=einvoice.irn_of(spec.gstin, spec.on, "INV", other)))
    gw, provider = _gateway(_says(spec))

    draft = _draft(ledger, _read(ledger, docs.pdf(docs.text_lines(spec), code), gw))

    assert draft["status"] == "needs_person" and draft["path"] != "qr"  # not taken from the code
    assert f"the invoice number {other} in the QR code is not the one printed" in draft["problems"][0]
    assert draft["proposal"]["invoice_number"] == spec.number  # the page as printed, not the code's number


def test_a_code_that_disagrees_with_the_page_does_not_put_its_irn_on_the_draft(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no)
    other_day = date(2026, 11, 7)  # the page prints 06/11/2026; only the date differs, so no other check fires
    code = docs.qr_array(
        docs.qr_text(spec, doc_date=other_day, irn=einvoice.irn_of(spec.gstin, other_day, "INV", spec.number))
    )
    gw, provider = _gateway(_says(spec))

    draft = _draft(ledger, _read(ledger, docs.pdf(docs.text_lines(spec), code), gw))

    assert draft["status"] == "needs_person" and "the invoice date 07 Nov 2026" in draft["problems"][0]
    assert draft["proposal"]["irn"] is None  # the code's IRN is another invoice's


def test_a_code_with_another_total_date_or_supplier_gstin_than_the_page_is_flagged_without_a_model() -> None:
    spec = _spec(None)
    code = einvoice.parse_qr_text(docs.qr_text(spec))
    assert code is not None
    page = "\n".join(docs.text_lines(spec))

    assert einvoice.page_mismatches(code, page) == []
    assert einvoice.page_mismatches(code, page + "\nrubbish " * 3) == []  # extra words change nothing
    wrong_total = einvoice.parse_qr_text(docs.qr_text(spec, total=D("9999.00")))
    wrong_date = einvoice.parse_qr_text(docs.qr_text(spec, doc_date=date(2026, 11, 7)))
    wrong_gstin = einvoice.parse_qr_text(docs.qr_text(spec, seller_gstin="29CCCCC0000C1ZG"))
    assert wrong_total and wrong_date and wrong_gstin
    assert "the total 9999.00" in einvoice.page_mismatches(wrong_total, page)[0]
    assert "the invoice date 07 Nov 2026" in einvoice.page_mismatches(wrong_date, page)[0]
    assert "supplier GSTIN 29CCCCC0000C1ZG" in einvoice.page_mismatches(wrong_gstin, page)[0]
    assert einvoice.page_mismatches(wrong_total, "scan") == []  # a page with no text gives nothing to compare


def test_the_total_is_found_in_the_ways_invoices_print_it() -> None:
    qr = einvoice.EInvoice(None, None, None, None, None, None, D("161955.00"), None, None, None, True)
    for printed in ("1,61,955.00", "161,955.00", "161955.00", "161955"):
        assert einvoice.page_mismatches(qr, f"Grand total Rs. {printed} only. " + "x" * 40) == [], printed
    assert einvoice.page_mismatches(
        qr, "Grand total 11,61,955.00 and 61,955.00 " + "x" * 40
    )  # not part of a bigger one


def test_a_total_printed_right_after_a_currency_marker_with_a_dot_is_found() -> None:
    qr = einvoice.EInvoice(None, None, None, None, None, None, D("161955.00"), None, None, None, True)
    for printed in (
        "Rs.1,61,955.00",
        "Rs.161955.00",
        "INR.161955",
        "inr.161,955.00",
        "\u20b9.1,61,955.00",
        "Rs 161955",
    ):
        assert einvoice.page_mismatches(qr, f"Grand total {printed} only. " + "x" * 40) == [], printed
    for printed in ("11,61,955.00", "x1,161955.00", "12.161955.00", ".161955.00", "0.161955"):
        assert einvoice.page_mismatches(qr, f"Grand total {printed} only. " + "x" * 40), (
            printed
        )  # part of another number


def test_a_code_that_names_another_suppliers_gstin_is_stopped(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no, gstin=S2_GSTIN)  # the invoice is Bravo's, the mail came from Alpha
    gw, provider = _gateway(_says(spec))

    draft = _draft(ledger, _read(ledger, docs.make(spec, qr=True), gw))

    assert provider.calls == []
    assert draft["status"] == "needs_person" and "another supplier" in draft["problems"][0]


def test_a_qr_code_that_does_not_fit_the_text_falls_back_to_the_model_which_must_agree(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no)
    code = docs.qr_array(docs.qr_text(spec, item_count=3))  # claims three items; the page shows one
    gw, provider = _gateway(_says(spec))

    draft = _draft(ledger, _read(ledger, docs.pdf(docs.text_lines(spec), code), gw))

    assert provider.calls == ["cheap"] and draft["path"] == "model" and draft["status"] == "pending"
    assert draft["qr"]["irn_ok"] is True  # the code is kept with the draft for the person to see


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("Freight charges", "freight"),
        ("FREIGHT", "freight"),
        ("Transportation charges", "freight"),
        ("Packing & Forwarding", "packing_forwarding"),
        ("Packing and forwarding charges", "packing_forwarding"),
        ("Insurance premium", "insurance"),
        ("Loading and unloading charges", "other"),
        ("Round off", "round_off"),
        ("Packing tape 50mm", None),  # one word beyond the list: a product
        ("Freight forwarder software licence", None),
        ("Copper winding wire", None),
        ("Premium bearings", None),
        ("", None),
    ],
)
def test_a_row_is_a_charge_only_when_every_word_of_its_description_is_on_the_closed_list(
    description: str, expected: str | None
) -> None:
    assert charge_rows.charge_type(description) == expected


def test_a_freight_row_the_model_read_as_an_item_becomes_a_charge_with_its_rate(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no, freight=D(100))
    page = [
        ln if not ln.startswith("Freight") else "2 Freight charges   1   100.00   100.00   18"
        for ln in docs.text_lines(spec)
    ]
    goods = ReadLine(description="Bearing", qty=D(10), unit_price=D(100), gst_rate=D(18), taxable=D(1000))
    freight = ReadLine(description="Freight charges", qty=D(1), unit_price=D(100), gst_rate=D(18), taxable=D(100))
    gw, provider = _gateway(_says(spec, freight=None, lines=[goods, freight]))

    draft = _draft(ledger, _read(ledger, docs.pdf(page), gw))

    assert draft["path"] == "model" and (draft["status"], draft["problems"]) == ("pending", [])
    assert draft["proposal"]["charges"] == [{"type": "freight", "amount": "100.00", "rate": "18"}]
    assert [(ln["description"], ln["qty"]) for ln in draft["proposal"]["lines"]] == [("Bearing", "10")]


def _ordered_as_a_line(ledger: Session, po_no: str, description: str) -> None:
    """The order itself has the service as its line (an order for freight, courier or insurance as such)."""
    ledger.execute(
        text("update po_line set description = :d, item_code = null where po_no = :p"), {"d": description, "p": po_no}
    )
    ledger.commit()


@pytest.mark.parametrize("description", ["Freight charges", "Courier charges", "Insurance premium"])
def test_a_freight_courier_or_insurance_row_that_is_a_line_of_the_order_stays_a_line(
    ledger: Session, outbox: Outbox, description: str
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    _ordered_as_a_line(ledger, po_no, description)
    spec = _spec(po_no, rows=[Row(description, D(10), D(100))])
    gw, provider = _gateway(_says(spec))

    draft = _draft(ledger, _read(ledger, docs.make(spec), gw))

    assert (draft["status"], draft["problems"]) == ("pending", [])
    assert draft["proposal"]["charges"] == []
    assert [(ln["po_no"], ln["po_line_no"], ln["description"]) for ln in draft["proposal"]["lines"]] == [
        (po_no, 1, description)
    ]


def test_a_lone_adjustment_row_is_not_dropped_as_a_round_off_but_left_for_a_person() -> None:
    assert charge_rows.charge_type("Adjustment") is None
    assert charge_rows.charge_type("Round off adjustment") == "round_off"
    assert charge_rows.charge_type("Rounding") == "round_off"
    assert charge_rows.charge_type("Freight adjustment") == "freight"
    d = reading.Draft()
    adjustment = ReadLine(description="Adjustment", qty=D(1), unit_price=D("-3.00"), taxable=D("-3.00"))
    round_off = ReadLine(description="Round off", qty=D(1), unit_price=D("0.40"), taxable=D("0.40"))

    kept = reading._without_charge_rows(d, [adjustment, round_off], [], [])

    assert kept == [adjustment]  # the round off is left out, the adjustment goes on to a person


# ---- a document without a code: the model, checked ---------------------------------------------


def test_a_plain_pdf_is_read_by_the_model_checked_against_its_text_and_confirmed(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no)
    gw, provider = _gateway(_says(spec))

    draft_id = _read(ledger, docs.make(spec), gw)

    draft = _draft(ledger, draft_id)
    assert provider.calls == ["cheap"]
    assert (draft["status"], draft["path"], draft["problems"], draft["prompt_version"]) == (
        "pending",
        "model",
        [],
        step.PROMPT_VERSION,
    )
    assert draft["model"] == "fake/cheap" and D(str(draft["confidence"])) == D("0.95")
    done = reading.confirm_draft(ledger, draft_id, 1, as_of=TODAY)
    assert (done.status, done.result) == ("approved", "matched")


def test_given_an_unreliable_invoice_reading_when_review_is_needed_then_ap_gets_a_named_task(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    address = f"ap{sfx}@x.example"
    ap = users.create_user(slug, address, PASSWORD, "Accounts payable", "AP")
    spec = _spec(po_no)
    invented = _says(
        spec, lines=[ReadLine(description="Bearing", qty=D(12), unit_price=D(100), gst_rate=D(18), taxable=D(1200))]
    )
    gw, provider = _gateway(invented, strong=(invented,))

    draft_id = _read(ledger, docs.make(spec), gw)

    draft = _draft(ledger, draft_id)
    assert provider.calls == ["cheap", "strong"]  # the stronger model was tried and was no better
    assert draft["status"] == "needs_person" and draft["problems"][0].startswith(
        "the assistant's reading was not reliable"
    )
    proposal = draft["proposal"]  # the invented line is not kept: the row printed is read by code, and a person checks
    assert (proposal["invoice_number"], proposal["read_by"]) == (spec.number, "model")
    assert [(ln["qty"], ln["unit_price"]) for ln in proposal["lines"]] == [("10", "100.00")]
    with pytest.raises(reading.ReadingError, match="problems"):
        reading.confirm_draft(ledger, draft_id, 1, as_of=TODAY)
    title = f"Check the invoice {spec.number} from Alpha Traders"
    assert ledger.execute(text("select title, assignee from task where kind = 'ai_review'")).one() == (title, ap)
    assert (
        ledger.execute(
            text("select to_addr from email_message where direction = 'out' and subject = :s"), {"s": title}
        ).scalar_one()
        == address
    )


def test_a_reading_the_model_is_unsure_of_is_not_used(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no)
    gw, _ = _gateway(_says(spec, confidence=0.3), strong=(_says(spec, confidence=0.3),))

    draft = _draft(ledger, _read(ledger, docs.make(spec), gw))

    assert draft["status"] == "needs_person" and any("below 0.6" in p for p in draft["problems"])


def test_a_stronger_model_is_used_when_the_first_answer_fails_the_check(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no)
    gw, provider = _gateway(_says(spec, invoice_number="AT/2627/0999"), strong=(_says(spec),))

    draft = _draft(ledger, _read(ledger, docs.make(spec), gw))

    assert (
        provider.calls == ["cheap", "strong"]
        and draft["status"] == "pending"
        and draft["proposal"]["invoice_number"] == spec.number
    )


def test_a_total_that_is_not_the_sum_of_the_lines_by_our_rules_is_a_problem(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no, wrong_total=D("1250.00"))  # the page says 1,250.00; the line and tax make 1,180.00
    gw, _ = _gateway(_says(spec, total=D("1250.00")))

    draft = _draft(ledger, _read(ledger, docs.make(spec), gw))

    assert draft["status"] == "needs_person"
    assert any("1,180" in p and "1,250.00" in p for p in draft["problems"])


def test_an_invoice_line_with_no_order_line_to_go_to_leaves_the_draft_for_a_person(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no, rows=[Row("Bearing", D(10), D(100)), Row("Gasket kit", D(2), D(50))])
    gw, _ = _gateway(_says(spec))

    draft = _draft(ledger, _read(ledger, docs.make(spec), gw))

    assert draft["status"] == "needs_person"
    assert any("Gasket kit" in p for p in draft["problems"])


def test_a_row_with_no_order_line_stays_on_the_draft_marked_so_ap_can_map_it_by_position(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    po_no, _ = _goods(ledger)
    spec = _spec(po_no, rows=[Row("Bearing", D(10), D(100)), Row("Gasket kit", D(2), D(50))])
    draft_id = _read(ledger, docs.make(spec), _gateway(_says(spec))[0])

    draft = _draft(ledger, draft_id)

    assert draft["status"] == "needs_person"
    rows = [(ln["description"], ln["po_line_no"], ln["unmatched"]) for ln in draft["proposal"]["lines"]]
    assert rows == [("Bearing", 1, False), ("Gasket kit", None, True)], draft["problems"]  # keeps what was read
    assert draft["proposal"]["lines"][1]["qty"] == "2" and draft["proposal"]["lines"][1]["unit_price"] == "50"
    with pytest.raises(invoices.InvoiceInputError, match="needs its order number and line number"):
        reading.confirm_draft(
            ledger, draft_id, 1, as_of=TODAY, edits={"invoice_number": draft["proposal"]["invoice_number"]}
        )
    ledger.rollback()
    done = reading.confirm_draft(
        ledger, draft_id, 1, as_of=TODAY, edits={"lines": {"1": {"po_no": po_no, "po_line_no": 1}}}
    )  # AP picks the order line of the second row by its position
    assert (
        ledger.execute(text("select count(*) from invoice_line where invoice_no = :n"), {"n": done.no}).scalar_one()
        == 2
    )


def test_the_only_open_line_is_assumed_and_said_so_and_a_person_still_decides(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no, rows=[Row("Hex shaft coupling", D(10), D(100))])
    gw, _ = _gateway(_says(spec))

    draft = _draft(ledger, _read(ledger, docs.make(spec), gw))

    assert draft["status"] == "pending" and draft["problems"] == []
    assert "only line open" in draft["assumptions"][0]


def test_two_order_lines_that_fit_a_description_equally_well_are_not_guessed() -> None:
    pool = [
        reading.Candidate("PO-1", 1, None, "Bearing", D(5), D(100), D(18)),
        reading.Candidate("PO-2", 1, None, "Bearing", D(5), D(100), D(18)),
        reading.Candidate("PO-2", 2, None, "Seal", D(5), D(10), D(18)),
    ]

    none, problem, _ = reading.map_line("Bearing", [], None, pool)
    named, _, _ = reading.map_line("Bearing", ["PO-2"], None, pool)
    numbered, _, _ = reading.map_line("whatever it says", ["PO-2"], 2, pool)

    assert none is None and "could not tell which order line" in (problem or "")
    assert (named and named.po_no, numbered and numbered.po_line_no) == (
        "PO-2",
        2,
    )  # the order named, or its line number, decides


def test_a_gstin_on_the_page_that_belongs_to_another_supplier_is_a_problem(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no)
    wrong = _says(spec, supplier_gstin=S2_GSTIN)
    page = docs.pdf([ln.replace(spec.gstin, S2_GSTIN) for ln in docs.text_lines(spec)])  # Alpha's mail, Bravo's GSTIN

    draft = _draft(ledger, _read(ledger, page, _gateway(wrong)[0]))

    assert draft["status"] == "needs_person" and any("is that of S2" in p for p in draft["problems"])


def test_a_credit_note_must_name_the_invoice_it_is_for(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    first = invoices.enter_invoice(
        ledger,
        invoices.InvoiceIn(
            "S1",
            "AT/2627/0101",
            TODAY,
            [invoices.InvLine(po_no, 1, D(10), D(100))],
            supplier_gstin=S1_GSTIN,
            buyer_gstin="29BBBBB0000B1ZP",
        ),
        1,
        as_of=TODAY,
    )
    credit = _spec(
        po_no, credit_note=True, number="AT/CN/01", rows=[Row("Bearing", D(2), D(100))], ref_invoice="AT/2627/0101"
    )
    bare = _spec(po_no, credit_note=True, number="AT/CN/02", rows=[Row("Bearing", D(2), D(100))])

    ok = _draft(ledger, _read(ledger, docs.make(credit), _gateway(_says(credit))[0]))
    missing = _draft(ledger, _read(ledger, docs.make(bare), _gateway(_says(bare))[0]))

    assert (
        ok["status"] == "pending"
        and ok["proposal"]["ref_invoice_no"] == first.no
        and ok["proposal"]["doc_type"] == "credit_note"
    )
    assert missing["status"] == "needs_person" and "which invoice" in " ".join(missing["problems"])
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "An AP", "AP")
    response = client.get(f"/api/invoice-drafts/{ok['id']}", headers=_headers(slug, ap, "AP"))
    assert response.status_code == 200
    assert response.json()["ref_invoice_no"] == first.no
    assert response.json()["eway_bill"] is None


# ---- who may be read ------------------------------------------------------------------------------


def test_mail_from_someone_who_is_not_a_known_supplier_is_never_shown_to_a_model(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no, gstin="27ZZZZZ0000Z1Z5")  # a GSTIN nobody has on file
    gw, provider = _gateway(_says(spec))

    draft = _draft(ledger, _read(ledger, docs.make(spec), gw, sender="Mallory <pay-me@evil.example>"))

    assert provider.calls == []
    assert draft["status"] == "needs_person" and draft["supplier_code"] is None
    assert "not read automatically" in draft["problems"][0]


def test_an_unknown_sender_is_still_placed_when_the_document_carries_a_gstin_on_file(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no)
    gw, provider = _gateway(_says(spec))

    draft = _draft(ledger, _read(ledger, docs.make(spec), gw, sender="Accounts <accounts@alpha-traders.example>"))

    assert draft["supplier_code"] == "S1" and provider.calls == ["cheap"]  # the GSTIN is Alpha's


def test_a_document_that_cannot_be_read_becomes_a_task_not_an_error(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    _goods(ledger)
    gw, provider = _gateway("{}")

    draft = _draft(ledger, _read(ledger, b"%PDF-1.4 truncated", gw))

    assert provider.calls == [] and draft["status"] == "needs_person" and "could not be read" in draft["problems"][0]


def test_the_same_file_twice_is_one_draft_and_one_reading(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no)
    gw, provider = _gateway(_says(spec))
    data = docs.make(spec)

    first, second = _read(ledger, data, gw), _read(ledger, data, gw)

    assert first == second and provider.calls == ["cheap"]
    assert ledger.execute(text("select count(*) from invoice_draft")).scalar_one() == 1


# ---- the person's decision ---------------------------------------------------------------------


def test_ap_can_correct_a_quantity_and_the_three_way_match_still_decides(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    draft_id = _read(ledger, docs.make(_spec(po_no), qr=True), _gateway("{}")[0])

    done = reading.confirm_draft(ledger, draft_id, 1, as_of=TODAY, edits={"lines": {"0": {"qty": "6"}}})

    assert (done.status, done.result) == ("approved", "matched")
    row = _row(ledger, done.no)
    assert row["taxable"] == D("600.00") and row["total"] == D("708.00")  # the amounts follow the corrected quantity
    assert ledger.execute(text("select invoiced_qty from po_line")).scalar_one() == D("6")


def test_a_correction_that_cannot_be_read_is_refused_and_leaves_the_draft_open(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    draft_id = _read(ledger, docs.make(_spec(po_no), qr=True), _gateway("{}")[0])

    with pytest.raises((ValueError, KeyError, IndexError, ArithmeticError)):
        reading.confirm_draft(ledger, draft_id, 1, as_of=TODAY, edits={"lines": {"5": {"qty": "6"}}})
    ledger.rollback()

    assert _draft(ledger, draft_id)["status"] == "pending"


def test_a_duplicate_of_an_invoice_on_file_is_caught_when_the_second_draft_is_confirmed(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no)
    first = _read(ledger, docs.make(spec, qr=True), _gateway("{}")[0])
    again = _read(
        ledger,
        docs.pdf([*docs.text_lines(spec), "DUPLICATE COPY"], docs.qr_array(docs.qr_text(spec))),
        _gateway("{}")[0],
    )
    assert first != again  # different bytes, so a different document

    one = reading.confirm_draft(ledger, first, 1, as_of=TODAY)
    two = reading.confirm_draft(ledger, again, 1, as_of=TODAY)

    assert one.status == "approved" and two.status == "cancelled" and two.duplicate_of == one.no


def test_a_draft_says_before_confirm_that_its_number_is_already_on_file(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no)
    first = _read(ledger, docs.make(spec, qr=True), _gateway("{}")[0])
    again = _read(
        ledger,
        docs.pdf([*docs.text_lines(spec), "DUPLICATE COPY"], docs.qr_array(docs.qr_text(spec))),
        _gateway("{}")[0],
    )
    assert reading.draft_warnings(ledger, _draft(ledger, again)) == []

    one = reading.confirm_draft(ledger, first, 1, as_of=TODAY)

    assert reading.draft_warnings(ledger, _draft(ledger, again)) == [
        f"The same invoice number is already on file as {one.no}"
    ]
    assert reading.draft_warnings(ledger, _draft(ledger, first)) == []  # applied: nothing left to warn about


def _buyer_gstin_of(db: Session, draft_id: int, gstin: str) -> dict[str, Any]:
    db.execute(
        text(
            "update invoice_draft set proposal = jsonb_set(proposal, '{buyer_gstin}', to_jsonb(cast(:g as text))) where id = :i"
        ),
        {"g": gstin, "i": draft_id},
    )
    return _draft(db, draft_id)


def test_a_draft_says_before_confirm_that_the_buyer_gstin_is_malformed_or_not_the_orders(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    po_no, _ = _goods(ledger)
    draft_id = _read(ledger, docs.make(_spec(po_no)), _gateway(_says(_spec(po_no)))[0])
    assert reading.draft_warnings(ledger, _draft(ledger, draft_id)) == []

    bad = _buyer_gstin_of(ledger, draft_id, "27APXCA0000P1ZZ")  # the check character is wrong
    assert reading.draft_warnings(ledger, bad) == ["27APXCA0000P1ZZ is not a valid GSTIN"]
    with pytest.raises(invoices.InvoiceInputError, match="27APXCA0000P1ZZ is not a valid GSTIN"):
        reading.confirm_draft(ledger, draft_id, 1, as_of=TODAY)  # the words are Confirm's own

    other = "24" + S1_GSTIN[2:14]
    other += gstin_check_char(other)
    elsewhere = _buyer_gstin_of(ledger, draft_id, other)
    [words] = reading.draft_warnings(ledger, elsewhere)
    assert other in words and "the order was placed with" in words


def test_a_draft_dismissed_or_applied_has_no_warnings_and_the_api_sends_them_with_the_draft(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    po_no, logins = _goods(ledger)
    draft_id = _read(ledger, docs.make(_spec(po_no)), _gateway(_says(_spec(po_no)))[0])
    _buyer_gstin_of(ledger, draft_id, "27APXCA0000P1ZZ")
    ledger.commit()
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = users.create_user(slug, f"apw{sfx}@x.example", PASSWORD, "An AP", "AP")

    body = client.get(f"/api/invoice-drafts/{draft_id}", headers=_headers(slug, ap, "AP")).json()

    assert body["warnings"] == ["27APXCA0000P1ZZ is not a valid GSTIN"]
    reading.dismiss_draft(ledger, draft_id, 1)
    assert reading.draft_warnings(ledger, _draft(ledger, draft_id)) == []


def test_an_order_printed_that_is_not_an_open_order_of_the_supplier_is_noted_with_the_order_used(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    po_no, _ = _goods(ledger)
    spec = _spec("PO-ZZ-1")

    draft = _draft(ledger, _read(ledger, docs.make(spec), _gateway(_says(spec))[0]))

    assert draft["proposal"]["lines"][0]["po_no"] == po_no  # matched by item, as before
    assert draft["assumptions"] == [
        f"The invoice prints order PO-ZZ-1, not an order that is open for S1; its lines were matched to {po_no} by item"
    ]


def test_an_order_printed_that_belongs_to_another_supplier_is_named_as_that(
    ledger: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    po_no, _ = _goods(ledger)
    ledger.execute(text("create temp table other_po as select * from po where no = :n"), {"n": po_no})
    ledger.execute(text("update other_po set no = 'PO-ZZ-2', supplier_code = 'S2', portal_id = 987654321"))
    ledger.execute(text("insert into po overriding system value select * from other_po"))
    spec = _spec("PO-ZZ-2")

    draft = _draft(ledger, _read(ledger, docs.make(spec), _gateway(_says(spec))[0]))

    assert draft["assumptions"] == [
        f"The invoice prints order PO-ZZ-2, an order of S2, not of S1; its lines were matched to {po_no} by item"
    ]


def test_an_order_printed_that_is_the_suppliers_own_adds_no_note(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no)

    draft = _draft(ledger, _read(ledger, docs.make(spec), _gateway(_says(spec))[0]))

    assert draft["assumptions"] == []


def test_a_dismissed_draft_cannot_be_confirmed_and_both_decisions_are_audited(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    draft_id = _read(ledger, docs.make(_spec(po_no), qr=True), _gateway("{}")[0])

    reading.dismiss_draft(ledger, draft_id, 1, "not ours")

    with pytest.raises(reading.ReadingError, match="dismissed"):
        reading.confirm_draft(ledger, draft_id, 1, as_of=TODAY)
    assert _draft(ledger, draft_id)["decision_note"] == "not ours"
    assert (
        ledger.execute(
            text("select count(*) from audit_event where action in ('invoice_draft.create', 'invoice_draft.dismiss')")
        ).scalar_one()
        == 2
    )


def test_a_draft_with_problems_cannot_be_confirmed_unchanged(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no, rows=[Row("Bearing", D(10), D(100)), Row("Gasket kit", D(2), D(50))])
    draft_id = _read(ledger, docs.make(spec), _gateway(_says(spec))[0])

    with pytest.raises(reading.ReadingError, match="problems"):
        reading.confirm_draft(ledger, draft_id, 1, as_of=TODAY)


# ---- the autonomy gate is locked (OP-13 interim, 10.10.2) ---------------------------------------


def test_the_invoice_read_gate_is_locked_and_every_clean_draft_waits_for_ap(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, logins = _goods(ledger)
    first = _read(ledger, docs.make(_spec(po_no), qr=True), _gateway("{}")[0])
    assert _draft(ledger, first)["status"] == "pending"  # AP confirms every invoice

    with pytest.raises(ValueError, match="always decided by a person"):
        autonomy.configure(ledger, sod.user(1), "invoice.read", level="auto")  # D54: never automatic
    po2, _ = _goods(ledger, qty="5", price="40", logins=logins)
    second = _read(
        ledger,
        docs.make(_spec(po2, number="AT/2627/0202", rows=[Row("Bearing", D(5), D(40))]), qr=True),
        _gateway("{}")[0],
    )
    assert _draft(ledger, second)["status"] == "pending"
    assert ledger.execute(text("select count(*) from invoice")).scalar_one() == 0


def test_a_doubtful_reading_still_waits_for_a_person(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no, wrong_total=D("1250.00"))
    draft = _draft(ledger, _read(ledger, docs.make(spec), _gateway(_says(spec, total=D("1250.00")))[0]))
    assert draft["status"] == "needs_person" and ledger.execute(text("select count(*) from invoice")).scalar_one() == 0


# ---- the mailbox and the API ---------------------------------------------------------------------


def _mail(to: str, sender: str, attachments: list[tuple[str, str, bytes]]) -> IncomingMail:
    return IncomingMail(
        message_id=f"<{uuid.uuid4().hex}@supplier>", in_reply_to=None, references=[], from_addr=sender, to_addrs=[to],
        subject="Invoice", body="Please find our invoice attached.", sent_at=None, attachments=attachments, raw=b"raw",
    )  # fmt: skip


def _queued(slug: str, kind: str) -> list[str]:
    with worker.tenants.control_engine().connect() as c:
        rows = c.execute(
            text("select payload->>'email_id' from job where tenant_slug = :t and kind = :k order by id"),
            {"t": slug, "k": kind},
        ).all()
    return [r[0] for r in rows]


def test_mail_to_the_invoice_mailbox_queues_a_job_and_the_job_reads_every_attachment(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    ledger.execute(
        text("insert into org_setting (key, value) values ('invoice_receipt_mailbox', 'invoices@cbcpl.example')")
    )
    ledger.commit()
    spec = _spec(po_no)
    pdf = docs.make(spec, qr=True)

    email_id = emails.ingest(
        ledger,
        ledger.info["slug"],
        _mail(
            "invoices@cbcpl.example",
            S1_MAIL,
            [("inv.pdf", "application/pdf", pdf), ("terms.txt", "text/plain", b"terms")],
        ),
    )

    assert _queued(ledger.info["slug"], "read_invoice_email") == [str(email_id)]
    gw, provider = _gateway("{}")
    ids = reading.read_email(ledger, ledger.info["slug"], int(email_id or 0), gw, as_of=TODAY)  # type: ignore[arg-type]
    assert len(ids) == 1 and provider.calls == []  # the text file is not an invoice document
    draft = _draft(ledger, ids[0])
    assert (draft["source"], draft["email_id"], draft["status"], draft["path"]) == ("email", email_id, "pending", "qr")
    assert (
        reading.read_email(ledger, ledger.info["slug"], int(email_id or 0), gw, as_of=TODAY) == []
    )  # reading it again adds nothing


def test_mail_to_any_other_address_is_not_taken_for_an_invoice(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    ledger.execute(
        text("insert into org_setting (key, value) values ('invoice_receipt_mailbox', 'invoices@cbcpl.example')")
    )
    ledger.commit()

    emails.ingest(
        ledger,
        ledger.info["slug"],
        _mail("someone@cbcpl.example", S1_MAIL, [("inv.pdf", "application/pdf", docs.make(Spec(), qr=True))]),
    )

    assert _queued(ledger.info["slug"], "read_invoice_email") == []


def test_a_mail_from_a_stranger_to_the_invoice_mailbox_makes_a_draft_for_a_person_and_no_model_call(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    ledger.execute(
        text("insert into org_setting (key, value) values ('invoice_receipt_mailbox', 'invoices@cbcpl.example')")
    )
    ledger.commit()
    spec = _spec(po_no, gstin="27ZZZZZ0000Z1Z5")
    email_id = emails.ingest(
        ledger,
        ledger.info["slug"],
        _mail("invoices@cbcpl.example", "Mallory <m@evil.example>", [("inv.pdf", "application/pdf", docs.make(spec))]),
    )
    gw, provider = _gateway(_says(spec))

    (draft_id,) = reading.read_email(ledger, ledger.info["slug"], int(email_id or 0), gw, as_of=TODAY)  # type: ignore[arg-type]

    assert provider.calls == [] and _draft(ledger, draft_id)["status"] == "needs_person"


def test_a_mail_with_no_invoice_document_is_a_draft_that_says_so(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    ledger.execute(
        text("insert into org_setting (key, value) values ('invoice_receipt_mailbox', 'invoices@cbcpl.example')")
    )
    ledger.commit()
    email_id = emails.ingest(ledger, ledger.info["slug"], _mail("invoices@cbcpl.example", S1_MAIL, []))

    (draft_id,) = reading.read_email(ledger, ledger.info["slug"], int(email_id or 0), _gateway("{}")[0], as_of=TODAY)  # type: ignore[arg-type]

    draft = _draft(ledger, draft_id)
    assert (
        draft["status"] == "needs_person"
        and "no invoice document" in draft["problems"][0]
        and draft["supplier_code"] == "S1"
    )


def test_ap_uploads_reads_and_confirms_over_the_api_and_others_cannot(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, logins = _goods(ledger)
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "An AP", "AP")
    h_ap, h_buyer = _headers(slug, ap, "AP"), _headers(slug, logins["buyer"], "Buyer")
    spec = _spec(po_no)
    pdf = docs.make(spec)
    gw, provider = _gateway(_says(spec))
    ui_api.use_gateway(gw)
    try:
        files = {"file": ("inv.pdf", pdf, "application/pdf")}
        assert client.post("/api/invoice-drafts/upload", files=files).status_code == 401
        assert client.post("/api/invoice-drafts/upload", files=files, headers=h_buyer).status_code == 403
        assert (
            client.post(
                "/api/invoice-drafts/upload", files={"file": ("x.exe", b"MZ", "application/octet-stream")}, headers=h_ap
            ).status_code
            == 422
        )

        up = client.post("/api/invoice-drafts/upload", files=files, headers=h_ap)
    finally:
        ui_api.use_gateway(None)

    assert up.status_code == 201 and provider.calls == ["cheap"]
    body = up.json()
    assert (body["status"], body["path"], body["supplier_code"], body["number"], body["total"]) == (
        "pending",
        "model",
        "S1",
        spec.number,
        "1180.00",
    ) or body["total"] == "1180"
    assert body["lines"][0]["po_no"] == po_no
    assert [d["id"] for d in client.get("/api/invoice-drafts", headers=h_ap).json()] == [body["id"]]
    draft = client.get(f"/api/invoice-drafts/{body['id']}", headers=h_ap).json()
    assert draft["filename"] == "inv.pdf"
    assert draft["document_id"] == body["document_id"]
    assert "document_id" not in client.get("/api/invoice-drafts", headers=h_ap).json()[0]
    source = client.get(f"/api/files/{draft['document_id']}", headers=h_ap)
    assert source.status_code == 200 and source.content == pdf
    assert client.post(f"/api/invoice-drafts/{body['id']}/confirm", json={}, headers=h_buyer).status_code == 403

    done = client.post(f"/api/invoice-drafts/{body['id']}/confirm", json={}, headers=h_ap)

    assert done.status_code == 200 and (done.json()["status"], done.json()["result"]) == ("approved", "matched")
    invoice = client.get(f"/api/invoices/{done.json()['invoice']}", headers=h_ap).json()
    assert [(doc["document_id"], doc["filename"]) for doc in invoice["documents"]] == [
        (draft["document_id"], "inv.pdf")
    ]
    assert (
        client.post(f"/api/invoice-drafts/{body['id']}/confirm", json={}, headers=h_ap).status_code == 409
    )  # only once
    assert client.post(f"/api/invoice-drafts/{body['id']}/dismiss", json={}, headers=h_ap).status_code == 409
    assert client.get("/api/invoice-drafts", headers=h_ap).json() == []  # nothing left to do
    assert client.get("/api/invoice-drafts/9999", headers=h_ap).status_code == 404
    assert client.get("/api/invoice-drafts").status_code == 401


def test_the_invoice_decision_is_in_the_automation_catalogue() -> None:
    from p2p.platform import setup_api

    assert "invoice.read" in setup_api.DECISIONS


# ---- bills without an order (block 10) -----------------------------------------------------------


def _bill_spec(number: str = "SNL/2627/0461", on: date = date(2026, 11, 30), **kw: Any) -> Spec:
    rows = kw.pop("rows", None) or [Row("Internet lease line, 100 Mbps", D(1), D("15000"), D(18))]
    return Spec(
        supplier_name="Alpha Traders", gstin=S1_GSTIN, buyer_gstin="27APXCA0000P1ZL", number=number, on=on,
        po_no=None, rows=rows, **kw,
    )  # fmt: skip


def test_m1_the_senders_verdict_decides_whether_a_mail_is_read_at_all(bills: Session, outbox: Outbox) -> None:  # noqa: F811
    _enter(bills, number="SNL/2627/0458", on=date(2026, 11, 23))
    gw, provider = _gateway("{}")
    spec = _bill_spec()

    passing = _draft(bills, ledger_draft(bills, docs.make(spec, qr=True), gw, auth={"verdict": "pass"}))
    assert provider.calls == [] and passing["status"] == "pending" and passing["path"] == "qr"
    assert (passing["kind"], passing["sender_verdict"]) == ("non_po", "pass")
    proposal = passing["proposal"]
    assert (proposal["kind"], proposal["category_code"], proposal["cost_centre_code"]) == ("non_po", "UTL", "CC-ADM")
    assert any("cost centre CC-ADM" in a for a in passing["assumptions"])

    none = _draft(
        bills, ledger_draft(bills, docs.make(_bill_spec("SNL/2627/0462"), qr=True), gw, auth={"verdict": "none"})
    )
    assert "the sender could not be authenticated" in none["assumptions"]
    assert none["status"] == "pending"

    before = provider.calls
    failed = _draft(
        bills,
        ledger_draft(
            bills, docs.make(_bill_spec("SNL/2627/0463"), qr=True), gw, auth={"verdict": "fail", "failed": "dmarc=fail"}
        ),
    )
    assert provider.calls == before and failed["path"] == "none" and failed["status"] == "needs_person"
    assert "failed its authentication" in failed["problems"][0]
    assert bills.execute(text("select count(*) from task where kind = 'invoice_sender_check'")).scalar_one() == 1

    stranger = _draft(
        bills,
        ledger_draft(
            bills, docs.make(_bill_spec("SNL/2627/0464"), qr=True), gw, sender="Someone <billing@elsewhere.example>"
        ),
    )
    assert stranger["status"] == "pending" and any("not a registered contact" in a for a in stranger["assumptions"])


def ledger_draft(
    db: Session,
    data: bytes,
    gw: Any,
    *,
    auth: dict[str, Any] | None = None,
    sender: str | None = "Alpha Traders <s1@supplier.example>",
    document_id: int | None = None,
) -> int:
    return reading.read_document(
        db, db.info["slug"], data, "bill.pdf", source="email", gateway=gw, as_of=date(2026, 11, 30),
        sender=sender, received_on=date(2026, 11, 27), received_at=datetime(2026, 11, 27, 9, 0, tzinfo=UTC),
        auth=auth, document_id=document_id,
    )  # fmt: skip


def _copy_document(db: Session, name: str = "bill.pdf") -> int:
    return int(
        db.execute(
            text(
                "insert into document (doc_type, filename, content_type, size, sha256, storage_key) values "
                "('invoice_evidence', :n, 'application/pdf', 1, :h, :k) returning id"
            ),
            {"n": name, "h": f"h-{name}", "k": f"k-{name}"},
        ).scalar_one()
    )


def test_m2_a_mailed_bill_keeps_the_day_the_mail_was_stored(bills: Session, outbox: Outbox) -> None:  # noqa: F811
    _enter(bills, number="SNL/2627/0458", on=date(2026, 11, 23))
    gw, _ = _gateway("{}")
    draft_id = ledger_draft(
        bills, docs.make(_bill_spec("SNL/2627/0470", on=date(2026, 11, 27), rows=[Row("Internet lease line, 100 Mbps", D(1), D("16000"), D(18))]), qr=True), gw,
        auth={"verdict": "pass"}, document_id=_copy_document(bills),
    )  # fmt: skip

    done = reading.confirm_draft(bills, draft_id, bills.info["bills"]["ap"], as_of=date(2026, 11, 30))

    assert _row(bills, done.no)["received_on"] == date(2026, 11, 27)


def test_a1_the_gate_is_locked_and_a_clean_bill_read_waits_for_ap(bills: Session, outbox: Outbox) -> None:  # noqa: F811
    with pytest.raises(ValueError, match="always decided by a person"):
        autonomy.configure(bills, sod.user(bills.info["bills"]["ap"]), "invoice.read", level="auto")
    _enter(bills, number="SNL/2627/0458", on=date(2026, 11, 23))
    gw, _ = _gateway("{}")
    draft = _draft(
        bills, ledger_draft(bills, docs.make(_bill_spec("SNL/2627/0471"), qr=True), gw, auth={"verdict": "pass"})
    )
    assert draft["status"] == "pending" and bills.execute(text("select count(*) from invoice")).scalar_one() == 1


@pytest.mark.parametrize("path", ["qr", "model"])
def test_g3_a_debit_note_is_read_as_one_and_must_name_its_invoice(bills: Session, outbox: Outbox, path: str) -> None:  # noqa: F811
    original = _enter(bills, number="SNL/2627/0458", on=date(2026, 11, 23), taxable="12000.00")
    spec = _bill_spec("SNL/DBN/0459", on=TODAY, debit_note=True, ref_invoice=None)
    qr = path == "qr"
    gw, provider = _gateway("{}" if qr else _says(spec))
    ap = bills.info["bills"]["ap"]

    draft_id = _read(bills, docs.make(spec, qr=qr), gw, name="debit.pdf")
    draft = _draft(bills, draft_id)

    assert provider.calls == ([] if qr else ["cheap"])
    assert (draft["path"], draft["status"], draft["kind"], draft["proposal"]["doc_type"]) == (
        path, "needs_person", "po", "debit_note",
    )  # fmt: skip
    assert draft["problems"] == ["a debit note must say which invoice it is for"]
    (line,) = draft["proposal"]["lines"]
    assert (line["po_no"], line["po_line_no"], D(line["taxable"])) == (None, None, D("15000.00"))

    with pytest.raises(reading.ReadingError, match="must say which invoice"):
        reading.confirm_draft(bills, draft_id, ap, as_of=TODAY, edits={"invoice_number": spec.number + "-EDIT"})
    assert _draft(bills, draft_id)["status"] == "needs_person"

    done = reading.confirm_draft(bills, draft_id, ap, as_of=TODAY, edits={"ref_invoice_no": original.no})
    row = _row(bills, done.no)
    assert (done.status, row["status"], row["type"], row["ref_invoice_no"]) == (
        "received", "received", "debit_note", original.no,
    )  # fmt: skip
    assert (row["taxable"], row["cgst"], row["sgst"], row["total"]) == (
        D("15000.00"), D("1350.00"), D("1350.00"), D("17700.00"),
    )  # fmt: skip
    assert bills.execute(text("select free_line from invoice_line where invoice_no = :n"), {"n": done.no}).scalar_one()
    notes.approve(bills, done.no, bills.info["bills"]["finance"])
    assert _row(bills, done.no)["status"] == "approved"


def test_a_bill_with_no_order_is_read_by_code_and_by_the_model_into_a_bill_draft(
    bills: Session, outbox: Outbox
) -> None:  # noqa: F811
    _enter(bills, number="SNL/2627/0458", on=date(2026, 11, 23))
    gw, provider = _gateway("{}")
    by_code = _draft(
        bills, ledger_draft(bills, docs.make(_bill_spec("SNL/2627/0480"), qr=True), gw, auth={"verdict": "pass"})
    )
    assert provider.calls == [] and (by_code["kind"], by_code["proposal"]["category_code"]) == ("non_po", "UTL")

    spec = _bill_spec("SNL/2627/0481")
    gw2, provider2 = _gateway(_says(spec))
    by_model = _draft(bills, ledger_draft(bills, docs.make(spec), gw2, auth={"verdict": "pass"}))
    assert provider2.calls == ["cheap"]
    assert (by_model["kind"], by_model["proposal"]["category_code"]) == ("non_po", "UTL")
    assert by_model["proposal"]["lines"][0]["po_no"] is None


@pytest.mark.parametrize("hsn", ["7409", "740911", "74091100"])
def test_an_hsn_code_between_the_description_and_the_quantity_does_not_hide_the_item_row(hsn: str) -> None:
    # given a GST invoice row in the usual order (description, HSN, quantity, rate, GST, taxable),
    # when the model's line is checked against the text, then the HSN code is not taken for the quantity
    line = ReadLine(description="Annealed copper earthing strip", qty=D(30), unit_price=D(880), taxable=D(26400))
    row = f"1 Annealed copper earthing strip NSW-CU-TAPE {hsn} 30 KGS Rs 880.00 18% Rs 26,400.00"
    assert ir_row(line, row)
    # a quantity that really is a 4-digit number is still the quantity
    big = ReadLine(description="Feed-through terminal", qty=D(1000), unit_price=D(58), taxable=D(58000))
    assert ir_row(big, "1 Feed-through terminal 1000 NOS 58.00 58,000.00")
    assert not ir_row(line, "1 Annealed copper earthing strip 74091100 31 KGS 880.00 26,400.00")


def ir_row(line: ReadLine, row: str) -> bool:
    from p2p.ai_steps.invoice_reading import _row_has_values  # noqa: PLC0415 - the row check on its own

    return _row_has_values(line, row)


# ---- the usual Indian layouts, a partial reading, and code reading the text when the model's reading cannot be used ----

SAMPLES = Path(__file__).parent / "fixtures" / "invoices"
AAROHI_POOL = [
    reading.Candidate(
        "PO-VAD-2627-00003", 1, "NSW-ACB-1600", "1600 A drawout air circuit breaker", D(5), D(124500), D(18)
    )
]


def _answer(spec: Spec, **over: Any) -> InvoiceReading:
    return InvoiceReading.model_validate_json(_says(spec, **over))


def _sample(fuses: int) -> str:
    name = (
        "Aarohi-invoice-AAR-2627-0912-MATCHES.pdf"
        if fuses == 16
        else "Aarohi-invoice-AAR-2627-0913-BLOCKED-18-fuses.pdf"
    )
    return reading.extract_text((SAMPLES / name).read_bytes(), name)


class _Down:
    """A model provider that is not reachable."""

    def chat(self, model: str, messages: Any, *, temperature: float, max_tokens: int, json_output: bool) -> Any:
        raise ServerError("the provider is down")


@pytest.mark.parametrize(
    ("fuses", "taxable", "tax", "total"),
    [(16, "631220.00", "56809.80", "744839.60"), (18, "632310.00", "56907.90", "746125.80")],
)
@pytest.mark.parametrize("layout", ["sample", "narrow", "wide"])
def test_a_gst_invoice_with_cgst_and_sgst_columns_and_a_total_row_passes_its_check_and_code_reads_it(
    fuses: int, taxable: str, tax: str, total: str, layout: str
) -> None:
    # given the demo's Aarohi invoice (the real sample PDF, or drawn narrow or wide): GST in two columns 'CGST 9%' and
    # 'SGST 9%' with the tax on each row, the description wrapped in its cell, the totals in the table's Total row and a
    # sentence, amounts in Indian grouping ('7,44,839.60', 'Rs')
    spec = docs.aarohi(fuses)
    source = (
        _sample(fuses)
        if layout == "sample"
        else reading.extract_text(docs.table_pdf(spec, wide=layout == "wide"), "a.pdf")
    )
    # when a correct model reading is checked, then every value passes, the 18% rate included (9% + 9%, checked by code)
    assert step.evidence_problems(_answer(spec), source) == []
    # and code alone reads the same header, lines and totals from the text
    by_code = reading.reading_from_text(source, AAROHI_POOL)
    assert (by_code.document_type, by_code.invoice_number, by_code.invoice_date) == (
        "invoice",
        spec.number,
        date(2026, 12, 4),
    )
    assert (by_code.supplier_gstin, by_code.buyer_gstin, by_code.po_numbers) == (
        "24NSDCN0000X1ZZ", "24NMSCN0000Z1ZS", ["PO-VAD-2627-00003"],
    )  # fmt: skip
    assert [(ln.qty, ln.unit_price, ln.taxable, ln.gst_rate) for ln in by_code.lines] == [
        (D(5), D(124500), D(622500), D(18)), (D(fuses), D(545), D(545) * fuses, D(18)),
    ]  # fmt: skip
    assert "fuse link" in by_code.lines[1].description
    assert (by_code.taxable_total, by_code.cgst, by_code.sgst, by_code.igst, by_code.total) == (
        D(taxable), D(tax), D(tax), None, D(total),
    )  # fmt: skip
    assert step.evidence_problems(by_code, source) == []


@pytest.mark.parametrize("tax", ["igst", "gst"])
def test_an_igst_column_or_one_gst_column_is_read_and_checked_the_same_way(tax: str) -> None:
    # given an inter-state invoice with 'IGST 18%', or one with a single 'GST 18%' column
    spec = docs.aarohi(16, buyer_gstin="27NMSCN0000Z1ZS") if tax == "igst" else docs.aarohi(16)
    source = reading.extract_text(docs.table_pdf(spec, tax=tax), "a.pdf")
    answer = _answer(spec) if tax == "igst" else _answer(spec, cgst=None, sgst=None)
    # when it is checked and read by code, then the rate is the column's and the totals are the Total row's
    assert step.evidence_problems(answer, source) == []
    by_code = reading.reading_from_text(source, AAROHI_POOL)
    assert [ln.gst_rate for ln in by_code.lines] == [D(18), D(18)]
    assert (by_code.taxable_total, by_code.igst, by_code.total) == (
        D("631220.00"), D("113619.60") if tax == "igst" else None, D("744839.60"),
    )  # fmt: skip


def test_the_check_still_refuses_a_value_that_is_not_printed_where_it_belongs() -> None:
    spec = docs.aarohi(16)
    source = _sample(16)
    first, second = _answer(spec).lines

    def problems(**over: Any) -> list[str]:
        return step.evidence_problems(_answer(spec, **over), source)

    assert problems(lines=[first.model_copy(update={"gst_rate": D(9)}), second])[0].startswith("line 1:")  # one column
    assert problems(lines=[first, second.model_copy(update={"qty": D(18), "taxable": D(9810)})])[0].startswith(
        "line 2:"
    )
    assert problems(lines=[first.model_copy(update={"gst_rate": D(28)}), second])[0].startswith("line 1:")
    assert any(
        p.startswith("taxable_total") for p in problems(taxable_total=D("744839.60"))
    )  # the total is not taxable
    assert any(p.startswith("cgst") for p in problems(cgst=D("631220.00")))
    # the description as printed on its first line alone is still the item's row
    short = first.model_copy(update={"description": "1600 A drawout air circuit breaker"})
    assert problems(lines=[short, second]) == []
    # and a row whose tax does not agree with the rate in the column heading is not taken for that rate
    row = "1 Bearing 8536 10 NOS 100.00 1,000.00 25.00 25.00 1,050.00"  # tax at 5%, not 18%
    header = "# Description HSN Qty Unit Rate (Rs) Taxable (Rs) CGST 9% SGST 9% Amount (Rs)"
    line = ReadLine(description="Bearing", qty=D(10), unit_price=D(100), taxable=D(1000), gst_rate=D(18))
    assert step.evidence_problems(
        InvoiceReading(document_type="other", lines=[line], confidence=0.9), f"{header}\n{row}"
    )
    assert numbers_in("Invoice total: Rs.7,44,839.60") == {D("744839.60")}


def test_a_refused_reading_keeps_every_value_that_passed_and_code_reads_the_rest(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    # given an inter-state table invoice for a received order, and a model that reads the header right but invents the
    # line and the total, twice
    po_no, _ = _goods(ledger)
    spec = _spec(po_no)
    wrong = _says(
        spec, lines=[ReadLine(description="Bearing", qty=D(12), unit_price=D(100), gst_rate=D(18))], total=D("1250.00")
    )
    gw, provider = _gateway(wrong, strong=(wrong,))

    draft = _draft(ledger, _read(ledger, docs.table_pdf(spec, tax="igst"), gw))

    # then the draft keeps the header the model read, takes the line and the total as printed (by code), and waits for AP
    assert provider.calls == ["cheap", "strong"] and draft["status"] == "needs_person"
    proposal = draft["proposal"]
    assert (proposal["invoice_number"], proposal["invoice_date"], proposal["supplier_gstin"]) == (
        spec.number, spec.on.isoformat(), spec.gstin,
    )  # fmt: skip
    assert (proposal["total"], proposal["taxable"], proposal["igst"]) == ("1180.00", "1000.00", "180.00")
    assert [(ln["po_no"], ln["qty"], ln["unit_price"], ln["gst_rate"]) for ln in proposal["lines"]] == [
        (po_no, "10", "100.00", "18"),
    ]  # fmt: skip
    assert proposal["checks"] == {} and draft["problems"][0].startswith("the assistant's reading was not reliable")
    # and AP confirms what was read; the three-way match decides
    done = reading.confirm_draft(ledger, draft["id"], 1, as_of=TODAY, edits={"invoice_number": spec.number})
    assert (done.status, done.result) == ("approved", "matched")


def test_a_value_that_failed_and_that_code_cannot_read_is_left_empty_and_marked_to_check(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger)
    spec = _spec(po_no)
    wrong = _says(spec, invoice_number="AT/2627/0999", eway_bill="EWB-123456789")  # neither is printed
    gw, _ = _gateway(wrong, strong=(wrong,))

    draft = _draft(ledger, _read(ledger, docs.make(spec), gw))

    proposal = draft["proposal"]
    assert proposal["invoice_number"] == spec.number  # read by code from 'Invoice No:'
    assert proposal["eway_bill"] is None and set(proposal["checks"]) == {"eway_bill"}
    assert "the e-way bill number: not found on the document as read" in draft["problems"]
    assert draft["problems"][0].startswith("the assistant's reading did not pass every check")


@pytest.mark.parametrize("fuses", [16, 18])
def test_when_no_model_answers_the_header_of_a_text_pdf_is_still_read_by_code(
    ledger: Session, outbox: Outbox, fuses: int
) -> None:  # noqa: F811
    # given the real sample PDF uploaded for a supplier, and no model reachable
    gw = Gateway(
        {"down": _Down()}, {"invoice_reading": [("down", "x")], "invoice_reading.strong": [("down", "x")]},
        sleep=lambda s: None,
    )  # fmt: skip
    name = (
        "Aarohi-invoice-AAR-2627-0912-MATCHES.pdf"
        if fuses == 16
        else "Aarohi-invoice-AAR-2627-0913-BLOCKED-18-fuses.pdf"
    )

    draft = _draft(ledger, _read(ledger, (SAMPLES / name).read_bytes(), gw, name=name, sender=None, supplier_code="S1"))

    # then the header and the totals are read from the text by code, and a person checks it
    proposal = draft["proposal"]
    assert draft["status"] == "needs_person" and (draft["path"], proposal["read_by"]) == ("none", "text")
    assert (proposal["invoice_number"], proposal["invoice_date"]) == (docs.aarohi(fuses).number, "2026-12-04")
    assert (proposal["supplier_gstin"], proposal["buyer_gstin"]) == ("24NSDCN0000X1ZZ", "24NMSCN0000Z1ZS")
    totals = {16: ("631220.00", "56809.80", "744839.60"), 18: ("632310.00", "56907.90", "746125.80")}[fuses]
    assert (proposal["taxable"], proposal["cgst"], proposal["sgst"], proposal["total"]) == (
        totals[0], totals[1], totals[1], totals[2],
    )  # fmt: skip
    assert draft["problems"][0].startswith("the assistant did not read this document")


# ---- an invoice that arrives as Excel, CSV, text or HTML (L3-55) ---------------------------------


def _as_files(spec: Spec) -> dict[str, bytes]:
    """The same invoice as a mail body (text and HTML) and as a sheet (xlsx and csv)."""
    import io

    import openpyxl

    lines = docs.text_lines(spec)
    book = openpyxl.Workbook()
    for line in lines:
        book.active.append([line])  # type: ignore[union-attr]
    out = io.BytesIO()
    book.save(out)
    page = "<html><head><title>x</title><style>p{}</style></head><body>" + "".join(f"<p>{ln}</p>" for ln in lines)
    return {
        "inv.txt": "\n".join(lines).encode(),
        "inv.html": (page + "<script>alert(1)</script></body></html>").encode(),
        "inv.xlsx": out.getvalue(),
        "inv.csv": "\n".join(f'"{ln}"' for ln in lines).encode(),
    }


@pytest.mark.parametrize("name", ["inv.txt", "inv.html", "inv.xlsx", "inv.csv"])
def test_the_text_of_an_excel_csv_text_or_html_invoice_is_read_locally_with_its_amounts_whole(name: str) -> None:
    # given the invoice printed as a sheet or as the body of a mail, with an amount that has thousands commas
    spec = Spec(rows=[Row("Bearing", D(10), D(1250))])
    data = _as_files(spec)[name]

    # when its text is taken out
    found = reading.extract_text(data, name)

    # then the number, the date and every amount are there as printed, and a script in a page is not
    assert spec.number in found and "12,500.00" in found and "alert" not in found and "<p>" not in found
    assert f"{spec.total:,.2f}" in found


def test_ap_uploads_an_html_invoice_over_the_api_and_it_is_read_like_a_pdf(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an invoice that came as the body of a mail, saved as a page
    po_no, _ = _goods(ledger)
    slug, sfx = ledger.info["slug"], ledger.info["sfx"]
    ap = users.create_user(slug, f"ap{sfx}@x.example", PASSWORD, "An AP", "AP")
    spec = _spec(po_no)
    gw, provider = _gateway(_says(spec))
    ui_api.use_gateway(gw)
    try:
        # when AP uploads it (a made-up type is still refused)
        files = {"file": ("mail.html", _as_files(spec)["inv.html"], "text/html")}
        up = client.post(
            "/api/invoice-drafts/upload", files=files, headers=_headers(slug, ap, "AP"), params={"supplier_code": "S1"}
        )
    finally:
        ui_api.use_gateway(None)

    # then it is read by the same step as a PDF and a draft waits for AP
    assert up.status_code == 201 and provider.calls == ["cheap"]
    assert (up.json()["status"], up.json()["path"], up.json()["number"]) == ("pending", "model", spec.number)
