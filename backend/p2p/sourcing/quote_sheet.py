"""The Excel form attached to a quotation request: one row per item, with the columns a quote needs left for the supplier.

The rows are the request's lines in the same order and with the same words as the PDF (sourcing/rfq_document.py), so a
buyer can check the two against each other. The heading names the RFQ, the supplier it went to and the date to reply by.
A supplier who fills it in and sends it back gives the quote reader a clean table; one who prefers a PDF or an email
still can. The sheet carries no formulas and no macros.

The column headings are a contract: `ai_steps/quote_reading.py` reads the values the supplier writes under them, so they
are not renamed or reordered. Anything added goes above the heading row or inside the item cell.
"""

import io
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from p2p.formulas.money import format_qty

CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HEADERS = [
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
FOR_SUPPLIER = HEADERS[5:]  # the columns the supplier fills in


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
    rfq: dict[str, Any], lines: list[dict[str, Any]], company: str, supplier: dict[str, Any] | None = None
) -> bytes:
    """The form for one supplier (all of them when the RFQ has one, as a buyer's download)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Quotation"
    ws.append([f"Quotation for {rfq['no']} - {company}"])
    ws["A1"].font = Font(bold=True, size=12)
    reply_by = f"Please reply by {rfq['due_date']:%d %b %Y}."
    if supplier:
        reply_by = f"Supplier: {supplier.get('code', '')} {supplier.get('name', '')}. {reply_by}"
    ws.append([f"{reply_by} Fill in the yellow columns and send this sheet back by email, quoting {rfq['no']}."])
    ws.append([])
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
                None,
                None,
                None,
                None,
                None,
                None,
            ]
        )
        for cell in ws[ws.max_row][len(HEADERS) - len(FOR_SUPPLIER) :]:
            cell.fill = yellow
        ws.cell(row=ws.max_row, column=2).alignment = Alignment(wrap_text=True, vertical="top")
    ws.append([])
    for label in (
        "Freight (Rs)",
        "Packing and forwarding (Rs)",
        "Payment terms",
        "Price valid until",
        "Warranty (months)",
    ):
        ws.append([label])
        ws.cell(row=ws.max_row, column=2).fill = yellow
    for col, width in zip("ABCDEFGHIJK", (6, 44, 10, 8, 13, 16, 12, 8, 14, 14, 24), strict=True):
        ws.column_dimensions[col].width = width
    ws.row_dimensions[2].alignment = Alignment(wrap_text=True)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
