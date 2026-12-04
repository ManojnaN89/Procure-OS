"""The purchase order as a document (PDF) that goes to the supplier with the email.

The layout is fixed; the terms text comes from a template the company can change (the setting `po_terms_template`, a
Jinja text with the order's own values). Everything on the page is read from the order as it is stored. The document of
a version is rendered once, when the version is mailed, and kept (orders/versions.py); a version not yet issued is drawn
live with the title marked "DRAFT: not issued". The page names the version, the day it was made, and for a contract line
the contract price version it was bought at (D48).
"""

import logging
from decimal import Decimal
from functools import partial
from io import BytesIO
from typing import Any, TypedDict, cast
from xml.sax.saxutils import escape

from jinja2.sandbox import SandboxedEnvironment
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST
from p2p.formulas.money import format_inr, format_qty
from p2p.formulas.orders import line_amounts, reverse_charge_marked
from p2p.formulas.payment import MSME_CATEGORIES, STATUTORY_DAYS, section_label
from p2p.formulas.words import count, delivery_terms_words, payment_terms_words
from p2p.platform import emails, labels, outbox

log = logging.getLogger(__name__)
DEFAULT_TERMS = (
    "1. Deliver as scheduled. Unless agreed otherwise, the late delivery penalty is 0.5% of the value of the "
    "delayed goods per week, up to 5% of that value.\n"
    "2. Goods must match the description, quantity and price above. Extra or short supply needs our written approval. "
    "We may inspect and reject goods within 7 working days of receipt. Rejected goods are returned at your cost.\n"
    "3. Warranty is as quoted, or 12 months from delivery.\n"
    "4. Quote the order number {{ po_no }} on every delivery note and invoice. The invoice must show our GSTIN. "
    "Payment is due as stated above.\n"
    "5. We may cancel for non-delivery after giving notice.\n"
    "6. The courts of the buyer's registered office city have jurisdiction.\n"
    "7. In a conflict, this purchase order takes precedence, followed by the agreed quotation and then these terms.\n"
    "8. Please acknowledge this order within {{ ack_days }} working days with the date you will deliver."
)
_ENV = SandboxedEnvironment(autoescape=False)


class DocumentError(Exception):
    pass


def _rs(value: Any) -> str:
    return format_inr(value).replace("₹ ", "Rs ")


def _setting(db: Session, key: str, default: str) -> str:
    value = db.execute(text("select value from org_setting where key = :k"), {"k": key}).scalar()
    return str(value) if value not in (None, "") else default


MAX_TERMS = 4000
_SAMPLE = {"po_no": "PO-CKN-2627-00001", "payment_terms": "NET30", "delivery_terms": "for_destination", "ack_days": "2"}


def terms_problems(template: str) -> list[str]:
    """What is wrong with a terms template, in words for the person changing the setting `po_terms_template` (empty when
    it is fine): too long, or it does not render with an order's values in the sandbox."""
    found: list[str] = []
    if len(template) > MAX_TERMS:
        found.append(f"the text is longer than {MAX_TERMS} characters")
    try:
        _ENV.from_string(template).render(**_SAMPLE)
    except Exception as exc:  # noqa: BLE001 - any fault of the template is the editor's to fix
        found.append(f"the template does not work ({type(exc).__name__}: {str(exc)[:120]}); the fields are "
                     + ", ".join("{{ " + k + " }}" for k in _SAMPLE))  # fmt: skip
    return found


class PaymentOffer(TypedDict):
    payment_terms: str
    payment_days: int | None
    msme_agreement: str | None
    msme_days: int | None


def _payment_terms(db: Session, code: str | None) -> tuple[str, int | None]:
    row = (
        db.execute(text("select name, days, baseline from payment_terms where code = :c"), {"c": code}).first()
        if code
        else None
    )
    name, days, baseline = row if row else (None, None, None)
    label = payment_terms_words(code, name, days, baseline)
    if days is None:
        raw = (code or "").strip().upper()
        net = raw[3:].rstrip("RA")
        if raw.startswith("NET") and net.isdecimal() and len(net) <= 9:
            days = int(net)
        elif raw == "IMM":
            days = 0
    return label, days


