"""The QR code of an e-invoice, read by code: no model is involved.

A registered supplier's invoice carries a QR code holding a signed token (a JWS) whose payload names the supplier and
buyer GSTINs, the document number, type and date, the total, and the IRN (invoice reference number) the portal issued.
The IRN is a hash of four things on the invoice, so it can be recomputed here: an IRN that does not match its own
invoice has been altered or belongs to another document.

The signature itself is NOT verified: that needs the portal's public key. So the payload is a claim that is checked
against the invoice, the supplier on file and the order, never trusted by itself. `signed` says only that it came in
the signed form.
"""

import base64
import hashlib
import io
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from p2p.formulas.fy import financial_year

QR_PAGES = 3  # an invoice carries its QR code on the first pages
QR_SCALE = 2.5  # rendering scale for reading the code from a page


@dataclass(frozen=True)
class EInvoice:
    irn: str | None
    seller_gstin: str | None
    buyer_gstin: str | None
    doc_no: str | None
    doc_type: str | None  # INV, CRN or DBN
    doc_date: date | None
    total: Decimal | None
    item_count: int | None
    hsn: str | None
    irn_date: date | None
    signed: bool

    @property
    def irn_ok(self) -> bool:
        """The IRN is the one this invoice's own details give."""
        if not (self.irn and self.seller_gstin and self.doc_no and self.doc_date and self.doc_type):
            return False
        return self.irn.upper() == irn_of(self.seller_gstin, self.doc_date, self.doc_type, self.doc_no)

    def as_json(self) -> dict[str, Any]:
        return {
            "irn": self.irn,
            "seller_gstin": self.seller_gstin,
            "buyer_gstin": self.buyer_gstin,
            "doc_no": self.doc_no,
            "doc_type": self.doc_type,
            "doc_date": self.doc_date.isoformat() if self.doc_date else None,
            "total": str(self.total) if self.total is not None else None,
            "item_count": self.item_count,
            "irn_ok": self.irn_ok,
            "signed": self.signed,
        }


def irn_of(seller_gstin: str, doc_date: date, doc_type: str, doc_no: str) -> str:
    """SHA-256 of the supplier's GSTIN, the financial year, the document type and the document number."""
    return hashlib.sha256(f"{seller_gstin}{financial_year(doc_date)}{doc_type}{doc_no}".encode()).hexdigest().upper()


def _date(value: Any) -> date | None:
    text = str(value or "").strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(text[:10], fmt).date()  # noqa: DTZ007 - a calendar date, no time
        except ValueError:
            continue
    return None


def _decimal(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value).replace(",", "")) if value not in (None, "") else None
    except InvalidOperation:
        return None


def _claims(text: str) -> tuple[dict[str, Any], bool] | None:
    """The details inside a QR code's text: a signed token, or plain JSON."""
    text = text.strip()
    parts = text.split(".")
    if len(parts) == 3 and all(parts):
        try:
            padded = parts[1] + "=" * (-len(parts[1]) % 4)
            body = json.loads(base64.urlsafe_b64decode(padded))
        except (ValueError, json.JSONDecodeError):
            return None
        inner = body.get("data", body) if isinstance(body, dict) else None
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except json.JSONDecodeError:
                return None
        return (inner, True) if isinstance(inner, dict) else None
    if text.startswith("{"):
        try:
            body = json.loads(text)
        except json.JSONDecodeError:
            return None
        return (body, False) if isinstance(body, dict) else None
    return None


def parse_qr_text(text: str) -> EInvoice | None:
    """An e-invoice from the text of a QR code, or None if the code is something else."""
    found = _claims(text)
    if found is None:
        return None
    data, signed = found
    if not any(k in data for k in ("Irn", "SellerGstin", "DocNo")):
        return None
    count = _decimal(data.get("ItemCnt"))
    return EInvoice(
        irn=(str(data["Irn"]).strip() if data.get("Irn") else None),
        seller_gstin=(str(data["SellerGstin"]).strip().upper() if data.get("SellerGstin") else None),
        buyer_gstin=(str(data["BuyerGstin"]).strip().upper() if data.get("BuyerGstin") else None),
        doc_no=(str(data["DocNo"]).strip() if data.get("DocNo") else None),
        doc_type=(str(data["DocTyp"]).strip().upper() if data.get("DocTyp") else None),
        doc_date=_date(data.get("DocDt")),
        total=_decimal(data.get("TotInvVal")),
        item_count=int(count) if count is not None else None,
        hsn=(str(data["MainHsnCode"]) if data.get("MainHsnCode") else None),
        irn_date=_date(data.get("IrnDt")),
        signed=signed,
    )


# ---- finding the code in a document -----------------------------------------------------------


def _pages(data: bytes, filename: str) -> list[Any]:
    """The first pages of a PDF as images, or the image itself."""
    from PIL import Image

    if filename.lower().endswith(".pdf"):
        import pypdfium2 as pdfium  # type: ignore[import-untyped]

        pdf = pdfium.PdfDocument(data)
        try:
            return [pdf[i].render(scale=QR_SCALE).to_pil() for i in range(min(len(pdf), QR_PAGES))]
        finally:
            pdf.close()
    return [Image.open(io.BytesIO(data)).convert("RGB")]


