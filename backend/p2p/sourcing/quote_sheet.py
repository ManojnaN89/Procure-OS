"""The Excel form attached to a quotation request: one row per item, with the columns a quote needs left for the supplier.

The rows are the request's lines in the same order and with the same words as the PDF (sourcing/rfq_document.py), so a
buyer can check the two against each other. The heading names the RFQ, the supplier it went to and the date to reply by.
A supplier who fills it in and sends it back gives the quote reader a clean table; one who prefers a PDF or an email
still can. The sheet carries no formulas and no macros.

The original column headings and positions are a contract with the quote reader. New optional fields follow Remarks.
"""

import io
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from pydantic import ValidationError

from p2p.ai_steps.quote_reading import QuoteReading, ReadLine, RfqLine
from p2p.formulas import quantities
from p2p.formulas.money import format_qty
from p2p.sourcing import templates

CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ORIGINAL_HEADERS = [
    "Line",
    "Item",
    "Quantity",
    "Unit",
    "Needed by",
    "Unit price (Rs)",
    "Discount %",
    "GST %",
    "Estimated delivery date",
    "Minimum order",
    "Remarks",
]
LEGACY_HEADERS = [*ORIGINAL_HEADERS[:8], "Delivery days", *ORIGINAL_HEADERS[9:]]
OPTIONAL_FIELDS = {
    "Max quantity you can supply": "max_qty",
    "HSN": "hsn",
    "Make / model": "make_model",
    "Supplier quotation number": "quotation_no",
    "Quotation date": "quotation_date",
    "Supplier GSTIN": "supplier_gstin",
    "Udyam number": "udyam_number",
}
HEADERS = [*ORIGINAL_HEADERS, *OPTIONAL_FIELDS]
TERMS = {
    "Freight (Rs, or included)": "freight",
    "Packing and forwarding (Rs)": "packing_forwarding",
    "Payment terms (days)": "payment_days",
    "Payment terms": "payment_days",
    "Price valid until": "valid_until",
    "Warranty (months)": "warranty_months",
}


def is_header(row: list[str]) -> bool:
    return row[: len(ORIGINAL_HEADERS)] in (ORIGINAL_HEADERS, LEGACY_HEADERS)


@dataclass
class CellQuote:
    lines: dict[int, ReadLine]
    terms: QuoteReading
    problems: list[str]


def _term_value(field: str, raw: str) -> Any:
    from p2p.suppliers.portal_quotes import _offer_token  # noqa: PLC0415 - the portal also uses this module

    if field == "valid_until":
        return quantities.day(raw.split()[0], "Valid until")
    if field in ("payment_days", "warranty_months"):
        return quantities.integer(raw, "Payment days" if field == "payment_days" else "Warranty months")
    value = quantities.number(_offer_token("unit_price", raw), field, places=2)
    if value < 0:
        raise ValueError("Enter a non-negative amount")
    return value


def read_cells(rows: list[list[str]], tokens: list[dict[str, Any]], invited: dict[int, RfqLine]) -> CellQuote:
    from p2p.suppliers.portal_quotes import (  # noqa: PLC0415 - the portal also uses this module
        _make_lines,
        _offer_token,
    )

    problems: list[str] = []
    offers, evidence = _make_lines(set(invited), tokens)
    accepted = {(e["line_no"], e["field"]) for e in evidence}
    extras: dict[int, dict[str, Any]] = {}
    for token in tokens:
        number, field, raw = token["line_no"], token["field"], token["token"]
        if number not in invited:
            problems.append(f"Line {number} on the quote sheet is not on this RFQ. Check the original sheet.")
        elif field in {"discount_pct", "delivery_days"}:
            values = extras.setdefault(number, {})
            try:
                if field in values:
                    raise ValueError
                if field == "discount_pct":
                    value = quantities.number(_offer_token(field, raw), "Discount", places=2, maximum=Decimal(100))
                    if value < 0:
                        raise ValueError
                    values[field] = value
                else:
                    values[field] = quantities.integer(raw, "Delivery days", maximum=3650)
            except ValueError:
                problems.append(f"Check the {field.replace('_', ' ')} on line {number} of the quote sheet.")
        elif (number, field) not in accepted:
            problems.append(f"Check the {field.replace('_', ' ')} on line {number} of the quote sheet.")

    lines = {}
    for offer in offers:
        number = offer.line_no
        asked = invited[number]
        if offer.qty is not None and offer.qty != asked.qty:
            problems.append(f"Check the quantity on line {number} of the quote sheet against the RFQ.")
        lines[number] = ReadLine(
            item=asked.item_code or asked.name,
            unit_price=offer.unit_price,
            gst_rate=offer.gst_rate,
            delivery_on=offer.delivery_on,
            price_includes_gst=offer.price_includes_gst,
            **extras.get(number, {}),
        )

    terms = QuoteReading(intent="quote", confidence=1)
    supplied: set[str] = set()
    for row in rows:
        if len(row) < 2 or not (field := TERMS.get(row[0])) or not (raw := row[1].strip()):
            continue
        try:
            if field in supplied:
                raise ValueError
            if field == "freight" and raw.casefold() == "included":
                values = {"freight_included": True}
            else:
                values = {field: _term_value(field, raw)}
            terms = QuoteReading.model_validate({**terms.model_dump(), **values})
            supplied.add(field)
        except (ValidationError, ValueError):
            problems.append(f"Check {row[0].lower()} on the quote sheet.")
    return CellQuote(lines, terms, list(dict.fromkeys(problems)))