def current_payment_offer(db: Session, po_no: str) -> PaymentOffer:
    from p2p.invoices.payment import msme_limits  # noqa: PLC0415 - reuse the payment service's company policy

    code, category, agreed, agreed_days = db.execute(
        text(
            "select p.payment_terms_code, s.msme_category, s.msme_agreement, s.agreed_payment_days "
            "from po p join supplier s on s.code = p.supplier_code where p.no = :n"
        ),
        {"n": po_no},
    ).one()
    terms, days = _payment_terms(db, code)
    msme_days = None
    clause = None
    if category in MSME_CATEGORIES:
        limits = msme_limits(db)
        caps = [STATUTORY_DAYS, limits.max_days, days if days is not None else limits.no_agreement_days]
        if agreed and agreed_days is not None:
            caps.append(agreed_days)
        msme_days = min(caps)
        clause = (
            f"Payment within {count(msme_days, 'calendar day')} of acceptance or deemed acceptance of the goods "
            f"or services under section 15 of the MSMED Act, up to {STATUTORY_DAYS} days. "
            "This deadline takes priority over any longer payment term. Interest is payable on late payment under section 16."
        )
    return {"payment_terms": terms, "payment_days": days, "msme_agreement": clause, "msme_days": msme_days}


def payment_offer(db: Session, po_no: str, version: int) -> PaymentOffer:
    """Read the issued terms, or look them up for a draft or an older order without a stored offer."""
    saved = db.execute(
        text("select payment_offer from po_version where po_no = :n and version = :v"), {"n": po_no, "v": version}
    ).scalar()
    return cast(PaymentOffer, saved) if saved else current_payment_offer(db, po_no)


def payment_summary(offer: PaymentOffer) -> str:
    terms = offer["payment_terms"].rstrip(".")
    if offer["payment_days"] == 0 and terms.startswith("0 days from "):
        trigger = terms.removeprefix("0 days from ")
        terms = "Payment on receipt of invoice" if trigger == "invoice" else f"Payment on {trigger}"
    if (days := offer["msme_days"]) is not None:
        deadline = (
            "payment on acceptance or deemed acceptance"
            if days == 0
            else f"payment within {count(days, 'calendar day')} of acceptance or deemed acceptance"
        )
        return f"{terms}, subject to {deadline} under section 15 of the MSMED Act."
    return terms


def terms_in_words(db: Session, po: dict[str, Any]) -> tuple[str, str]:
    """The order's payment terms and delivery terms as a person reads them ('30 days from invoice', 'Delivered to our
    location'), never the stored codes."""
    payment, _ = _payment_terms(db, po["payment_terms_code"])
    return payment, delivery_terms_words(po["delivery_terms"])


def terms_text(db: Session, po: dict[str, Any], *, payment: str | None = None) -> str:
    """The company's terms template filled with this order's values. A template that does not render falls back to the
    standard text, so a typo in the setting never stops an order from going out."""
    if payment is None:
        payment, _ = terms_in_words(db, po)
    delivery = delivery_terms_words(po["delivery_terms"])
    values = {
        "po_no": po["no"],
        "payment_terms": payment,
        "delivery_terms": delivery,
        "ack_days": _setting(db, "supplier_ack_due_days", "2"),
    }
    for template in (_setting(db, "po_terms_template", DEFAULT_TERMS), DEFAULT_TERMS):
        try:
            return _ENV.from_string(template).render(**values)
        except Exception:  # noqa: BLE001 - any template fault means the standard text
            log.warning("the purchase order terms template did not render; the standard text is used", exc_info=True)
    return ""  # unreachable: the standard text always renders


