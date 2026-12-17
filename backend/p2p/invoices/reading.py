"""Invoices from documents: an email attachment or an upload is read into a draft that AP confirms.

The order of work, and what is a model's and what is code's:
1. The text of the document (the text layer of a PDF, else the existing parser with OCR) and the QR code of an e-invoice, both by code.
2. Who sent it. Mail from anyone who is not a known supplier (a contact's address, or the GSTIN on the invoice) is never shown to a model.
3. An e-invoice whose IRN checks out is read by code alone: the header from the QR code, the lines from rows whose arithmetic holds
   (quantity times price is the amount). If that gives lines that add up to the invoice total, no model is called.
4. Anything else is read by the AI step (every value must be found in the text); a reading the checks refuse goes to a person.
5. The lines are mapped to the lines of the supplier's orders, and the draft is only ever as sure as the checks: a clean draft may be entered
   without a person when the autonomy gate 'invoice.read' allows it; everything else waits for AP.
Whatever is entered goes through enter_invoice, so the duplicate check and the three-way match see it exactly as if it had been typed.
"""

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from email.utils import parseaddr
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.ai_steps import invoice_reading as step
from p2p.ai_steps.gateway import Gateway
from p2p.ai_steps.invoice_reading import InvoiceReading, ReadLine
from p2p.ai_steps.masking_residual import document_kind
from p2p.ai_steps.quote_reading import RfqLine, match_line
from p2p.ai_steps.runner import run_step
from p2p.formulas import charge_rows, matching
from p2p.formulas.calendar import IST
from p2p.formulas.fy import financial_year
from p2p.formulas.gst import Registration
from p2p.formulas.money import format_inr
from p2p.formulas.orders import charge_rate, line_amounts
from p2p.formulas.words import charge_words
from p2p.invoices import einvoice
from p2p.invoices import service as invoices
from p2p.platform import audit, tasks, worker
from p2p.platform.sod import Actor

SERVICE = Actor("service", "invoice_reading")
SUPPORTED = (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp")
TEXT_FORMATS = (".xlsx", ".csv", ".txt", ".html", ".htm")  # read locally to text; accepted on upload (L3-55)
MIN_TEXT = 40  # a PDF with less text than this is a scan: it goes to the OCR parser
RATES = {Decimal(x) for x in ("0", "0.25", "3", "5", "12", "18", "28")}
D = Decimal


class ReadingError(Exception):
    pass


# ---- the text of a document -------------------------------------------------------------------


def extract_text(data: bytes, filename: str) -> str:
    """The text layer of a PDF if it has one (instant), else the platform's parser, which reads scans and photographs."""
    if filename.lower().endswith(".pdf"):
        try:
            import pypdfium2 as pdfium  # type: ignore[import-untyped]

            pdf = pdfium.PdfDocument(data)
            try:
                found = "\n".join(pdf[i].get_textpage().get_text_range() for i in range(len(pdf)))
            finally:
                pdf.close()
            found = found.replace("\r\n", "\n")
            found = re.sub(r"(\.\d{2})(?=\d{1,3},\d)", r"\1 ", found)  # two amounts a narrow cell ran together
            if len(found.strip()) >= MIN_TEXT:
                return found
        except Exception:  # noqa: BLE001, S110 - no text layer: fall back to the full parser
            pass
    from p2p.platform import parsing

    if filename.lower().endswith(".txt"):  # plain text: a comma in an amount must not split a line
        return parsing.read_text(data)
    parsed = parsing.parse_document(data, filename)
    return merge_tables(parsed.text, [cells for t in parsed.tables for cells in t.rows])


def merge_tables(page_text: str, table_rows: list[list[str]]) -> str:
    """The page text plus the table rows the OCR found, leaving out a row the page text already has (OCR reports a ruled
    table both ways, and a repeated row would be read as a second item)."""

    def squash(value: str) -> str:
        return re.sub(r"[\s|]+", "", value)

    seen = squash(page_text)
    extra = [" | ".join(cells) for cells in table_rows if squash(" ".join(cells)) not in seen]
    return page_text + "\n" + "\n".join(extra)


# ---- rows by arithmetic -----------------------------------------------------------------------

_NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
_SERIAL = re.compile(r"^\s*(\d{1,3})(?:\s*[.)|]\s*|\s+)(?=[A-Za-z])")
_SKIP = re.compile(
    r"^\s*(sub\s*total|total|grand|cgst|sgst|igst|round|amount in words|invoice|irn|gstin|date|bill|ship|bank|terms|remarks)",
    re.I,
)
_CHARGE = re.compile(r"^\s*(freight|packing)", re.I)
_HSN_END = re.compile(r"\s\d{4}(?:\d{2}){0,2}$")  # the HSN code printed between a wrapped description and its quantity


@dataclass
class TextLine:
    description: str
    qty: Decimal
    unit_price: Decimal
    taxable: Decimal
    gst_rate: Decimal | None = None
    po_no: str | None = None
    po_line_no: int | None = None


def _numbers(row: str) -> list[tuple[Decimal, int]]:
    return [(D(m.group().replace(",", "")), m.start()) for m in _NUMBER.finditer(row)]


def _describes_order_line(description: str, hints: list[str], pool: "list[Candidate]") -> bool:
    """The description is one line of the orders named (or of all the supplier's orders when none is named)."""
    scope = [c for c in pool if not hints or c.po_no in hints]
    shown = [RfqLine(i, c.item_code, c.description, c.available) for i, c in enumerate(scope)]
    return match_line(description, shown) is not None


def parse_rows(
    source: str, po_numbers: list[str], pool: "list[Candidate] | None" = None
) -> tuple[list[TextLine], dict[str, tuple[Decimal, Decimal | None]]]:
    """The item rows of an invoice and its charges, found by arithmetic: a row is a description followed by a quantity,
    a price and an amount where quantity times price is the amount. A model is not needed, and a value that does not
    make the arithmetic work is not a row. A freight or packing row is a charge unless the orders have such a line
    themselves (`pool`), then it is read as a row like any other."""
    rows: list[TextLine] = []
    charges: dict[str, tuple[Decimal, Decimal | None]] = {}
    lines = source.splitlines()
    headers = step.header_rates(lines)
    last_row = -1
    hsn_column = False
    for at, raw in enumerate(lines):
        row = raw.strip()
        if step.is_header(row):
            hsn_column = bool(re.search(r"\b(?:hsn|sac)\b", row, re.I))
        if len(row) < 6:
            continue
        po_no: str | None = None
        po_line: int | None = None
        for no in po_numbers:
            m = re.search(re.escape(no) + r"(?:\s*/\s*(\d+))?", row, re.I)
            if m:
                po_no, po_line = no, int(m.group(1)) if m.group(1) else None
                row = row.replace(m.group(0), " ")
                break
        charge = _CHARGE.match(row)
        if charge:
            nums = _numbers(row)
            if (
                nums
                and pool
                and _describes_order_line(row[: nums[0][1]].strip(" |:-,;"), [po_no] if po_no else po_numbers, pool)
            ):
                charge = None  # an ordered service, not a charge
        if charge:
            if nums:
                kind = "freight" if charge.group(1).lower() == "freight" else "packing_forwarding"
                rate = next((v for v, _ in nums[1:] if v in RATES), None)
                charges[kind] = (nums[0][0], rate)
            continue
        if _SKIP.match(row):
            continue
        row = _SERIAL.sub("", row)
        nums = _numbers(row)
        # A number in the description ("1/2 inch") can make a small sum work by chance: the real row is the one with
        # the largest amount, and the last of those when two read the same (the quantity sits next to the price).
        found: tuple[int, int, int] | None = None
        for i in range(len(nums)):
            for j in range(i + 1, len(nums)):
                for k in range(j + 1, len(nums)):
                    q, p, a = nums[i][0], nums[j][0], nums[k][0]
                    if q > 0 and p > 0 and abs(q * p - a) <= D("0.02") and (found is None or a >= nums[found[2]][0]):
                        found = (i, j, k)
        if found is None:
            continue
        i, j, k = found
        description = row[: nums[i][1]].strip(" |:-,;")
        above, serial_row = _wrapped_description(lines, at, last_row)
        if serial_row or len(re.findall(r"[A-Za-z]", description)) < 2:  # a description the PDF wrapped in its cell
            description = f"{above} {description}".strip(" |:-,;")
        if hsn_column:
            description = _HSN_END.sub("", description)
        if len(re.findall(r"[A-Za-z]", description)) < 2:
            continue
        rate = next((v for idx, (v, _) in enumerate(nums) if idx > j and idx != k and v in RATES), None)
        head = headers[at]
        if rate is None and head and step.tax_fits(nums[k][0], head[0], head[1], [v for v, _ in nums[k + 1 :]]):
            rate = head[0]  # the rate the column headings print ('CGST 9%  SGST 9%'), the row's tax agreeing
        rows.append(TextLine(description, nums[i][0], nums[j][0], nums[k][0], rate, po_no, po_line))
        last_row = at
    return rows, charges


def _wrapped_description(lines: list[str], at: int, last_row: int) -> tuple[str, bool]:
    """The description a PDF wrapped above a row of numbers: up to three rows of words since the last item row, stopping
    at the serial number, a column heading or a total. True when a row with only the serial number starts the item."""
    found: list[str] = []
    serial_row = False
    for k in range(at - 1, max(last_row, at - 4), -1):
        text_row = lines[k].strip()
        serial_row = bool(re.fullmatch(r"\d{1,3}[.)]?", text_row))
        if not text_row or serial_row or _SKIP.match(text_row) or step.is_header(text_row):
            break
        found.append(text_row)
    words = " ".join(reversed(found))
    return (words if serial_row else _SERIAL.sub("", words)).strip(" |:-,;"), serial_row  # '125 A' is not serial 125


# ---- the whole document by code, when the model's reading cannot be used ----------------------

_INVOICE_NO = re.compile(
    r"\b(?:tax[ \t]+)?inv(?:oice)?\.?[ \t]*(?:no\b|number\b|#)\.?[ \t]*[:#.-]?[ \t]*([A-Z0-9][A-Z0-9/_.-]*[A-Z0-9])",
    re.I,
)
_GSTIN_ANY = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z]\d[A-Z\d][A-Z\d]\b", re.I)
_BUYER_LABEL = re.compile(  # 'Original for recipient' is the copy's name, not the buyer's label
    r"\b(?:buyer|(?<!for )(?:recipient|receiver)|bill(?:ed)?\s+to|ship(?:ped)?\s+to|consignee)\b", re.I
)
_FILLABLE = (
    "supplier_gstin", "buyer_gstin", "invoice_number", "invoice_date", "freight", "packing_forwarding",
    "taxable_total", "cgst", "sgst", "igst", "total",
)  # fmt: skip


