"""AI data protection, point 4: identity and bank documents are read by code only. A PAN card, a cancelled cheque, a bank
letter, a GST certificate never reaches a model, on each path where a document's text could: an uploaded or mailed invoice,
a quotation reply's attachments, the attachments of an intake email. The gateway refuses their wording as a last resort
(see test_ai_canaries.py)."""

from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_ai_canaries import Recorder, gateway_for
from test_invoices import ledger  # noqa: F401 - fixture
from test_orders import TODAY, shop  # noqa: F401 - fixtures
from test_receiving import store  # noqa: F401 - fixture used by `ledger`
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.agents import intake
from p2p.invoices import reading
from p2p.platform import parsing, storage
from p2p.sourcing import replies

PAN_CARD = "INCOME TAX DEPARTMENT\nGOVT. OF INDIA\nPermanent Account Number\nABCPE0000F\nZorvex Quillanta"
CHEQUE = "Pay Zorvex Quillanta or Bearer\nRupees\nA/c No. 70123456789012\nCANCELLED"


def _document(db: Session, name: str) -> int:
    return int(
        db.execute(
            text(
                "insert into document (doc_type, filename, content_type, size, sha256, storage_key) values "
                "('invoice_evidence', :n, 'application/pdf', 1, :h, :k) returning id"
            ),
            {"n": name, "h": f"h-{name}", "k": f"k-{name}"},
        ).scalar_one()
    )


class _Store:
    def get(self, tenant: str, key: str) -> bytes:
        return b"%PDF-1.4"


@pytest.mark.parametrize(("name", "words"), [("scan.pdf", PAN_CARD), ("Cancelled_Cheque.pdf", "A/c 70123456789012")])
def test_an_invoice_upload_that_is_an_identity_or_bank_document_goes_to_a_person_and_never_to_a_model(
    ledger: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    words: str,
) -> None:
    monkeypatch.setattr(reading, "extract_text", lambda data, filename: words)
    recorder = Recorder()
    draft_id = reading.read_document(
        ledger, ledger.info["slug"], b"x", name, source="upload", gateway=gateway_for(recorder), as_of=TODAY
    )
    assert recorder.payloads == []
    status, problems = ledger.execute(
        text("select status, problems::text from invoice_draft where id = :i"), {"i": draft_id}
    ).one()
    assert status == "needs_person" and "identity or bank document" in problems


def test_an_attachment_that_is_an_identity_document_is_not_offered_to_the_quotation_reader(
    shop: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = _document(shop, "pan_card.pdf")
    monkeypatch.setattr(storage, "get_storage", lambda: _Store())
    monkeypatch.setattr(
        parsing, "parse_document", lambda data, filename: parsing.ParsedDocument(PAN_CARD, engine="ocr")
    )
    notes: list[str] = []
    parts, _ = replies._attachment_text(shop, shop.info["slug"], [doc], notes)
    assert parts == {} and any("identity or bank document" in n for n in notes)


def test_an_attachment_that_is_a_cheque_is_not_offered_to_the_intake_reader(
    shop: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cheque, sheet = _document(shop, "scan1.pdf"), _document(shop, "needs.xlsx")
    texts: dict[str, Any] = {"scan1.pdf": CHEQUE, "needs.xlsx": "Item | Qty\nBall bearing 6205 | 4"}
    monkeypatch.setattr(storage, "get_storage", lambda: _Store())
    monkeypatch.setattr(parsing, "parse_document", lambda data, filename: parsing.ParsedDocument(texts[filename]))
    read = intake._attachment_text(shop, shop.info["slug"], [cheque, sheet])
    assert "Ball bearing 6205" in read and "70123456789012" not in read and "Bearer" not in read