class Pdf:
    """The layout our documents share (the order, the quotation request): the company heading, a box with the two
    parties, a table of lines and plain paragraphs, built to A4 bytes. Values put on the page are escaped here."""

    def __init__(self, db: Session) -> None:
        self.company = db.execute(text("select legal_name, registered_address, pan from company limit 1")).first()
        styles = getSampleStyleSheet()
        self.body = ParagraphStyle("body", parent=styles["BodyText"], fontSize=9, leading=12)
        self.small = ParagraphStyle("small", parent=self.body, fontSize=8, leading=10)
        self.heading = ParagraphStyle("heading", parent=styles["Title"], fontSize=16, leading=20, alignment=0)
        self.bold = ParagraphStyle("bold", parent=self.body, fontName="Helvetica-Bold")
        self.story: list[Any] = []

    def p(self, value: object, style: ParagraphStyle | None = None) -> Paragraph:
        return Paragraph(escape(str(value)).replace("\n", "<br/>"), style or self.body)

    def add(self, *items: Any) -> None:
        self.story.extend(items)

    def space(self, height_mm: float) -> None:
        self.story.append(Spacer(1, height_mm * mm))

    def title(self, title: str, dated: str) -> None:
        """The company's name and address, then the document's title and date."""
        self.add(self.p(self.company[0] if self.company else "Our company", self.heading))
        self.add(self.p((self.company[1] if self.company else "") or "", self.small))
        self.space(4)
        self.add(self.p(title, ParagraphStyle("h2", parent=self.heading, fontSize=13)), self.p(dated))
        self.space(3)

    def parties(self, left: tuple[str, list[str]], right: tuple[str, list[str]]) -> None:
        """Two boxes side by side, each a bold label over its lines (empty lines are left out)."""

        def box(label: str, rows: list[str]) -> Paragraph:
            return Paragraph(f"<b>{escape(label)}</b><br/>" + "<br/>".join(escape(r) for r in rows if r), self.body)

        table = Table([[box(*left), box(*right)]], colWidths=[90 * mm, 90 * mm])
        table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOX", (0, 0), (-1, -1), 0.4, colors.grey)]))
        self.add(table)
        self.space(4)

    def lines(self, rows: list[list[Any]], widths_mm: list[float], right_cols: tuple[int, int]) -> None:
        """A table with a grey header row; the columns between right_cols are numbers, aligned right."""
        table = Table(rows, colWidths=[w * mm for w in widths_mm], repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("FONTSIZE", (0, 0), (-1, -1), 8),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8e8e8")),
                    ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("ALIGN", (right_cols[0], 1), (right_cols[1], -1), "RIGHT"),
                ]
            )
        )
        self.add(table)
        self.space(3)

    def build(self, title: str) -> bytes:
        return self._build(title)

    def _build(self, title: str, **options: Any) -> bytes:
        buffer = BytesIO()
        SimpleDocTemplate(
            buffer, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm, bottomMargin=15 * mm,
            title=title, author=str(self.company[0]) if self.company else "",
        ).build(self.story, **options)  # fmt: skip
        return buffer.getvalue()