def _number_from_text(source: str) -> str | None:
    return next((m[1] for m in _INVOICE_NO.finditer(source) if re.search(r"\d", m[1])), None)


def reading_from_text(source: str, pool: list["Candidate"]) -> InvoiceReading:
    """What the text of a document says, read by code alone: its heading, invoice number and date, the GSTINs (the
    supplier's above the buyer's label, ours below it), the orders named, the item rows by their arithmetic and the
    totals printed without doubt. A value code cannot read for sure is left empty."""
    number = _number_from_text(source)
    dates = step.invoice_dates(source.splitlines())
    label = _BUYER_LABEL.search(source)
    cut = label.start() if label else len(source)
    gstins = [(m.start(), m.group().upper()) for m in _GSTIN_ANY.finditer(source)]
    supplier_gstin = next((g for at, g in gstins if at < cut), None)
    buyer_gstin = next((g for at, g in gstins if at > cut and g != supplier_gstin), None)
    po_numbers = _po_numbers_in(source, pool)
    rows, charges = parse_rows(source, po_numbers, pool)
    totals = step.printed_totals(source)
    return InvoiceReading(
        document_type=step.printed_type(source) or "invoice",
        supplier_gstin=supplier_gstin,
        buyer_gstin=buyer_gstin,
        invoice_number=number,
        invoice_date=next(iter(dates)) if len(dates) == 1 else None,
        po_numbers=po_numbers,
        lines=[
            ReadLine(
                description=r.description,
                po_no=r.po_no,
                qty=r.qty,
                unit_price=r.unit_price,
                gst_rate=r.gst_rate,
                taxable=r.taxable,
            )
            for r in rows
        ],  # fmt: skip
        freight=charges["freight"][0] if "freight" in charges else totals.get("freight"),
        packing_forwarding=charges["packing_forwarding"][0] if "packing_forwarding" in charges else None,
        taxable_total=totals.get("taxable_total"),
        cgst=totals.get("cgst"),
        sgst=totals.get("sgst"),
        igst=totals.get("igst"),
        total=totals.get("total"),
        confidence=1.0,
    )


def merge_reading(
    answer: InvoiceReading | None, source: str, pool: list["Candidate"]
) -> tuple[InvoiceReading, dict[str, str]]:
    """What to draft from when the model's reading was refused, or there was none: every value of the model's reading that
    passed its check, the rest read from the text by code, and what is still to check (field: why, in words)."""
    by_code = reading_from_text(source, pool)
    if answer is None:
        return by_code, {}
    kept, checks = step.keep_checked(answer, source)
    if step.printed_type(source):  # the heading printed decided the document type
        checks.pop("document_type", None)
    update: dict[str, Any] = {}
    for key in _FILLABLE:
        if getattr(kept, key) is None and getattr(by_code, key) is not None:
            update[key] = getattr(by_code, key)
            checks.pop(key, None)
    line_failed = any(k.startswith("lines[") for k in checks)
    if (line_failed or not kept.lines) and by_code.lines and len(by_code.lines) >= len(answer.lines):
        update["lines"] = by_code.lines  # every row of the table, each found by its own arithmetic
        checks = {k: v for k, v in checks.items() if not k.startswith("lines[")}
    if not kept.po_numbers:
        update["po_numbers"] = by_code.po_numbers
    return kept.model_copy(update=update), checks


# ---- the draft --------------------------------------------------------------------------------


@dataclass
class DraftLine:
    po_no: str | None
    po_line_no: int | None
    description: str
    qty: str
    unit_price: str
    gst_rate: str | None
    taxable: str | None
    unmatched: bool = False  # read, but no order line was found: AP maps it to one (confirm_draft `edits`)