def qr_texts(data: bytes, filename: str) -> list[str]:
    """The text of every QR code found on the first pages. A document that cannot be rendered has none."""
    import zxingcpp

    texts: list[str] = []
    try:
        for page in _pages(data, filename):
            texts += [r.text for r in zxingcpp.read_barcodes(page, formats=zxingcpp.barcode_formats_from_str("QRCode"))]
    except Exception:  # noqa: BLE001 - a file that cannot be rendered simply has no readable code
        return texts
    return texts


def find_einvoice(data: bytes, filename: str) -> EInvoice | None:
    for text in qr_texts(data, filename):
        parsed = parse_qr_text(text)
        if parsed is not None:
            return parsed
    return None


# ---- the QR against the printed page ------------------------------------------------------------

MIN_PAGE_TEXT = 40  # letters and digits; a page with less than this has no readable text to compare with
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def _date_forms(on: date) -> list[str]:
    """The ways an invoice prints a date: 05/12/2026, 5-12-26, 2026-12-05, 05 Dec 2026, Dec 5, 2026."""
    days = {f"{on.day:02d}", str(on.day)}
    numeric = {f"{on.month:02d}", str(on.month)}
    named = {_MONTHS[on.month - 1], _MONTHS[on.month - 1].capitalize(), on.strftime("%B"), on.strftime("%b")}
    years = (str(on.year), f"{on.year % 100:02d}")
    seps = ("/", "-", ".", " ", ", ", "-")
    forms = [f"{d}{s}{m}{s}{y}" for d in days for m in numeric | named for s in seps for y in years]
    forms += [f"{on.year}{s}{m}{s}{d}" for d in days for m in numeric for s in ("-", "/", ".")]
    forms += [f"{m} {d}{s}{on.year}" for d in days for m in named for s in (", ", " ")]
    return forms


def _amount_forms(value: Decimal) -> list[str]:
    """The ways an invoice prints an amount: 161955.00, 1,61,955.00 (Indian grouping), 161,955.00, and without .00."""
    whole, _, cents = f"{value:.2f}".partition(".")
    forms = {f"{whole}.{cents}", f"{int(whole):,}.{cents}", f"{_indian(whole)}.{cents}"}
    if cents == "00":
        forms |= {whole, f"{int(whole):,}", _indian(whole)}
    return sorted(forms, key=len, reverse=True)


def _indian(whole: str) -> str:
    """Digits grouped the Indian way: the last three, then pairs (161955 -> 1,61,955)."""
    head, tail = whole[:-3], whole[-3:]
    groups: list[str] = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ",".join([*groups, tail])


def page_mismatches(qr: EInvoice, page: str) -> list[str]:
    """What the QR code says that the printed page does not: its number, date, supplier GSTIN and total, looked for in
    the page's own text by pattern (no model). The IRN only proves the code agrees with itself; a code cut from another
    invoice passes it. A page with no readable text gives nothing to compare, so no mismatch."""
    if len(re.findall(r"[A-Za-z0-9]", page)) < MIN_PAGE_TEXT:
        return []
    flat = re.sub(r"\s+", " ", page)
    out: list[str] = []
    if qr.doc_no:
        parts = re.findall(r"[A-Za-z0-9]+", qr.doc_no)
        found = r"(?<![A-Za-z0-9])" + r"[\W_]*".join(map(re.escape, parts)) + r"(?![A-Za-z0-9])" if parts else None
        if found and not re.search(found, flat, re.I):
            out.append(f"the invoice number {qr.doc_no} in the QR code is not the one printed on the page")
    if qr.doc_date:
        forms = "|".join(re.escape(f) for f in dict.fromkeys(_date_forms(qr.doc_date)))
        if not re.search(rf"(?<![0-9A-Za-z])(?:{forms})(?![0-9])", flat, re.I):
            out.append(f"the invoice date {qr.doc_date:%d %b %Y} in the QR code is not printed on the page")
    if qr.seller_gstin and qr.seller_gstin.upper() not in re.sub(r"\s+", "", page.upper()):
        out.append(f"the supplier GSTIN {qr.seller_gstin} in the QR code is not printed on the page")
    if qr.total is not None:
        forms = "|".join(re.escape(f) for f in _amount_forms(qr.total))
        # nothing numeric before it, and a dot only as the end of a currency marker ("Rs.1,61,955.00", "INR.161955")
        before = r"(?<![\d,])(?:(?<!\.)|(?i:(?<=Rs\.)|(?<=INR\.)|(?<=\u20b9\.)))"
        if not re.search(rf"{before}(?:{forms})(?!\d)(?![.,]\d)", flat):
            out.append(f"the total {qr.total:.2f} in the QR code is not printed on the page")
    return out