# ReportLab has no type stubs for Canvas.
class _PageNumbers(Canvas):  # type: ignore[misc]
    def __init__(self, *args: Any, order_no: str, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.order_no = order_no
        self.pages: list[dict[str, Any]] = []

    def showPage(self) -> None:
        self.pages.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total = len(self.pages)
        for state in self.pages:
            self.__dict__.update(state)
            self.setFont("Helvetica", 8)
            self.drawString(15 * mm, 9 * mm, self.order_no)
            self.drawRightString(195 * mm, 9 * mm, f"Page {self.getPageNumber()} of {total}")
            super().showPage()
        super().save()


class _OrderPdf(Pdf):
    def __init__(self, db: Session, order_no: str) -> None:
        super().__init__(db)
        self.order_no = order_no

    def build(self, title: str) -> bytes:
        return self._build(title, canvasmaker=partial(_PageNumbers, order_no=self.order_no))


_SMALL = (
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
    "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
)  # fmt: skip
_TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")


def _indian_words(number: int) -> str:
    if number < 20:
        return _SMALL[number]
    if number < 100:
        tens, units = divmod(number, 10)
        return _TENS[tens] + (f"-{_SMALL[units]}" if units else "")
    for scale, word in ((10_000_000, "crore"), (100_000, "lakh"), (1_000, "thousand"), (100, "hundred")):
        if number >= scale:
            whole, rest = divmod(number, scale)
            return f"{_indian_words(whole)} {word}" + (f" {_indian_words(rest)}" if rest else "")
    raise AssertionError("number below one hundred")


def _amount_in_words(total: Decimal) -> str:
    rupees, _, paise = f"{total.copy_abs():.2f}".partition(".")
    whole, fraction = int(rupees), int(paise)
    sign = "minus " if total < 0 else ""
    return (
        f"{sign}{_indian_words(whole)} {'rupee' if whole == 1 else 'rupees'} and "
        f"{_indian_words(fraction)} {'paisa' if fraction == 1 else 'paise'} only"
    ).capitalize()


def _state(db: Session, code: str | None) -> str:
    if not code:
        return ""
    name = db.execute(text("select name from ref_gst_state where code = :c"), {"c": code}).scalar()
    return f"{name} ({code})" if name else code


def _parties(db: Session, doc: Pdf, po: dict[str, Any], supplier: dict[str, Any]) -> str | None:
    buyer_gstin = po["buyer_gstin"]
    legal_address, buyer_state = db.execute(
        text("select legal_address, state_code from gst_registration where gstin = :g"), {"g": buyer_gstin}
    ).first() or (None, None)
    buyer_state = buyer_state or (buyer_gstin[:2] if buyer_gstin else None)
    supplier_gstin = po["supplier_gstin"]
    sup_state = supplier_gstin[:2] if supplier_gstin else supplier["state_code"]
    supplier_block = [
        supplier["legal_name"] or supplier["trade_name"] or po["supplier_code"],
        f"Trading as {supplier['trade_name']}" if supplier["legal_name"] and
        supplier["trade_name"] not in (None, "", supplier["legal_name"]) else "",
        supplier_address(db, po["supplier_code"], supplier_gstin),
        f"Supplier code {po['supplier_code']}",
        f"GSTIN {supplier_gstin}" if supplier_gstin else "",
        f"PAN {supplier['pan']}" if supplier["pan"] else "",
        f"State {_state(db, sup_state)}" if sup_state else "",
    ]  # fmt: skip
    if supplier["msme_category"] in ("micro", "small", "medium"):
        supplier_block.append(f"MSME category: {supplier['msme_category'].capitalize()}")
        if supplier["udyam_no"]:
            supplier_block.append(f"Udyam {supplier['udyam_no']}")
    company = doc.company or ("Our company", None, None)
    doc.parties(
        ("Supplier", supplier_block),
        ("Bill to", [
            company[0] or "Our company", legal_address or company[1] or "",
            f"GSTIN {buyer_gstin}" if buyer_gstin else "", f"PAN {company[2]}" if company[2] else "",
            f"State {_state(db, buyer_state)}" if buyer_state else "",
        ]),
    )  # fmt: skip
    ship = db.execute(
        text("select name, address, city, pincode, state_code, gstin from location where code = :c"),
        {"c": po["ship_to_location"]},
    ).one()
    code = po["ship_to_location"]
    supply_state = cast(str | None, ship.state_code)
    ship_name = f"{ship.name} ({code})" if ship.name else code
    doc.add(doc.p("Deliver to", doc.bold), doc.p(", ".join(x for x in (ship_name, *ship[1:4]) if x)))
    if ship.gstin and ship.gstin[:2] == supply_state:
        doc.add(doc.p(f"Delivery GSTIN: {ship.gstin}", doc.small))
    supply = _state(db, supply_state)
    doc.add(doc.p(f"Place of supply: {supply or 'Not specified'}"))
    doc.space(3)
    return supply_state


def _line_tax(line: dict[str, Any]) -> str:
    taxes = []
    for key in ("cgst", "sgst", "igst", "cess"):
        if line[key]:
            rate = line[f"{key}_rate"]
            percent = f" {format_qty(rate)}%" if rate is not None else ""
            taxes.append(f"{key.upper()}{percent}: {_rs(line[key])}")
    return "\n".join(taxes) or f"GST rate {format_qty(line['gst_rate'])}%\nTax charged: {_rs(line['igst'])}"


def _line_table(doc: Pdf, lines: list[dict[str, Any]], charges: list[dict[str, Any]]) -> None:
    rows: list[list[Any]] = [["#", "Item", "HSN/SAC", "Qty / Unit", "Unit rate", "Taxable", "Tax", "Needed by"]]
    for ln in lines:
        item = ln["description"] or ""
        if ln["item_code"]:
            item += f" ({ln['item_code']})"
        if ln["price_contract"]:
            item += f"\nContract {ln['price_contract']} version {ln['price_version']}"
        scheduled = f"{ln['need_by']:%d %b %Y}" if ln["need_by"] else ""
        if ln["promised_date"] and ln["promised_date"] != ln["need_by"]:
            scheduled += f"\nConfirmed {ln['promised_date']:%d %b %Y}"
        rows.append([
            str(ln["line_no"]), doc.p(item, doc.small), ln["hsn_sac"] or "",
            doc.p(f"{format_qty(ln['qty'])} {ln['uom'] or ''}".strip(), doc.small),
            doc.p(f"Rs {format_qty(ln['unit_price'])}", doc.small), doc.p(_rs(ln["taxable"]), doc.small),
            doc.p(_line_tax(ln), doc.small), doc.p(scheduled.strip(), doc.small),
        ])  # fmt: skip
    for charge in charges:
        label = charge["type"].replace("_", " ").capitalize().replace("Packing forwarding", "Packing and forwarding")
        rows.append(["", doc.p(label, doc.small), "", "", "", _rs(charge["amount"]),
                     f"GST {format_qty(charge['gst_rate'])}%", ""])  # fmt: skip
    doc.add(doc.p("Delivery schedule", doc.bold))
    doc.lines(rows, [8, 44, 18, 17, 20, 22, 31, 19], (3, 5))


def _totals(doc: Pdf, po: dict[str, Any]) -> None:
    tax_rows: list[list[Any]] = [["Total before tax", _rs(po["taxable"])]]
    tax_rows.extend([key.upper(), _rs(po[key])] for key in ("cgst", "sgst", "igst", "cess") if po[key])
    tax_rows.extend([["Round-off", _rs(po["round_off"])], ["Order total", _rs(po["total"])]])
    totals = Table(tax_rows, colWidths=[40 * mm, 34 * mm], hAlign="RIGHT")
    totals.setStyle(
        TableStyle(
            [
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
            ]
        )
    )
    doc.add(totals)
    doc.space(5)
    doc.add(doc.p(f"Total in words: {_amount_in_words(po['total'])}"))


def _revision(db: Session, doc: Pdf, po_no: str, version: int) -> None:
    from p2p.orders import versions  # noqa: PLC0415 - versions stores the rendered document

    try:
        diff = versions.compare(db, po_no, version - 1, version)
    except versions.VersionError:
        doc.add(
            doc.p("Changes in this revision", doc.bold), doc.p("Earlier version details are unavailable.", doc.small)
        )
        return
    doc.add(doc.p(f"Version {version} supersedes version {version - 1}."), doc.p("Changes in this revision", doc.bold))
    changes = [(item["label"], item) for item in diff["header"]]
    for scope, label in (("lines", "line_no"), ("charges", "type")):
        for row in diff[scope]:
            prefix = f"Line {row[label]}" if scope == "lines" else f"Charge {row[label].replace('_', ' ')}"
            changes.extend((f"{prefix} · {item['label']}", item) for item in row["fields"])
    schedules = (
        db.execute(
            text("select promised_dates from po_version where po_no = :n and version in (:old, :new) order by version"),
            {"n": po_no, "old": version - 1, "new": version},
        )
        .scalars()
        .all()
    )
    if len(schedules) == 2 and all(schedule is not None for schedule in schedules):
        old, new = schedules
        changes.extend(
            (f"Line {n} · Confirmed delivery", {"before": old.get(n), "after": new.get(n)})
            for n in sorted(old.keys() | new.keys(), key=int)
            if old.get(n) != new.get(n)
        )
    for label, item in changes:
        before = item["before"] if item["before"] is not None else "—"
        after = item["after"] if item["after"] is not None else "—"
        doc.add(doc.p(f"• {label}: {before} to {after}", doc.small))
    if not changes:
        doc.add(doc.p("No changes to the recorded order fields.", doc.small))
    doc.space(3)


def _approval(db: Session, doc: Pdf, po: dict[str, Any], *, draft: bool) -> None:
    approved = db.execute(
        text(
            "select u.name, u.designation, s.acted_at from po_approval_step s "
            "join org_user u on u.code = coalesce(s.acted_by, s.approver) "
            "where s.po_no = :n and s.round = :r and s.status = 'approved' order by s.step"
        ),
        {"n": po["no"], "r": po["approval_round"]},
    ).all()
    doc.add(
        doc.p(
            "Approved by: " + ", ".join(row.name for row in approved)
            if approved
            else f"Issued without a buyer (touchless) under {po['touchless_rule']} and rule {po['rule_code']}"
            if po["touchless"]
            else f"Within the buyer's tier under rule {po['rule_code']}: issued by the buyer"
            if po["rule_code"]
            else "",
            doc.small,
        )
    )
    if approved and not draft:
        name, designation, at = approved[-1]
        at = at or po["approved_at"]
        if at:
            signer = ", ".join(x for x in (name, designation) if x)
            doc.add(
                doc.p(
                    f"Authorised signatory: {signer}, digitally approved in ProcureOS on {at.astimezone(IST):%d %b %Y}."
                )
            )
    elif not draft:
        doc.add(doc.p("Computer-generated purchase order.", doc.small))


def _quotation_references(db: Session, po: dict[str, Any]) -> list[str]:
    rows = db.execute(
        text("""
            select distinct q.no, r.line_no,
                coalesce(nullif(to_jsonb(q)->>'quotation_no', ''), nullif(to_jsonb(p)->>'quotation_no', ''),
                         nullif(to_jsonb(p)->>'quotation_number', '')) as quotation_no,
                coalesce(nullif(to_jsonb(q)->>'quotation_date', ''),
                         nullif(to_jsonb(p)->>'quotation_date', '')) as quotation_date,
                d.reading->'quote_sheet_fields' as sheet_fields
            from po_line_source s
            join quote q on q.no = s.source_ref and q.supplier_code = :supplier
            join rfq_line r on r.rfq_no = q.rfq_no and r.request_no = s.request_no and r.request_line_no = s.request_line_no
            join quote_line l on l.quote_no = q.no and l.rfq_line_no = r.line_no
            left join supplier_portal_quote_draft p on p.quote_id = q.no and p.state = 'submitted'
            left join quote_draft d on d.quote_no = q.no or (
                d.email_id = q.email_id and d.rfq_no = q.rfq_no and d.supplier_code = q.supplier_code
                and d.quote_no is null
            )
            where s.po_no = :po and s.status <> 'cancelled'
            order by q.no, r.line_no
        """),
        {"po": po["no"], "supplier": po["supplier_code"]},
    )
    references: dict[str, None] = {}
    for row in rows:
        fields = [sheet.get(str(row.line_no), {}) for sheet in (row.sheet_fields or {}).values()]
        numbers = {f["quotation_no"] for f in fields if f.get("quotation_no")}
        dates = {f["quotation_date"] for f in fields if f.get("quotation_date")}
        number = row.quotation_no or (next(iter(numbers)) if len(numbers) == 1 else "")
        quoted_on = row.quotation_date or (next(iter(dates)) if len(dates) == 1 else "")
        if number or quoted_on:
            output = f"Supplier quotation {number}" if number else "Supplier quotation"
            references[output + (f" dated {quoted_on}" if quoted_on else "")] = None
    return list(references)


def order_document(db: Session, po_no: str, *, draft: bool = False) -> bytes:
    """Render the current order using the recorded values and the version's payment offer."""
    po = db.execute(text("select * from po where no = :n"), {"n": po_no}).mappings().first()
    if po is None:
        raise DocumentError(f"{po_no} does not exist")
    order = dict(po)
    supplier = (
        db.execute(text("select * from supplier where code = :c"), {"c": order["supplier_code"]}).mappings().one()
    )
    lines = [
        dict(r)
        for r in db.execute(
            text(
                "select l.*, i.hsn_sac, i.gst_reverse_charge, c.reverse_charge_default, "
                "pr.contract_code as price_contract, pr.version as price_version from po_line l "
                "left join item i on i.code = l.item_code left join item_category c on c.code = i.category_code "
                "left join price_record pr on pr.id = l.price_record_id "
                "where l.po_no = :n and l.status <> 'cancelled' order by l.line_no"
            ),
            {"n": po_no},
        ).mappings()
    ]
    charges = [
        dict(r)
        for r in db.execute(text("select * from po_charge where po_no = :n order by id"), {"n": po_no}).mappings()
    ]
    doc = _OrderPdf(db, po_no)
    version = int(order["version"])
    dated = f"Date: {order['created_at'].astimezone(IST):%d %b %Y}"
    if version > 1:
        made = db.execute(
            text("select made_at from po_version where po_no = :n and version = :v"), {"n": po_no, "v": version}
        ).scalar()
        if made is not None:
            dated += f". This version: {made.astimezone(IST):%d %b %Y}"
    doc.title(
        f"{labels.label(db, 'purchase_order').upper()} {po_no}, version {version}"
        + (", DRAFT: not issued" if draft else ""),
        dated,
    )
    supply_state = _parties(db, doc, order, dict(supplier))
    if draft and order["hold_reason"]:
        doc.add(doc.p(f"On hold: {order['hold_reason']}"))
    for quote_ref in _quotation_references(db, order):
        doc.add(doc.p(quote_ref))
    if version > 1:
        _revision(db, doc, po_no, version)
    _line_table(doc, lines, charges)
    _totals(doc, order)
    supplier_state = supplier["state_code"] or (order["supplier_gstin"] or "")[:2]
    if order["reverse_charge"] and supply_state and supplier_state:
        bases = [(ln["taxable"], ln["gst_rate"]) for ln in lines] + [(ch["amount"], ch["gst_rate"]) for ch in charges]
        buyer_gst = sum(
            (
                line_amounts(1, base, rate, supplier_state, supply_state, reverse_charge=True).buyer_gst
                for base, rate in bases
            ),
            Decimal("0.00"),
        )
        doc.add(doc.p(f"GST payable by the buyer under reverse charge: {_rs(buyer_gst)}"))
    _commercial_terms(db, doc, order, dict(supplier), lines)
    _approval(db, doc, order, draft=draft)
    return doc.build(f"Purchase order {po['no']}")


def _commercial_terms(
    db: Session, doc: Pdf, po: dict[str, Any], supplier: dict[str, Any], lines: list[dict[str, Any]]
) -> None:
    offer = payment_offer(db, po["no"], po["version"])
    payment = payment_summary(offer)
    doc.add(doc.p(f"Payment terms: {payment}"))
    if offer["msme_agreement"]:
        doc.add(doc.p("Interest is payable on late payment under section 16 of the MSMED Act."))
    if po["delivery_terms"]:
        doc.add(doc.p(f"Delivery terms: {delivery_terms_words(po['delivery_terms'])}"))
    rc = po["reverse_charge"]
    if rc is None:
        rc = reverse_charge_marked(
            supplier["reverse_charge"],
            *(ln[key] for ln in lines for key in ("gst_reverse_charge", "reverse_charge_default")),
        )
    doc.add(doc.p(f"Reverse charge applicable: {'Yes' if rc else 'No'}"))
    if code := supplier["tds_section_default"]:
        ref = db.execute(
            text(
                "select act, new_act_ref from ref_tds_section where section = :s and effective_from <= :d "
                "and (effective_to is null or effective_to >= :d) order by effective_from desc, id desc limit 1"
            ),
            {"s": code, "d": po["created_at"].astimezone(IST).date()},
        ).first()
        section = section_label(code, *ref) if ref else code
        doc.add(doc.p(f"TDS: Deduction may apply under {section}.", doc.small))
    if po["buyer_gstin"]:
        doc.add(doc.p(
            f"Invoice instructions (standard practice): Quote {po['no']} and bill to GSTIN {po['buyer_gstin']}. "
            "Include the IRN and QR code and provide the e-way bill where applicable.", doc.small,
        ))  # fmt: skip
    doc.add(doc.p("Buyer contact: " + ", ".join(_buyer_contact(db, po))))
    doc.add(doc.p("Terms", doc.bold), doc.p(terms_text(db, po, payment=payment.rstrip(".")), doc.small))
    doc.space(4)


def _buyer_contact(db: Session, po: dict[str, Any]) -> list[str]:
    """The order's buyer, or the purchase mailbox that threads replies to this order when no buyer is named."""
    row = db.execute(text("select name, email, phone from org_user where code = :c"), {"c": po["buyer"]}).first()
    contact = [str(x) for x in row or () if x]
    if not row or not row[1]:
        contact = contact or ["Procurement"]
        contact.append(emails.plus_address("po", str(po["no"]), tenant=outbox.tenant_of(db)))
    return contact


def delivery_place(db: Session, code: str) -> tuple[str, str]:
    """A delivery location's name and its address as one line (the code when the location is unknown)."""
    row = db.execute(text("select name, address, city, pincode from location where code = :c"), {"c": code}).first()
    if row is None:
        return code, ""
    return str(row[0] or code), ", ".join(str(x) for x in row[1:] if x)


def supplier_address(db: Session, supplier_code: str, gstin: str | None = None) -> str:
    """The supplier's address as one line: the one registered under the GSTIN on the document first."""
    row = db.execute(
        text(
            "select address, city, pincode from supplier_address where supplier_code = :c "
            "order by (gstin = :g) desc nulls last, id limit 1"
        ),
        {"c": supplier_code, "g": gstin},
    ).first()
    return ", ".join(x for x in row if x) if row else ""