def item_text(line: dict[str, Any], *, request: bool = False) -> str:
    """The item as both documents name it: its description, its code, and the specification and drawing it carries.

    A combined RFQ's line also names the request it buys for, inside the item cell: the heading row is the quote
    reader's contract and stays as it is.
    """
    text = str(line["description"] or "") + (f" ({line['item_code']})" if line["item_code"] else "")
    if request and line.get("request_no"):
        text += f"\nFor {line['request_no']}"
    for extra in (line.get("specification"), f"Drawing/spec: {line['drawing']}" if line.get("drawing") else None):
        if extra:
            text += f"\n{extra}"
    return text


def build(
    rfq: dict[str, Any],
    lines: list[dict[str, Any]],
    company: str,
    supplier: dict[str, Any] | None = None,
    *,
    header: templates.QuoteHeader | None = None,
) -> bytes:
    """The form for one supplier (all of them when the RFQ has one, as a buyer's download)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Quotation"
    ws.append([f"Quotation for {rfq['no']} - {company}"])
    ws["A1"].font = Font(bold=True, size=12)
    header = header or templates.quote_header(rfq)
    reply_by = f"Please reply by {header.closing}."
    if supplier:
        reply_by = f"Supplier: {supplier.get('code', '')} {supplier.get('name', '')}. {reply_by}"
    ws.append(
        [
            f"{reply_by} Fill in the yellow columns and email this sheet back, quoting {rfq['no']}. "
            "Leave fields that do not apply blank."
        ]
    )
    ws.append([f"Revision: {header.revision} | Incoterms 2020: {header.incoterms}"])
    ws.append(HEADERS)
    for cell in ws[ws.max_row]:
        cell.font = Font(bold=True)
    yellow = PatternFill("solid", fgColor="FFF2CC")
    combined = rfq.get("type") == "combined"
    for ln in lines:
        ws.append(
            [
                ln["line_no"],
                item_text(ln, request=combined),
                format_qty(ln["qty"]),
                ln["uom"] or "",
                f"{ln['need_by']:%d %b %Y}" if ln["need_by"] else "",
                *([None] * (len(HEADERS) - 5)),
            ]
        )
        for cell in ws[ws.max_row][5:]:
            cell.fill = yellow
        for column in (9, 16):
            ws.cell(row=ws.max_row, column=column).number_format = "yyyy-mm-dd"
        for column in (13, 14, 15, 17, 18):
            ws.cell(row=ws.max_row, column=column).number_format = "@"
        ws.cell(row=ws.max_row, column=2).alignment = Alignment(wrap_text=True, vertical="top")
    if lines:
        dates = DataValidation(type="date", operator="greaterThanOrEqual", formula1="DATE(1900,1,1)", allow_blank=True)
        dates.error = "Enter the estimated delivery date in YYYY-MM-DD format."
        dates.showErrorMessage = True
        ws.add_data_validation(dates)
        dates.add(f"I5:I{ws.max_row}")
    ws.append([])
    for label in TERMS:
        if label == "Payment terms":
            continue  # Heading used by older copies of the form.
        ws.append([label])
        ws.cell(row=ws.max_row, column=2).fill = yellow
    widths = (6, 44, 10, 8, 13, 16, 12, 8, 25, 14, 24, 32, 12, 24, 30, 17, 19, 24)
    for col, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.row_dimensions[2].alignment = Alignment(wrap_text=True)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