@dataclass
class Draft:
    supplier_code: str | None = None
    invoice_number: str | None = None
    invoice_date: str | None = None
    doc_type: str = "invoice"
    kind: str = "po"
    category_code: str | None = None
    cost_centre_code: str | None = None
    gl_code: str | None = None
    supporting_document_id: int | None = None
    supplier_gstin: str | None = None
    buyer_gstin: str | None = None
    irn: str | None = None
    eway_bill: str | None = None
    ref_invoice_no: str | None = None
    taxable: str | None = None
    total: str | None = None
    cgst: str | None = None
    sgst: str | None = None
    igst: str | None = None
    lines: list[DraftLine] = field(default_factory=list)
    charges: list[dict[str, Any]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    checks: dict[str, str] = field(default_factory=dict)  # a field a person must read from the document, and why
    read_by: str | None = None  # 'text' when code read the document's text because the model's reading was not used


def _json(value: Any) -> str:
    return json.dumps(value, default=str)


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


# ---- who sent it ------------------------------------------------------------------------------


def supplier_by_sender(db: Session, from_addr: str) -> str | None:
    """The supplier whose registered contact sent the mail (D53): an address on file, never the header's claim."""
    from p2p.masters import suppliers  # noqa: PLC0415 - the supplier master builds the registered senders

    address = parseaddr(from_addr)[1].strip().lower()
    if not address:
        return None
    codes = [str(r[0]) for r in db.execute(text("select code from supplier order by code"))]
    found = suppliers.registered_sender(db, address, codes)
    return found[0][0] if found else None


def supplier_by_gstin(db: Session, gstin: str | None) -> str | None:
    if not gstin:
        return None
    row = db.execute(
        text(
            "select code from supplier where upper(gstin) = :g union "
            "select supplier_code from supplier_address where upper(gstin) = :g limit 1"
        ),
        {"g": gstin.strip().upper()},
    ).first()
    return str(row[0]) if row else None


def _gstins_in(source: str) -> list[str]:
    return [g for g in dict.fromkeys(re.findall(r"\b\d{2}[A-Z]{5}\d{4}[A-Z]\d[A-Z\d][A-Z\d]\b", source.upper()))]


def _own_gstins(db: Session, supplier: str) -> set[str]:
    rows = db.execute(
        text(
            "select upper(gstin) from supplier where code = :c and gstin is not null union "
            "select upper(gstin) from supplier_address where supplier_code = :c and gstin is not null union "
            "select upper(supplier_gstin) from po where supplier_code = :c and supplier_gstin is not null"
        ),
        {"c": supplier},
    )
    return {r[0] for r in rows}


# ---- mapping lines to order lines -------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    po_no: str
    po_line_no: int
    item_code: str | None
    description: str
    available: Decimal
    price: Decimal
    gst_rate: Decimal


def candidates(db: Session, supplier: str) -> list[Candidate]:
    rows = db.execute(
        text(
            "select l.po_no, l.line_no, l.item_code, l.description, l.received_qty - l.invoiced_qty, l.unit_price, l.gst_rate "
            "from po_line l join po on po.no = l.po_no where po.supplier_code = :s and l.status <> 'cancelled' "
            "and po.status not in ('draft', 'submitted', 'cancelled') order by l.po_no, l.line_no"
        ),
        {"s": supplier},
    ).all()
    return [Candidate(r[0], r[1], r[2], r[3], D(r[4]), D(r[5]), D(r[6])) for r in rows]


def _po_numbers_in(source: str, pool: list[Candidate]) -> list[str]:
    flat = _norm(source)
    return [no for no in dict.fromkeys(c.po_no for c in pool) if _norm(no) in flat]


def map_line(
    written: str, po_hints: list[str], po_line: int | None, pool: list[Candidate]
) -> tuple[Candidate | None, str | None, bool]:
    """The order line an invoice line is for: (candidate, problem, assumed). An order number and line number written on the
    line decide; otherwise the words of the description must line up with exactly one line of the orders named, or of the
    supplier's orders when none is named. A line that leaves two equally good choices is not guessed."""
    scope = [c for c in pool if not po_hints or c.po_no in po_hints]
    if po_line is not None:
        exact = [c for c in scope if c.po_line_no == po_line]
        if len(exact) == 1:
            return exact[0], None, False
    if not scope:
        return None, "the order named on the invoice is not an order of this supplier", False
    shown = [RfqLine(i, c.item_code, c.description, c.available) for i, c in enumerate(scope)]
    hit = match_line(written, shown)
    if hit is not None:
        return scope[hit.line_no], None, False
    if len(scope) == 1:
        return scope[0], None, True
    return None, f"could not tell which order line '{written}' is", False


# ---- the checks that make a draft ------------------------------------------------------------


def _supplier_facts(db: Session, supplier: str) -> tuple[str | None, str | None, bool]:
    row = db.execute(
        text("select gst_reg_type, state_code, e_invoice_applicable from supplier where code = :c"), {"c": supplier}
    ).first()
    return (row[0], row[1], bool(row[2])) if row else (None, None, False)


def _expected_total(db: Session, d: Draft) -> Decimal | None:
    """What the invoice should come to by our rules for tax: the lines and charges, their tax, rounded to the rupee."""
    if not d.supplier_code or not d.lines:
        return None
    reg_type, state, _ = _supplier_facts(db, d.supplier_code)
    state = state or (d.supplier_gstin or "")[:2] or None
    place = (d.buyer_gstin or "")[:2] or None
    if not state or not place:
        return None
    registration = Registration(reg_type or "regular")
    total = D(0)
    for ln in d.lines:
        calc = line_amounts(
            D(ln.qty), D(ln.unit_price), D(ln.gst_rate) if ln.gst_rate is not None else D(0), state, place, registration
        )
        total += calc.taxable + calc.cgst + calc.sgst + calc.igst
    for ch in d.charges:
        calc = line_amounts(1, D(ch["amount"]), D(ch["rate"] or 0), state, place, registration)
        total += calc.taxable + calc.cgst + calc.sgst + calc.igst
    return total


def _missing_note_ref(doc_type: str, ref_invoice_no: object) -> str | None:
    if doc_type in ("credit_note", "debit_note") and not (isinstance(ref_invoice_no, str) and ref_invoice_no.strip()):
        return f"a {doc_type.replace('_', ' ')} must say which invoice it is for"
    return None


def _finish(db: Session, d: Draft, pool: list[Candidate], printed_total: Decimal | None) -> Draft:
    """The checks every draft passes through, whichever way it was read."""
    unrated = [c for c in d.charges if c["rate"] is None]
    if (
        unrated
    ):  # freight and packing charged with the goods take the highest rate among the lines (the rule for a mixed supply)
        top = charge_rate([D(ln.gst_rate) for ln in d.lines if ln.gst_rate is not None])
        for c in unrated:
            c["rate"] = str(top)
        d.assumptions.append(
            f"the {unrated[0]['type'].replace('_', ' ')} was taxed at {top:f}%, the highest rate of the lines"
        )
    if not d.invoice_number:
        d.problems.append("the invoice number could not be read")
    if not d.invoice_date:
        d.problems.append("the invoice date could not be read")
    if d.doc_type == "invoice" and all(ln.unmatched for ln in d.lines):
        d.problems.append("no line of the invoice could be matched to an order line")
    if problem := _missing_note_ref(d.doc_type, d.ref_invoice_no):
        d.problems.append(problem)
    if d.supplier_code and d.supplier_gstin:
        own = _own_gstins(db, d.supplier_code)
        if own and d.supplier_gstin.upper() not in own:
            other = supplier_by_gstin(db, d.supplier_gstin)
            d.problems.append(
                f"the GSTIN {d.supplier_gstin} is "
                + (
                    f"that of {other}, not of {d.supplier_code}"
                    if other
                    else f"not one registered for {d.supplier_code}"
                )
            )
    if d.supplier_code and d.doc_type == "invoice" and not (d.irn or "").strip():
        if _supplier_facts(db, d.supplier_code)[2] and _supplier_facts(db, d.supplier_code)[0] == "regular":
            d.assumptions.append("this supplier must issue e-invoices and the document shows no IRN")
    if printed_total is not None and d.lines and not any(ln.unmatched for ln in d.lines):
        expected = _expected_total(db, d)
        if expected is None:  # a total that cannot be checked is not a clean draft
            d.assumptions.append("the total could not be checked against the lines (the buyer's GSTIN was not read)")
        elif abs(expected.quantize(D("1")) - printed_total) > D("1.00"):
            d.problems.append(
                f"the lines come to {format_inr(expected.quantize(D('1')))} with GST by our rules, the invoice says "
                f"{format_inr(printed_total)}"
            )
    return d


def _build_lines(
    db: Session,
    d: Draft,
    rows: list[dict[str, Any]],
    pool: list[Candidate],
    doc_pos: list[str],
    *,
    bill_possible: bool = False,
) -> None:
    """Map read rows to order lines, keeping note rows without a named order as free lines."""
    seen: dict[tuple[str, int], str] = {}
    for r in rows:
        po_hints = [r["po_no"]] if r.get("po_no") else doc_pos
        if d.doc_type in ("credit_note", "debit_note") and not po_hints:
            _build_free_lines(d, [r])
            continue
        hit, problem, assumed = map_line(r["description"], po_hints, r.get("po_line_no"), pool)
        if hit is None:
            if bill_possible and problem and problem.startswith(("could not tell", "could not map")):
                d.problems.append(
                    f"{r['description']} matches no order line; if this is a bill without an order, choose the category"
                )
            else:
                d.problems.append(problem or f"could not map '{r['description']}'")
            _keep_unmatched(d, r)
            continue
        key = (hit.po_no, hit.po_line_no)
        if key in seen:
            d.problems.append(
                f"{hit.po_no} line {hit.po_line_no} appears twice on the invoice ('{seen[key]}' and '{r['description']}')"
            )
            _keep_unmatched(d, r)  # which order line the second row is, AP says
            continue
        seen[key] = r["description"]
        if assumed:
            d.assumptions.append(
                f"'{r['description']}' was taken to be {hit.po_no} line {hit.po_line_no}, the only line open"
            )
        qty, price, taxable = r.get("qty"), r.get("unit_price"), r.get("taxable")
        if qty is None or price is None:
            d.problems.append(f"the quantity or price of '{r['description']}' is not on the invoice")
            continue
        if taxable is not None and abs(D(qty) * D(price) - D(taxable)) > D("0.02"):
            d.problems.append(f"'{r['description']}': {qty} x {price} is not the amount {taxable} printed")
            continue
        rate = r.get("gst_rate")
        if rate is None:
            rate = hit.gst_rate
            d.assumptions.append(f"'{r['description']}': no GST rate on the invoice; the order's {rate:f}% was assumed")
        d.lines.append(
            DraftLine(
                hit.po_no,
                hit.po_line_no,
                r["description"],
                str(qty),
                str(price),
                str(rate),
                str(taxable) if taxable is not None else None,
            )
        )


def _keep_unmatched(d: Draft, r: dict[str, Any]) -> None:
    """A row no order line was found for stays on the draft, marked, so AP picks its order line (by its position in
    `edits`) instead of keying the whole invoice again. A quantity or price not read is 0 until AP enters it."""
    qty, price, taxable, rate = r.get("qty"), r.get("unit_price"), r.get("taxable"), r.get("gst_rate")
    d.lines.append(
        DraftLine(
            None, None, r["description"], str(qty if qty is not None else 0), str(price if price is not None else 0),
            str(rate) if rate is not None else None, str(taxable) if taxable is not None else None, True,
        )
    )  # fmt: skip


def _build_free_lines(d: Draft, rows: list[dict[str, Any]]) -> None:
    """Each line without an order needs its own quantity, price and GST rate."""
    from p2p.formulas import non_po  # noqa: PLC0415 - the formula module owns the slabs

    for r in rows:
        qty, price, taxable, rate = r.get("qty"), r.get("unit_price"), r.get("taxable"), r.get("gst_rate")
        if qty is None or price is None:
            d.problems.append(f"the quantity or price of '{r['description']}' is not on the invoice")
            continue
        if taxable is not None and abs(D(qty) * D(price) - D(taxable)) > D("0.02"):
            d.problems.append(f"'{r['description']}': {qty} x {price} is not the amount {taxable} printed")
            continue
        if rate is None:
            d.problems.append(f"the GST rate of '{r['description']}' is not on the document")
            continue
        if D(rate) not in non_po.GST_SLABS:
            d.problems.append(f"'{r['description']}': {rate}% is not a GST rate")
            continue
        d.lines.append(
            DraftLine(None, None, r["description"], str(qty), str(price), str(rate), str(taxable) if taxable is not None else None)
        )  # fmt: skip


def _bill_setup(
    db: Session, supplier: str, on: date, pool: list[Candidate]
) -> tuple[object | None, str | None, str | None, list[str], list[str]] | None:
    """(rule, category, cost centre, assumptions, problems) when the reading is a bill without an order, else None."""
    from p2p.invoices import non_po  # noqa: PLC0415 - the bill's service owns the rule

    rules = non_po.approved_categories(db, supplier, on)
    if pool or not rules:
        return None
    if len(rules) != 1:
        return (None, None, None, [], ["choose the category"])
    rule = rules[0]
    cc = non_po.last_cost_centre(db, supplier, rule.category_code)
    assumptions = [f"no order line is open for {supplier}: this is a bill without an order for {rule.category_name}"]
    problems: list[str] = []
    if cc:
        assumptions.append(f"the cost centre {cc} was taken from {supplier}'s last bill for {rule.category_name}")
    else:
        problems.append("choose the cost centre")
    return (rule, rule.category_code, cc, assumptions, problems)


def _apply_bill(
    d: Draft, setup: tuple[object | None, str | None, str | None, list[str], list[str]], rows: list[dict[str, Any]]
) -> None:
    rule, category, cc, assumptions, problems = setup
    d.kind = "non_po"
    d.category_code, d.cost_centre_code = category, cc
    d.gl_code = getattr(rule, "gl_code", None) if rule is not None else None
    d.assumptions += assumptions
    d.problems += problems
    _build_free_lines(d, rows)


def _ref_invoice(db: Session, supplier: str, written: str | None) -> str | None:
    if not written:
        return None
    row = db.execute(
        text(
            "select no from invoice where supplier_code = :s and dedupe_key = :k and type = 'invoice' order by created_at limit 1"
        ),
        {"s": supplier, "k": matching.normalize_invoice_no(written)},
    ).first()
    return str(row[0]) if row else None


def draft_from_qr(
    db: Session, supplier: str, qr: einvoice.EInvoice, source: str, pool: list[Candidate]
) -> Draft | None:
    """The whole invoice by code: header from the QR code, lines from rows that add up. None if that is not enough."""
    if (
        not qr.irn_ok
        or qr.doc_type not in ("INV", "CRN", "DBN")
        or not (qr.doc_no and qr.doc_date and qr.total is not None)
    ):
        return None
    doc_pos = _po_numbers_in(source, pool)
    rows, charges = parse_rows(source, doc_pos, pool)
    if not rows or (qr.item_count is not None and len(rows) != qr.item_count):
        return None
    d = Draft(
        supplier_code=supplier,
        invoice_number=qr.doc_no,
        invoice_date=qr.doc_date.isoformat(),
        doc_type={"CRN": "credit_note", "DBN": "debit_note"}.get(str(qr.doc_type), "invoice"),
        supplier_gstin=qr.seller_gstin,
        buyer_gstin=qr.buyer_gstin,
        irn=qr.irn,
        total=str(qr.total),
    )
    d.charges = [
        {"type": k, "amount": str(v[0]), "rate": str(v[1]) if v[1] is not None else None} for k, v in charges.items()
    ]
    setup = _bill_setup(db, supplier, qr.doc_date, pool) if d.doc_type == "invoice" else None
    if setup is not None:
        _apply_bill(d, setup, [asdict(r) for r in rows])
    else:
        from p2p.invoices import non_po  # noqa: PLC0415 - only a supplier with a rule can switch a draft to a bill

        _build_lines(
            db, d, [asdict(r) for r in rows], pool, doc_pos,
            bill_possible=d.doc_type == "invoice" and bool(non_po.approved_categories(db, supplier, qr.doc_date)),
        )  # fmt: skip
    return _finish(db, d, pool, qr.total)


def _is_order_line(ln: ReadLine, pool: list[Candidate], doc_pos: list[str]) -> bool:
    """A row that is a line of the orders it names (a freight or insurance service ordered as such) is not a charge."""
    hints = [ln.po_no] if ln.po_no and any(c.po_no == ln.po_no for c in pool) else doc_pos
    return _describes_order_line(ln.description, hints, pool)


def _without_charge_rows(d: Draft, lines: list[ReadLine], pool: list[Candidate], doc_pos: list[str]) -> list[ReadLine]:
    """The lines that are products. A freight, packing, insurance or loading row the model read as an item goes into the
    draft's charges instead, with its GST rate (the closed list of words in formulas/charge_rows.py decides, not the
    model), unless the order has such a line itself; a round off row is left out. A row whose amount is unclear stays a
    line for a person."""
    keep: list[ReadLine] = []
    for ln in lines:
        kind = charge_rows.charge_type(ln.description)
        amount = charge_rows.row_amount(ln.qty, ln.unit_price, ln.taxable) if kind else None
        if kind is None or (amount is None and kind != charge_rows.ROUND_OFF) or _is_order_line(ln, pool, doc_pos):
            keep.append(ln)
        elif kind == charge_rows.ROUND_OFF:
            d.assumptions.append(f"'{ln.description}' is a round off, not an item")
        elif not any(c["type"] == kind and D(c["amount"]) == amount for c in d.charges):  # not read twice
            rate = f"{ln.gst_rate.normalize():f}" if ln.gst_rate is not None else None
            d.charges.append({"type": kind, "amount": str(amount), "rate": rate})
            d.assumptions.append(f"'{ln.description}' was read as a {charge_words(kind).lower()} charge, not an item")
    return keep


def _re_pointed_orders(
    db: Session, supplier: str, reading: InvoiceReading, pool: list[Candidate], d: Draft
) -> list[str]:
    """A note for each order the invoice prints that is not an open order of the supplier: its lines were matched to
    other orders by item, and AP should see that the page and the draft say different things."""
    used = list(dict.fromkeys(ln.po_no for ln in d.lines if ln.po_no))
    printed = dict.fromkeys([*reading.po_numbers, *(ln.po_no for ln in reading.lines if ln.po_no)])
    notes = []
    for no in printed:
        if not used or any(c.po_no == no for c in pool):
            continue
        owner = db.execute(text("select supplier_code from po where no = :n"), {"n": no}).scalar()
        what = (
            f"an order of {owner}, not of {supplier}"
            if owner and owner != supplier
            else "not an order that is open for " + supplier
        )
        notes.append(f"The invoice prints order {no}, {what}; its lines were matched to {' and '.join(used)} by item")
    return notes


def draft_from_reading(
    db: Session,
    supplier: str,
    reading: InvoiceReading,
    qr: einvoice.EInvoice | None,
    source: str,
    pool: list[Candidate],
    *,
    page_agrees: bool = True,
) -> Draft:
    d = Draft(
        supplier_code=supplier,
        invoice_number=reading.invoice_number,
        invoice_date=reading.invoice_date.isoformat() if reading.invoice_date else None,
        doc_type=(
            "credit_note"
            if reading.document_type == "credit_note"
            else "debit_note"
            if reading.document_type == "debit_note"
            else "invoice"
        ),
        supplier_gstin=(reading.supplier_gstin or "").upper() or None,
        buyer_gstin=(reading.buyer_gstin or "").upper() or None,
        irn=reading.irn,
        eway_bill=reading.eway_bill,
        taxable=str(reading.taxable_total) if reading.taxable_total is not None else None,
        total=str(reading.total) if reading.total is not None else None,
        cgst=str(reading.cgst) if reading.cgst is not None else None,
        sgst=str(reading.sgst) if reading.sgst is not None else None,
        igst=str(reading.igst) if reading.igst is not None else None,
    )
    if reading.document_type == "other":
        d.problems.append("the model does not take this document for an invoice")
    for kind, amount in (("freight", reading.freight), ("packing_forwarding", reading.packing_forwarding)):
        if amount:
            d.charges.append({"type": kind, "amount": str(amount), "rate": None})
    if qr is not None:
        disagreed = not page_agrees
        if qr.doc_no and reading.invoice_number and _norm(qr.doc_no) != _norm(reading.invoice_number):
            d.problems.append(
                f"the invoice number {reading.invoice_number} differs from the one in the QR code, {qr.doc_no}"
            )
            disagreed = True
        if qr.total is not None and reading.total is not None and abs(qr.total - reading.total) > D("1.00"):
            d.problems.append(f"the total {reading.total} differs from the QR code's {qr.total}")
            disagreed = True
        if qr.seller_gstin and d.supplier_gstin and qr.seller_gstin != d.supplier_gstin:
            d.problems.append("the supplier GSTIN printed differs from the one in the QR code")
            disagreed = True
        if not d.irn and qr.irn and not disagreed:  # a code that disagrees with the page may be another invoice's
            d.irn = qr.irn
    doc_pos = list(
        dict.fromkeys(
            [*[n for n in reading.po_numbers if any(c.po_no == n for c in pool)], *_po_numbers_in(source, pool)]
        )
    )
    rows = [
        {
            "description": ln.description, "qty": ln.qty, "unit_price": ln.unit_price, "taxable": ln.taxable,
            "gst_rate": ln.gst_rate, "po_no": ln.po_no if ln.po_no and any(c.po_no == ln.po_no for c in pool) else None,
            "po_line_no": None,
        }
        for ln in _without_charge_rows(d, reading.lines, pool, doc_pos)
    ]  # fmt: skip
    setup = (
        _bill_setup(db, supplier, reading.invoice_date, pool)
        if d.doc_type == "invoice" and reading.invoice_date is not None
        else None
    )
    if setup is not None:
        _apply_bill(d, setup, rows)
    else:
        from p2p.invoices import non_po  # noqa: PLC0415 - only a supplier with a rule can switch a draft to a bill

        _build_lines(
            db, d, rows, pool, doc_pos,
            bill_possible=d.doc_type == "invoice"
            and bool(reading.invoice_date and non_po.approved_categories(db, supplier, reading.invoice_date)),
        )  # fmt: skip
    d.assumptions += _re_pointed_orders(db, supplier, reading, pool, d)
    if reading.ref_invoice_no and d.doc_type in ("credit_note", "debit_note"):
        d.ref_invoice_no = _ref_invoice(db, supplier, reading.ref_invoice_no)
        if d.ref_invoice_no is None:
            d.problems.append(
                f"the invoice {reading.ref_invoice_no} that the {d.doc_type.replace('_', ' ')} refers to is not on file"
            )
    return _finish(db, d, pool, reading.total)


# ---- storing, entering --------------------------------------------------------------------------


def _store(
    db: Session,
    *,
    source: str,
    email_id: int | None,
    document_id: int | None,
    filename: str | None,
    document_hash: str,
    supplier: str | None,
    status: str,
    path: str,
    draft: Draft | None = None,
    reading: InvoiceReading | None = None,
    qr: einvoice.EInvoice | None = None,
    problems: list[str] | None = None,
    confidence: float | None = None,
    model: str | None = None,
    created_by: str | None = None,
    received_on: date | None = None,
    received_at: datetime | None = None,
    sender_verdict: str | None = None,
    kind: str | None = None,
) -> int:
    all_problems = [*(problems or []), *(draft.problems if draft else [])]
    return int(
        db.execute(
            text(
                "insert into invoice_draft (source, email_id, document_id, filename, document_hash, supplier_code, status, path, "
                "reading, qr, proposal, problems, assumptions, confidence, model, prompt_version, created_by, received_on, "
                "received_at, sender_verdict, kind) values "
                "(:s, :e, :d, :f, :h, :sup, :st, :p, cast(:rd as jsonb), cast(:q as jsonb), cast(:pr as jsonb), cast(:pb as jsonb), "
                "cast(:a as jsonb), :c, :m, :pv, :by, :ron, :rat, :sv, :k) returning id"
            ),
            {
                "s": source, "e": email_id, "d": document_id, "f": filename, "h": document_hash, "sup": supplier, "st": status,
                "p": path, "rd": _json(reading.model_dump(mode="json")) if reading else None,
                "q": _json(qr.as_json()) if qr else None, "pr": _json(asdict(draft)) if draft else None,
                "pb": _json(all_problems), "a": _json(draft.assumptions if draft else []), "c": confidence, "m": model,
                "pv": step.PROMPT_VERSION if reading else None, "by": created_by, "ron": received_on, "rat": received_at,
                "sv": sender_verdict, "k": kind,
            },
        ).scalar_one()
    )  # fmt: skip


def read_document(
    db: Session,
    tenant: str,
    data: bytes,
    filename: str,
    *,
    source: str,
    gateway: Gateway,
    as_of: date,
    email_id: int | None = None,
    document_id: int | None = None,
    sender: str | None = None,
    supplier_code: str | None = None,
    user_id: int = 0,
    received_at: datetime | None = None,
    received_on: date | None = None,
    auth: dict[str, Any] | None = None,
) -> int:
    """Read one document into a draft. Returns the draft's id (the earlier one if this file was read before).

    A mailed document keeps the day and time we stored the mail; a failed sender authentication is never read by a
    model (D53, 10.8). Every draft, however clean, waits for AP (10.10)."""
    digest = hashlib.sha256(data).hexdigest()
    earlier = db.execute(
        text(
            "select id from invoice_draft where document_hash = :h and status in ('pending', 'needs_person', 'applied')"
        ),
        {"h": digest},
    ).scalar()
    if earlier:
        return int(earlier)
    verdict = str((auth or {}).get("verdict") or "none")
    common: dict[str, Any] = {
        "source": source, "email_id": email_id, "document_id": document_id, "filename": filename, "document_hash": digest,
        "created_by": str(user_id) if user_id else None, "received_on": received_on or as_of,
        "received_at": received_at or datetime.now(UTC), "sender_verdict": verdict if sender else None,
    }  # fmt: skip
    address = parseaddr(sender or "")[1].strip().lower()

    def finish(**kw: Any) -> int:
        draft_id = _store(db, **common, **kw)
        audit.record(
            db, SERVICE, "invoice_draft.create", "invoice_draft", draft_id,
            after={
                "status": kw["status"], "path": kw["path"], "supplier": kw.get("supplier"), "file": filename,
                "auth_verdict": common["sender_verdict"], "received_on": common["received_on"],
            },
            model=kw.get("model"), prompt_version=step.PROMPT_VERSION if kw.get("reading") else None,
        )  # fmt: skip
        db.commit()
        return draft_id

    try:
        source_text = extract_text(data, filename)
    except Exception as exc:  # noqa: BLE001 - an unreadable file becomes a task for a person, not a failure
        return finish(
            supplier=supplier_code,
            status="needs_person",
            path="none",
            problems=[f"the document could not be read: {type(exc).__name__}"],
        )
    if document_kind(source_text, filename, loose=True):  # an identity or bank document is never read by a model
        return finish(
            supplier=supplier_code,
            status="needs_person",
            path="none",
            problems=["the document is an identity or bank document, not an invoice: a person reads it"],
        )
    qr = einvoice.find_einvoice(data, filename)

    supplier = supplier_code or (supplier_by_sender(db, sender) if sender else None)
    via = "chosen" if supplier_code else "sender"
    if supplier is None:
        found = supplier_by_gstin(db, qr.seller_gstin if qr else None) or next(
            (s for g in _gstins_in(source_text) if (s := supplier_by_gstin(db, g))), None
        )
        supplier, via = found, "GSTIN"
    failed = (auth or {}).get("failed") or "no detail"
    if verdict == "fail" and not supplier_code:
        draft_id = finish(
            supplier=supplier, status="needs_person", path="none", qr=qr,
            problems=[f"the sender's mail server failed its authentication ({failed}): the mail was not read"],
        )  # fmt: skip
        if (assignee := _ap_user(db)) is not None:
            tasks.create_task(
                db, tenant, kind="invoice_sender_check",
                title=f"Invoice mail from {address or 'an unknown address'} not read: check it with the supplier",
                assignee=assignee, sla_hours=18,
                payload={"invoice_draft": draft_id, "email_id": email_id, "from": address},
            )  # fmt: skip
        return draft_id
    if supplier is None:
        return finish(
            supplier=None, status="needs_person", path="none", qr=qr,
            problems=["not read automatically: neither the sender nor the GSTIN on the document belongs to a supplier on file. "
                "Enter the details by hand, or add the supplier first"],
        )  # fmt: skip
    if qr and qr.seller_gstin and supplier_by_gstin(db, qr.seller_gstin) not in (None, supplier):
        return finish(
            supplier=supplier, status="needs_person", path="none", qr=qr,
            problems=[f"the QR code names {qr.seller_gstin}, the GSTIN of another supplier; it came from {supplier} ({via})"],
        )  # fmt: skip
    if qr and not qr.irn_ok:
        return finish(
            supplier=supplier, status="needs_person", path="none", qr=qr,
            problems=["the IRN in the QR code is not the one this invoice's own details give: it was altered or is another document's"],
        )  # fmt: skip

    pool = candidates(db, supplier)
    # A code that agrees with itself may still belong to another invoice: its number, date, GSTIN and total must be on
    # the printed page. If not, the page is read as printed (never the code's header) and a person is told why.
    off_page = einvoice.page_mismatches(qr, source_text) if qr else []
    draft = draft_from_qr(db, supplier, qr, source_text, pool) if qr and not off_page else None
    reading: InvoiceReading | None = None
    model: str | None = None
    confidence: float | None = None
    path = "qr"
    if draft is None or (draft.problems and draft.doc_type == "invoice" and draft.kind == "po"):
        name = db.execute(
            text("select coalesce(nullif(trade_name, ''), legal_name) from supplier where code = :c"),
            {"c": supplier},
        ).scalar()
        number = _number_from_text(source_text) or (draft.invoice_number if draft else None)
        invoice = f"the invoice {number}" if number else "the invoice"
        outcome = run_step(
            db, tenant, step.STEP, source_text[: step.MAX_SOURCE_CHARS], gateway=gateway, review_assignee=_ap_user(db),
            entity="invoice_document", entity_id=digest[:12], review_title=f"Check {invoice} from {name or supplier}",
        )  # fmt: skip
        model = f"{outcome.completion.provider}/{outcome.completion.model}" if outcome.completion else None
        if outcome.status != "ok" or not isinstance(outcome.value, InvoiceReading):
            # Never nothing: keep what passed its check and read the rest from the text by code; a person checks it all.
            answer = outcome.value if isinstance(outcome.value, InvoiceReading) else None
            reading = answer
            if draft is None:
                merged, checks = merge_reading(answer, source_text[: step.MAX_SOURCE_CHARS], pool)
                draft = draft_from_reading(db, supplier, merged, qr, source_text, pool, page_agrees=not off_page)
                draft.checks, draft.read_by = checks, "model" if answer else "text"
                path, confidence = ("model" if answer else "none"), answer.confidence if answer else None
            draft.problems[:0] = [_not_reliable(answer, draft, outcome.failures), *draft.checks.values()]
        else:
            reading, path = outcome.value, "model"
            confidence = reading.confidence
            draft = draft_from_reading(db, supplier, reading, qr, source_text, pool, page_agrees=not off_page)
    else:
        confidence = 1.0
    if off_page:
        draft.problems[:0] = [*off_page, "the QR code and the printed page do not agree: check which invoice this is"]
    if sender and source == "email" and verdict == "none":
        draft.assumptions.append("the sender could not be authenticated")
    if sender and source == "email" and via == "GSTIN":
        draft.assumptions.append(f"sent from {address}, not a registered contact of {supplier}")
    status = "pending" if not draft.problems else "needs_person"
    return finish(
        supplier=supplier,
        status=status,
        path=path,
        draft=draft,
        reading=reading,
        qr=qr,
        confidence=confidence,
        model=model,
        kind=draft.kind,
    )


def _not_reliable(answer: InvoiceReading | None, draft: Draft, failures: list[str]) -> str:
    if answer is None:
        return "the assistant did not read this document: the fields shown were read from its text by code; check them"
    if draft.checks:
        return "the assistant's reading did not pass every check: read the fields marked Check from the document"
    unsure = next((f for f in failures if f.startswith("confidence")), None)
    return (
        "the assistant's reading was not reliable enough to use as it is"
        + (f" ({unsure})" if unsure else "")
        + (": check the fields against the document")
    )


def _ap_user(db: Session) -> int | None:
    """Send invoice review only to a login with permission to book invoices."""
    found = db.execute(
        text(
            "select min(ur.user_id) from user_role ur join role_permission rp on rp.role = ur.role "
            "where rp.action = 'invoice.book'"
        )
    ).scalar()
    return int(found) if found is not None else None


def to_invoice_in(
    d: dict[str, Any], channel: str, received_at: datetime | None, documents: list[dict[str, Any]] | None = None
) -> invoices.InvoiceIn:
    def dec(v: Any) -> Decimal | None:
        return D(str(v)) if v not in (None, "") else None

    kind = d.get("kind") or "po"
    return invoices.InvoiceIn(
        supplier_code=d["supplier_code"],
        supplier_invoice_no=d["invoice_number"],
        invoice_date=date.fromisoformat(d["invoice_date"]),
        type=d.get("doc_type") or "invoice",
        issuer="supplier",  # a document the supplier sent: its debit note raises what we owe
        kind=kind,
        category_code=d.get("category_code") if kind == "non_po" else None,
        cost_centre_code=d.get("cost_centre_code") if kind == "non_po" else None,
        gl_code=d.get("gl_code") if kind == "non_po" else None,
        documents=documents or [],
        not_duplicate_reason=d.get("not_duplicate_reason"),
        supplier_gstin=d.get("supplier_gstin"),
        buyer_gstin=d.get("buyer_gstin"),
        irn=d.get("irn"),
        eway_bill_no=d.get("eway_bill"),
        ref_invoice_no=d.get("ref_invoice_no"),
        channel=channel,
        received_at=received_at,
        taxable=dec(d.get("taxable")),
        cgst=dec(d.get("cgst")),
        sgst=dec(d.get("sgst")),
        igst=dec(d.get("igst")),
        total=dec(d.get("total")),
        lines=[
            invoices.InvLine(
                po_no=ln.get("po_no") if kind == "po" else None,
                po_line_no=int(ln["po_line_no"]) if kind == "po" and ln.get("po_line_no") else None,
                qty=D(str(ln["qty"])), unit_price=D(str(ln["unit_price"])),
                gst_rate=dec(ln.get("gst_rate")), taxable=dec(ln.get("taxable")), description=ln.get("description"),
            )
            for ln in d.get("lines", [])
        ],
        charges=[invoices.InvCharge(c["type"], D(str(c["amount"])), D(str(c["rate"])) if c.get("rate") not in (None, "") else _read_charge_rate(d)) for c in d.get("charges", [])],
    )  # fmt: skip


def _read_charge_rate(d: dict[str, Any]) -> Decimal:
    """A charge read without its rate takes the goods' highest rate, as the order's charges do."""
    return charge_rate([D(str(ln["gst_rate"])) for ln in d.get("lines", []) if ln.get("gst_rate") not in (None, "")])


# ---- the person's decision --------------------------------------------------------------------


def draft_warnings(db: Session, row: dict[str, Any]) -> list[str]:
    """What Confirm would refuse or cancel, shown on an open draft before it comes to that: a number or IRN already on
    file, and a GSTIN that is malformed or not the one the order was placed with. Read when the draft is opened."""
    proposal = row["proposal"] or {}
    if row["status"] not in ("pending", "needs_person") or not proposal:
        return []
    out: list[str] = []
    supplier, number, written = (
        proposal.get("supplier_code"),
        proposal.get("invoice_number"),
        proposal.get("invoice_date"),
    )
    if supplier and number and written:
        on = date.fromisoformat(str(written))
        key = matching.normalize_invoice_no(str(number))
        twin, irn_twin = invoices.twin_of(
            db, supplier, financial_year(on), proposal.get("doc_type") or "invoice", key, proposal.get("irn")
        )
        if twin:
            out.append(invoices.copy_words(twin, "number"))
        elif irn_twin:
            out.append(invoices.copy_words(irn_twin[0], "irn"))
    orders = [ln["po_no"] for ln in proposal.get("lines") or [] if ln.get("po_no")]
    if words := invoices.buyer_gstin_words(db, proposal.get("buyer_gstin"), orders):
        out.append(words)
    return out


def _locked(db: Session, draft_id: int) -> dict[str, Any]:
    row = db.execute(text("select * from invoice_draft where id = :i for update"), {"i": draft_id}).mappings().first()
    if row is None:
        raise ReadingError(f"draft {draft_id} does not exist")
    return dict(row)


def confirm_draft(
    db: Session,
    draft_id: int,
    user_id: int,
    *,
    as_of: date,
    edits: dict[str, Any] | None = None,
    received_at: datetime | None = None,
) -> invoices.Entered:
    """Enter the invoice of a draft. `edits` lets AP correct what was read: header fields (supplier_code, invoice_number,
    invoice_date, ref_invoice_no, doc_type, kind, category_code, cost_centre_code, gl_code, supporting_document_id,
    not_duplicate_reason) and lines by position (qty, unit_price, po_no, po_line_no, description, gst_rate). A bill is
    entered on the day the document was received, whatever day AP confirms. All of `enter_invoice`'s checks apply."""
    row = _locked(db, draft_id)
    if row["status"] not in ("pending", "needs_person"):
        raise ReadingError(f"draft {draft_id} is {row['status']}; only an open draft can be confirmed")
    proposal = dict(row["proposal"] or {})
    if not proposal:
        raise ReadingError("nothing was read from this document: enter the invoice by hand")
    header = (
        "supplier_code", "invoice_number", "invoice_date", "ref_invoice_no", "doc_type", "kind",
        "category_code", "cost_centre_code", "gl_code", "supporting_document_id", "not_duplicate_reason",
    )  # fmt: skip
    for key in header:
        if edits and edits.get(key) not in (None, ""):
            proposal[key] = edits[key]
    lines = proposal.get("lines", [])
    for pos, change in ((edits or {}).get("lines") or {}).items():
        ln = lines[int(pos)]
        for key in ("qty", "unit_price", "po_no", "po_line_no", "description", "gst_rate"):
            if change.get(key) not in (None, ""):
                ln[key] = change[key]
        ln["taxable"] = None  # the amount printed no longer describes the corrected line
    if edits and edits.get("lines"):
        proposal["total"] = None
    if problem := _missing_note_ref(proposal.get("doc_type", "invoice"), proposal.get("ref_invoice_no")):
        raise ReadingError(problem)
    if row["status"] == "needs_person" and not edits and proposal.get("problems"):
        raise ReadingError("this draft has problems: correct them, or enter the invoice by hand")
    if not proposal.get("supplier_code") or not proposal.get("invoice_number") or not proposal.get("invoice_date"):
        raise ReadingError("the supplier, the invoice number and the date are needed")
    documents: list[dict[str, Any]] = []
    if (proposal.get("kind") or "po") == "non_po":
        if row["document_id"]:
            documents.append({"id": int(row["document_id"]), "kind": "copy"})
        supporting = proposal.get("supporting_document_id")
        if supporting:
            documents.append({"id": int(supporting), "kind": "supporting"})
    received = row["received_on"] or as_of
    data = to_invoice_in(
        proposal,
        "email" if row["source"] == "email" else "upload",
        row["received_at"] or received_at,
        documents,
    )
    try:
        entered = invoices.enter_invoice(db, data, user_id, as_of=received)
    except invoices.InvoiceError:
        db.rollback()
        raise
    db.execute(
        text(
            "update invoice_draft set status = 'applied', invoice_no = :n, decided_by = :by, decided_at = now() where id = :i"
        ),
        {"n": entered.no, "by": f"user:{user_id}", "i": draft_id},
    )
    audit.record(
        db, Actor("user", str(user_id)), "invoice_draft.confirm", "invoice_draft", draft_id,
        after={"invoice": entered.no, "status": entered.status, "edited": bool(edits), "received_on": str(received)},
    )  # fmt: skip
    db.commit()
    return entered


def dismiss_draft(db: Session, draft_id: int, user_id: int, note: str | None = None) -> None:
    row = _locked(db, draft_id)
    if row["status"] in ("applied", "dismissed"):
        raise ReadingError(f"draft {draft_id} is already {row['status']}")
    db.execute(
        text(
            "update invoice_draft set status = 'dismissed', decided_by = :by, decided_at = now(), decision_note = :n where id = :i"
        ),
        {"by": f"user:{user_id}", "n": note, "i": draft_id},
    )
    audit.record(db, Actor("user", str(user_id)), "invoice_draft.dismiss", "invoice_draft", draft_id, reason=note)
    db.commit()


# ---- email ------------------------------------------------------------------------------------


def is_invoice_mailbox(db: Session, to_addrs: list[str]) -> bool:
    box = db.execute(text("select value from org_setting where key = 'invoice_receipt_mailbox'")).scalar()
    if not box:
        return False
    return str(box).strip().lower() in {parseaddr(a)[1].strip().lower() for a in to_addrs}


def read_email(db: Session, tenant: str, email_id: int, gateway: Gateway, *, as_of: date) -> list[int]:
    """Read every document attached to a mail sent to the invoice mailbox. Returns the drafts' ids."""
    from p2p.platform import storage

    mail = (
        db.execute(
            text(
                "select id, from_addr, subject, sent_at, created_at, received_on, auth, attachment_ids "
                "from email_message where id = :i and direction = 'in'"
            ),
            {"i": email_id},
        )
        .mappings()
        .first()
    )
    if mail is None:
        return []
    ids: list[int] = []
    documents = [int(x) for x in (mail["attachment_ids"] or [])]
    readable = 0
    for doc_id in documents:
        row = db.execute(text("select filename, storage_key from document where id = :i"), {"i": doc_id}).first()
        if row is None or Path(row[0]).suffix.lower() not in SUPPORTED:
            continue
        if db.execute(
            text("select 1 from invoice_draft where email_id = :e and document_id = :d"), {"e": email_id, "d": doc_id}
        ).first():
            continue
        readable += 1
        ids.append(
            read_document(
                db,
                tenant,
                storage.get_storage().get(tenant, row[1]),
                row[0],
                source="email",
                gateway=gateway,
                as_of=as_of,
                email_id=email_id,
                document_id=doc_id,
                sender=mail["from_addr"],
                received_at=mail["created_at"],
                received_on=mail["received_on"] or as_of,
                auth=mail["auth"],
            )
        )
    already = db.execute(text("select 1 from invoice_draft where email_id = :e limit 1"), {"e": email_id}).first()
    if readable == 0 and not already:
        draft = _store(
            db, source="email", email_id=email_id, document_id=None, filename=None, document_hash=None,  # type: ignore[arg-type]
            supplier=supplier_by_sender(db, mail["from_addr"] or ""), status="needs_person", path="none",
            problems=[f"the mail '{mail['subject']}' has no invoice document (PDF or image) attached"],
        )  # fmt: skip
        db.commit()
        ids.append(draft)
    return ids


@worker.register("read_invoice_email")
def _read_email_job(ctx: worker.JobContext) -> None:
    from p2p.agents import capabilities  # noqa: PLC0415 - the switch imports the agents
    from p2p.ai_steps.gateway import Gateway as RealGateway
    from p2p.platform import routing

    with Session(routing.engine_for(ctx.tenant)) as db:  # a person sees every draft that needs one on the Invoices page
        if capabilities.job_allowed(db, ctx.tenant, "read_invoice_email", ctx.payload):  # else handed to a person
            read_email(
                db, ctx.tenant, int(ctx.payload["email_id"]), RealGateway(), as_of=ctx.now.astimezone(IST).date()
            )
