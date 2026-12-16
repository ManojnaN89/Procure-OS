"""Supplier invoices: taken in, matched against the order and the goods received, blocked or approved for payment.

An invoice is recorded as the supplier sent it. What is wrong with it is not a reason to refuse it but to block it:
the match finds the problem and puts a payment block on the invoice. A copy of an invoice already on file is kept as a
cancelled record that points at the original. A blocked invoice is released only by a person other than the one who
entered it, through a proposal (rule 5); nothing here releases a block by itself.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from p2p.formulas import matching as rules
from p2p.formulas import non_po as non_po_rules
from p2p.formulas import quantities as input_rules
from p2p.formulas.calendar import IST
from p2p.formulas.fy import financial_year
from p2p.formulas.gst import Registration, gst_split
from p2p.formulas.gstin import is_valid_gstin
from p2p.formulas.money import format_inr, format_qty
from p2p.formulas.orders import line_amounts
from p2p.formulas.words import count
from p2p.invoices import tolerances
from p2p.platform import audit, input_policy, numbering, settings
from p2p.platform.sod import Actor, user
from p2p.receiving.kinds import service_lines

CLEAN_MATCH_APPROVER = "clean_match_approver"  # entered_by (default) or rule: who approves a clean three-way match
BOOKED = ("approved", "part_paid", "paid")  # the invoice counts against what was received
REVERSE_WORDS = "Reverse charge on the invoice differs from the order, or GST was charged on a reverse-charge supply"
D = Decimal


class InvoiceError(Exception):
    pass


class InvoiceInputError(InvoiceError):
    """What was typed cannot be an invoice: refused 422, where a state or rule refuses 409."""


@dataclass
class InvLine:
    po_no: str | None
    po_line_no: int | None
    qty: Decimal
    unit_price: Decimal
    discount: Decimal = D(0)
    taxable: Decimal | None = None  # what the invoice says; worked out from quantity and price when not given
    gst_rate: Decimal | None = None
    cgst: Decimal | None = None
    sgst: Decimal | None = None
    igst: Decimal | None = None
    description: str | None = None
    hsn_sac: str | None = None
    uom: str | None = None


@dataclass
class InvCharge:
    type: str
    amount: Decimal
    gst_rate: Decimal = D(0)
    sac: str | None = None


@dataclass
class InvoiceIn:
    supplier_code: str
    supplier_invoice_no: str
    invoice_date: date
    lines: list[InvLine]
    charges: list[InvCharge] = field(default_factory=list)
    type: str = "invoice"
    supplier_gstin: str | None = None
    buyer_gstin: str | None = None
    place_of_supply: str | None = None
    irn: str | None = None
    ack_no: str | None = None
    ack_date: date | None = None
    eway_bill_no: str | None = None
    reverse_charge: bool | None = None  # None: not said on the document; the order's is taken
    channel: str = "manual"
    received_at: datetime | None = None
    taxable: Decimal | None = None
    cgst: Decimal | None = None
    sgst: Decimal | None = None
    igst: Decimal | None = None
    cess: Decimal = D(0)
    round_off: Decimal | None = None
    total: Decimal | None = None
    ref_invoice_no: str | None = None
    document_ref: str | None = None
    kind: str = "po"  # po or non_po (a bill without a purchase order)
    category_code: str | None = None
    cost_centre_code: str | None = None
    gl_code: str | None = None
    documents: list[dict[str, Any]] = field(default_factory=list)  # {"id": int, "kind": "copy"|"supporting"}
    not_duplicate_reason: str | None = None
    no: str | None = (
        None  # an invoice of the old system loaded at cutover keeps its number; else the platform numbers it
    )
    issuer: str | None = None  # who wrote a debit note: company (ours, the default) or supplier (raises what we owe)


@dataclass
class Entered:
    no: str
    status: str  # approved, blocked, cancelled (a duplicate), awaiting_authorisation
    result: str | None  # matched, within_tolerance, blocked
    reasons: list[str] = field(default_factory=list)
    duplicate_of: str | None = None
    kind: str = "po"
    authoriser: str | None = None


def _tolerances(db: Session, inv: Any) -> tolerances.ToleranceSet:
    """The version the invoice is judged under: the one it was first matched under (a re-match gives the same result),
    else the version in force on the day it was received."""
    if inv["tolerance_version"] is not None:
        return tolerances.of_version(db, int(inv["tolerance_version"]))
    return tolerances.in_force(db, inv["received_on"])


def _po_line(db: Session, supplier: str, po_no: str, line_no: int) -> dict[str, Any]:
    row = (
        db.execute(
            text(
                "select l.*, po.supplier_code, po.status as po_status, po.buyer_gstin, po.ship_to_location, "
                "po.reverse_charge as order_reverse_charge, i.category_code, i.base_uom, i.attributes "
                "from po_line l join po on po.no = l.po_no left join item i on i.code = l.item_code "
                "where l.po_no = :p and l.line_no = :l"
            ),
            {"p": po_no, "l": line_no},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise InvoiceError(f"{po_no} line {line_no} does not exist")
    if row["supplier_code"] != supplier:
        raise InvoiceError(f"{po_no} is an order of {row['supplier_code']}, not of {supplier}")
    if row["po_status"] in ("draft", "submitted", "cancelled"):
        raise InvoiceError(f"{po_no} is {row['po_status']}: nothing can be invoiced against it")
    return dict(row)


def _supplier_state(sup: Mapping[str, Any], gstin: str | None = None) -> str | None:
    """The state the supply is from: the GSTIN on the invoice (a branch may be in another state; it is checked against
    the supplier's registrations), else the supplier master."""
    if gstin:
        return str(gstin)[:2]
    return sup["state_code"] or (str(sup["gstin"])[:2] if sup["gstin"] else None)


def _charge_tax(
    amount: Decimal, rate: Decimal, state: str | None, place: str | None, registration: Registration
) -> rules.TaxParts:
    """The tax heads of a charge, worked out from its rate and the two states (none when a state is unknown)."""
    if not (state and place):
        return rules.TaxParts()
    calc = line_amounts(1, amount, rate, state, place, registration)
    return rules.TaxParts(calc.cgst, calc.sgst, calc.igst)


def _state_names(db: Session) -> dict[str, str]:
    return {str(r[0]): str(r[1]) for r in db.execute(text("select code, name from ref_gst_state"))}


def _bill(db: Session, data: InvoiceIn, sup: dict[str, Any], received_on: date) -> dict[str, Any]:
    """Check a bill without an order against its rule (10.1) and say where it is charged. Raises before anything is
    written; the total is checked again after the amounts are worked out."""
    category = data.category_code
    if not category:
        raise InvoiceInputError("a bill without an order needs the category it is for")
    from p2p.invoices import non_po as bill_service  # noqa: PLC0415 - the bill's service builds on this module

    rule = bill_service.rule_in_force(db, category, received_on)
    cc = (
        db.execute(
            text(
                "select c.*, l.gstin as location_gstin, d.head_user from cost_centre c "
                "left join location l on l.code = c.location_code left join department d on d.code = c.department_code "
                "where c.code = :c"
            ),
            {"c": data.cost_centre_code},
        )
        .mappings()
        .first()
    )
    gl_code = data.gl_code or (rule.gl_code if rule else None)
    gl = (
        db.execute(
            text("select code, type, is_capex, is_tax_account from gl_account where code::text = cast(:c as text)"),
            {"c": gl_code},
        ).first()
        if gl_code and str(gl_code).isdigit()
        else None
    )
    approved = bool(
        db.execute(
            text("select 1 from supplier_category where supplier_code = :s and category_code = :c"),
            {"s": data.supplier_code, "c": category},
        ).first()
    )
    gl_ok = gl is not None and str(gl[1]) == "expense" and not gl[2] and not gl[3]
    problems = non_po_rules.rule_problems(
        rule=rule,
        category_name=(str(rule.category_name) if rule else None),
        total=D("0"),
        supplier_name=str(sup["legal_name"]),
        supplier_status=str(sup["status"]),
        supplier_approved=approved,
        cost_centre_ok=cc is not None and cc["active"] in (True, "true"),
        gl_code=gl_code,
        gl_ok=gl_ok,
        has_copy=any(d.get("kind") == "copy" for d in data.documents),
        has_supporting=any(d.get("kind") == "supporting" for d in data.documents),
    )
    if problems:
        first = problems[0]
        raise (InvoiceInputError(first.message) if first.status == 422 else InvoiceError(first.message))
    _validate_documents(db, data.documents)
    if cc is None:
        raise InvoiceError("a bill without an order needs an active cost centre")
    return {
        "rule": rule,
        "cc": dict(cc),
        "gl_code": gl_code,
        "problems": problems,
        "location_gstin": cc["location_gstin"],
    }


def _validate_documents(db: Session, documents: list[dict[str, Any]], *, order_enterer: int | None = None) -> None:
    if not documents:
        return
    ids = [int(d["id"]) for d in documents if d.get("id") is not None]
    found = (
        {
            int(r[0])
            for r in db.execute(
                text(
                    "select id from document where id = any(:i) and (cast(:u as integer) is null "
                    "or doc_type in ('invoice_document', 'invoice_evidence') "
                    "or (doc_type = 'attachment' and uploaded_by = :u))"
                ),
                {"i": ids, "u": order_enterer},
            )
        }
        if ids
        else set()
    )
    if found != set(ids) or len(ids) != len(documents):
        if order_enterer is None:
            raise InvoiceInputError("one of the documents attached to the bill is not on file")
        raise InvoiceInputError("one of the documents attached to the invoice is not available")
    for d in documents:
        if d.get("kind") not in ("copy", "supporting"):
            raise InvoiceInputError("a document is attached as the copy or as a supporting document")


def _check_bill_line_rate(ln: InvLine, rate: Decimal) -> None:
    if rate not in non_po_rules.GST_SLABS:
        raise InvoiceInputError(f"{rate}% is not a GST rate: use one of 0, 0.25, 3, 5, 12, 18 or 28")


def _live(db: Session, supplier: str, fy: str, type_: str, key: str) -> str | None:
    return db.execute(
        text(
            "select no from invoice where supplier_code = :s and fy = :f and dedupe_key = :k and type = :t "
            "and status <> 'cancelled' order by created_at, no limit 1"
        ),
        {"s": supplier, "f": fy, "k": key, "t": type_},
    ).scalar()


def _twin_irn(db: Session, irn: str | None, excluding: str) -> tuple[str, str, date, Decimal] | None:
    if not irn:
        return None
    row = db.execute(
        text(
            "select no, supplier_invoice_no, invoice_date, total from invoice where upper(irn) = upper(:i) "
            "and status <> 'cancelled' and no <> :x order by created_at limit 1"
        ),
        {"i": irn, "x": excluding},
    ).first()
    return (str(row[0]), str(row[1]), row[2], D(row[3])) if row else None


def referred_invoice(db: Session, supplier: str, written: str) -> str:
    """Our number of the invoice a note refers to, given our number or the number the supplier printed on it (when exactly
    one live invoice of the supplier has that number)."""
    ours = db.execute(
        text("select no from invoice where no = :n and supplier_code = :s and type = 'invoice'"),
        {"n": written, "s": supplier},
    ).scalar()
    if ours:
        return str(ours)
    printed = [
        str(r[0])
        for r in db.execute(
            text(
                "select no from invoice where supplier_code = :s and dedupe_key = :k and type = 'invoice' "
                "and status <> 'cancelled' order by no"
            ),
            {"s": supplier, "k": rules.normalize_invoice_no(written)},
        )
    ]
    if len(printed) == 1:
        return printed[0]
    if printed:
        raise InvoiceError(
            f"{written} is the number of {len(printed)} invoices of {supplier} ({', '.join(printed)}): "
            "give our number of the one meant"
        )
    raise InvoiceError(
        f"{written} is not an invoice of {supplier}: give our invoice number, or the number the supplier printed on it"
    )


def twin_of(
    db: Session, supplier: str, fy: str, type_: str, key: str, irn: str | None
) -> tuple[str | None, tuple[str, str, date, Decimal] | None]:
    """A document already on file with the same number (in this supplier's year) or, failing that, the same IRN."""
    twin = _live(db, supplier, fy, type_, key)
    return twin, (_twin_irn(db, irn, "") if not twin else None)


def copy_words(no: str, reason: str) -> str:
    return (
        f"The same invoice number is already on file as {no}"
        if reason == "number"
        else f"The same IRN is already on file as {no}"
    )


def gstin_words(gstin: str | None) -> str | None:
    return f"{gstin} is not a valid GSTIN" if gstin and not is_valid_gstin(gstin) else None


def buyer_gstin_words(db: Session, gstin: str | None, po_nos: Iterable[str]) -> str | None:
    """What is wrong with the GSTIN an invoice is addressed to: its format, or another registration than the one the
    orders were placed with (the match blocks that invoice)."""
    if words := gstin_words(gstin):
        return words
    placed = sorted(
        {
            str(r[0])
            for r in db.execute(
                text("select buyer_gstin from po where no = any(:p) and buyer_gstin is not null"), {"p": list(po_nos)}
            )
        }
    )
    if gstin and placed and gstin.upper() not in {g.upper() for g in placed}:
        return f"The invoice is addressed to {gstin.upper()}, but the order was placed with {' and '.join(placed)}"
    return None


def enter_invoice(
    db: Session, data: InvoiceIn, user_id: int, *, as_of: date | None = None, commit: bool = True
) -> Entered:
    """Record an invoice or credit note, then match it. Returns where it stands. Without `commit` the caller commits
    (the cutover import writes all its documents in one transaction)."""
    found = db.execute(text("select * from supplier where code = :c"), {"c": data.supplier_code}).mappings().first()
    if found is None:
        raise InvoiceError(f"supplier {data.supplier_code} does not exist")
    sup = dict(found)
    if data.type not in ("invoice", "credit_note", "debit_note"):
        raise InvoiceError("the type must be invoice, credit_note or debit_note")
    if data.kind not in ("po", "non_po"):
        raise InvoiceInputError("the kind must be po or non_po")
    issuer = data.issuer or ("company" if data.type == "debit_note" else "supplier")
    if issuer not in ("company", "supplier") or (issuer == "company" and data.type != "debit_note"):
        raise InvoiceInputError("only a debit note may be ours; everything else comes from the supplier")
    if not data.supplier_invoice_no.strip():
        raise InvoiceError("the supplier's invoice number is needed")
    # A recovery note can be unlinked, but a supplied reference must name the supplier's invoice, not another note.
    if data.type != "invoice" and data.ref_invoice_no:
        data.ref_invoice_no = referred_invoice(db, data.supplier_code, data.ref_invoice_no)
    if not data.lines:
        if data.type == "invoice":
            raise InvoiceError("an invoice needs at least one line")
        if data.taxable is None:
            raise InvoiceInputError("a note without lines needs its taxable value")
        note_amounts = [data.taxable, data.cgst or D(0), data.sgst or D(0), data.igst or D(0)]
        if data.total is not None:
            note_amounts.append(data.total)
        if min(note_amounts) < 0:
            raise InvoiceInputError("a note's amounts cannot be negative")
    bill = data.kind == "non_po" and data.type == "invoice"  # a note is never a bill without an order
    for ln in data.lines:
        try:
            input_rules.number(ln.qty, "Quantity")
            input_rules.number(ln.unit_price, "Unit price")
            input_rules.number(ln.discount, "Discount")
            if ln.gst_rate is not None:
                input_rules.number(ln.gst_rate, "GST rate", places=2, maximum=D(100))
                if ln.gst_rate < 0:
                    raise ValueError("GST rate must be between 0% and 100%.")
        except ValueError as exc:
            raise InvoiceInputError(str(exc)) from None
        if ln.qty <= 0 or ln.unit_price < 0 or ln.discount < 0:
            where = f"{ln.po_no} line {ln.po_line_no}" if ln.po_no else "a bill line"
            raise InvoiceError(f"{where}: the quantity must be more than zero and the price not negative")
        if bill and (ln.po_no or ln.po_line_no):
            raise InvoiceInputError("a line of a bill cannot name an order line: a bill is all one kind")
        if data.type == "invoice" and not bill and (not ln.po_no or ln.po_line_no is None):
            raise InvoiceInputError("an invoice line needs its order number and line number")
    received_at = data.received_at or datetime.now(UTC)
    received_on = as_of or received_at.astimezone(IST).date()
    policy = input_policy.load(db)
    if data.channel != "cutover" or data.no is None or data.invoice_date > received_on:
        try:
            policy.invoice_date(data.invoice_date, received_on)
        except ValueError as exc:
            raise InvoiceInputError(str(exc)) from None
    context = _bill(db, data, sup, received_on) if bill else None
    if not bill:
        _validate_documents(db, data.documents, order_enterer=user_id)
    po_lines: list[dict[str, Any] | None] = (
        []
        if bill
        else [
            _po_line(db, data.supplier_code, str(ln.po_no or ""), int(ln.po_line_no or 0)) if ln.po_no else None
            for ln in data.lines
        ]
    )
    order_buyer = next((str(p["buyer_gstin"]) for p in po_lines if p and p["buyer_gstin"]), None)
    reverse_charge = (
        data.reverse_charge
        if data.reverse_charge is not None
        else any(bool(p["order_reverse_charge"]) for p in po_lines if p)
    )
    if words := gstin_words(data.supplier_gstin):
        raise InvoiceInputError(words)
    supplier_gstin = (data.supplier_gstin or sup["gstin"]) if (bill or data.type != "invoice") else data.supplier_gstin
    if words := gstin_words(str(supplier_gstin) if supplier_gstin else None):
        raise InvoiceInputError(words)
    if words := gstin_words(data.buyer_gstin):
        raise InvoiceInputError(words)

    fy = financial_year(data.invoice_date)
    key = rules.normalize_invoice_no(data.supplier_invoice_no)
    db.execute(
        text("select pg_advisory_xact_lock(hashtext(:k))"),
        {"k": f"invoice|{data.supplier_code}|{fy}|{data.type}|{key}"},
    )
    twin, irn_twin = twin_of(db, data.supplier_code, fy, data.type, key, data.irn)

    buyer = data.buyer_gstin or (context["location_gstin"] if context else order_buyer)
    place = data.place_of_supply or (str(buyer)[:2] if buyer else None)
    registration = Registration(sup["gst_reg_type"] or "regular")
    state = _supplier_state(sup, supplier_gstin)
    amounts = []
    for n, ln in enumerate(data.lines):
        pl = po_lines[n] if po_lines else None
        unit = pl["uom"] if pl is not None else ln.uom
        attrs = pl["attributes"] if pl is not None and unit == pl["base_uom"] else None
        try:
            policy.quantity(ln.qty, unit, f"Line {n + 1} quantity", attributes=attrs)
            policy.line_value(ln.qty * ln.unit_price, f"Line {n + 1} value")
            if ln.taxable is not None:
                policy.line_value(ln.taxable, f"Line {n + 1} taxable value")
        except ValueError as exc:
            raise InvoiceInputError(str(exc)) from None
        rate = ln.gst_rate if ln.gst_rate is not None else (D(pl["gst_rate"]) if pl else D(0))
        if bill:
            _check_bill_line_rate(ln, rate)
        taxable = ln.taxable if ln.taxable is not None else (ln.qty * (ln.unit_price - ln.discount)).quantize(D("0.01"))
        # a line with any tax head given keeps what the invoice charges (a head left out is zero); only a line
        # without tax at all has it worked out from the rate (11.2: the amounts are compared, not recomputed)
        if ln.cgst is None and ln.sgst is None and ln.igst is None:
            if state and place:
                calc = line_amounts(ln.qty, ln.unit_price - ln.discount, rate, state, place, registration)
                tax = (calc.cgst, calc.sgst, calc.igst)
            else:
                tax = (D(0), D(0), D(0))
        else:
            tax = (ln.cgst or D(0), ln.sgst or D(0), ln.igst or D(0))
        amounts.append((rate, taxable, *tax))
    charge_tax = [
        (t.cgst, t.sgst, t.igst)
        for t in (_charge_tax(ch.amount, ch.gst_rate, state, place, registration) for ch in data.charges)
    ]
    taxable_total = sum((a[1] for a in amounts), D(0)) + sum((c.amount for c in data.charges), D(0))
    cgst = (
        data.cgst
        if data.cgst is not None
        else sum((a[2] for a in amounts), D(0)) + sum((c[0] for c in charge_tax), D(0))
    )
    sgst = (
        data.sgst
        if data.sgst is not None
        else sum((a[3] for a in amounts), D(0)) + sum((c[1] for c in charge_tax), D(0))
    )
    igst = (
        data.igst
        if data.igst is not None
        else sum((a[4] for a in amounts), D(0)) + sum((c[2] for c in charge_tax), D(0))
    )
    header_taxable = data.taxable if data.taxable is not None else taxable_total
    raw_total = header_taxable + cgst + sgst + igst + data.cess
    total = data.total if data.total is not None else raw_total.quantize(D("1"))
    # rounding to the rupee is all the rounding there is: a total that is further off than that is a problem to find
    round_off = data.round_off if data.round_off is not None else raw_total.quantize(D("1")) - raw_total
    if data.type == "credit_note" and data.ref_invoice_no and not twin and not irn_twin:
        _check_credit_room(db, data.ref_invoice_no, total)

    if bill and context is not None:
        rule = context["rule"]
        if rule is not None and total > rule.max_value:
            raise InvoiceError(
                f"a {rule.category_name.lower()} bill without an order may be at most "
                f"{non_po_rules.money(rule.max_value)}; this one is {non_po_rules.money(total)}: raise a purchase order"
            )
        earlier = db.execute(
            text(
                "select no, supplier_invoice_no, invoice_date, total from invoice where supplier_code = :s "
                "and category_code = :c and kind = 'non_po' and status <> 'cancelled' and total = :t "
                "and dedupe_key <> :k and abs(invoice_date - :d) <= :w order by invoice_date, no limit 1"
            ),
            {
                "s": data.supplier_code,
                "c": data.category_code,
                "t": total,
                "k": key,
                "d": data.invoice_date,
                "w": int(
                    db.execute(
                        text("select value from org_setting where key = 'non_po_duplicate_window_days'")
                    ).scalar()
                    or 7
                ),
            },
        ).first()
        if earlier is not None and not twin and not irn_twin and not (data.not_duplicate_reason or "").strip():
            raise InvoiceError(
                f"this may be the same bill as {earlier[0]} ({earlier[1]}, {earlier[2]:%d %b %Y}, "
                f"{non_po_rules.money(D(earlier[3]))}): enter it with a reason if it is not"
            )

    no = data.no or numbering.next_number(db, "invoice_booking", received_on)
    copy_of, reason = (twin, "number") if twin else ((irn_twin[0], "irn") if irn_twin else (None, None))
    params = {
        "no": no, "t": data.type, "s": data.supplier_code, "sg": supplier_gstin, "bg": buyer, "pos": place,
        "sin": data.supplier_invoice_no.strip(), "k": key, "d": data.invoice_date, "fy": fy, "irn": data.irn or None,
        "ack": data.ack_no, "ackd": data.ack_date, "ew": data.eway_bill_no, "rc": reverse_charge, "ra": received_at,
        "ro": received_on, "ch": data.channel, "tx": header_taxable, "cg": cgst, "sgs": sgst, "ig": igst, "ce": data.cess,
        "rnd": round_off, "tot": total, "ref": data.ref_invoice_no, "doc": data.document_ref, "by": str(user_id),
        "kind": data.kind, "cat": data.category_code if bill else None,
        "cc": data.cost_centre_code if bill else None, "rule": context["rule"].id if bill and context else None,
        "issuer": issuer,
        "status": "cancelled" if copy_of else "received",
        "block": "duplicate" if copy_of else "none",
        "dupo": copy_of,
        "why": copy_words(copy_of, reason) if copy_of and reason else None,
        "suspect": earlier[0] if bill and not copy_of and earlier is not None else None,
        "ndr": data.not_duplicate_reason if bill and earlier is not None and not copy_of else None,
    }  # fmt: skip
    try:
        with db.begin_nested():
            db.execute(
                text(
                    "insert into invoice (no, type, kind, supplier_code, supplier_gstin, buyer_gstin, place_of_supply, "
                    "supplier_invoice_no, dedupe_key, invoice_date, fy, irn, ack_no, ack_date, eway_bill_no, reverse_charge, "
                    "received_at, received_on, channel, taxable, cgst, sgst, igst, cess, round_off, total, ref_invoice_no, "
                    "document_ref, entered_by, status, payment_block, duplicate_of, block_reason, category_code, "
                    "cost_centre_code, non_po_rule_id, suspect_of, not_duplicate_reason, issuer) values "
                    "(:no, :t, :kind, :s, :sg, :bg, :pos, :sin, :k, :d, :fy, :irn, :ack, :ackd, :ew, :rc, :ra, :ro, :ch, "
                    ":tx, :cg, :sgs, :ig, :ce, :rnd, :tot, :ref, :doc, :by, :status, :block, :dupo, :why, :cat, :cc, :rule, "
                    ":suspect, :ndr, :issuer)"
                ),
                params,
            )
    except IntegrityError:
        live = _live(db, data.supplier_code, fy, data.type, key) or (_twin_irn(db, data.irn, "") or ("another",))[0]
        raise InvoiceError(
            f"{data.supplier_invoice_no} was entered at the same moment as {live}: look at it before entering again"
        ) from None
    for n, (ln, am) in enumerate(zip(data.lines, amounts, strict=True), start=1):
        pl = po_lines[n - 1] if po_lines else None
        db.execute(
            text(
                "insert into invoice_line (invoice_no, line_no, po_no, po_line_no, description, hsn_sac, qty, uom, unit_price, "
                "discount, taxable, gst_rate, cgst, sgst, igst, category_code, cost_centre_code, gl_code, location_code, "
                "free_line) "
                "values (:i, :n, :p, :l, :d, :h, :q, :u, :pr, :di, :tx, :r, :c, :s, :g, :cat, :cc, :gl, :loc, :free)"
            ),
            {
                "i": no, "n": n, "p": ln.po_no, "l": ln.po_line_no,
                "d": ln.description or (pl["description"] if pl else None), "h": ln.hsn_sac,
                "q": ln.qty, "u": ln.uom or (pl["uom"] if pl else None), "pr": ln.unit_price, "di": ln.discount,
                "tx": am[1], "r": am[0], "c": am[2], "s": am[3], "g": am[4],
                "cat": data.category_code if bill else None, "cc": data.cost_centre_code if bill else None,
                "gl": context["gl_code"] if bill and context else None,
                "loc": context["cc"]["location_code"] if bill and context else None,
                "free": bool(data.type != "invoice" and not bill and ln.po_no is None),
            },
        )  # fmt: skip
    for ch in data.charges:
        db.execute(
            text("insert into invoice_charge (invoice_no, type, amount, gst_rate, sac) values (:i, :t, :a, :r, :s)"),
            {"i": no, "t": ch.type, "a": ch.amount, "r": ch.gst_rate, "s": ch.sac},
        )
    actor = user(user_id)
    audit.record(
        db, actor, "invoice.enter", "invoice", no,
        after={
            "supplier": data.supplier_code, "number": data.supplier_invoice_no, "total": total, "type": data.type,
            "channel": data.channel, "kind": data.kind, "category": data.category_code,
            "cost_centre": data.cost_centre_code,
        },
    )  # fmt: skip
    if data.documents:
        for d in data.documents:
            db.execute(
                text(
                    "insert into invoice_document_link (invoice_no, document_id, kind, added_by) "
                    "values (:i, :d, :k, :b) on conflict do nothing"
                ),
                {"i": no, "d": int(d["id"]), "k": str(d["kind"]), "b": str(user_id)},
            )
        audit.record(
            db, actor, "invoice.evidence", "invoice", no,
            after={"documents": [{"id": int(d["id"]), "kind": d["kind"]} for d in data.documents]},
        )  # fmt: skip

    if copy_of:
        audit.record(
            db, actor, "invoice.duplicate", "invoice", no,
            after={"duplicate_of": copy_of, "by": reason},
        )  # fmt: skip
        if commit:
            db.commit()
        return Entered(no, "cancelled", None, ["duplicate"], copy_of, data.kind)
    if bill and earlier is not None and params["suspect"]:
        audit.record(
            db, actor, "invoice.not_duplicate", "invoice", no,
            after={"suspect_of": params["suspect"], "reason": data.not_duplicate_reason},
        )  # fmt: skip
    if data.type != "invoice":
        problem, words = _note_header(
            db, data, sup, buyer, place, cgst, sgst, igst,
            order_buyer, supplier_gstin, ours=issuer == "company",
        )  # fmt: skip
        if problem:
            db.execute(
                text("update invoice set status = 'blocked', payment_block = 'tax', block_reason = :w where no = :n"),
                {"w": words, "n": no},
            )
            audit.record(
                db, actor, "invoice.match", "invoice", no,
                after={"result": "blocked", "reason": problem, "status": "blocked"},
            )  # fmt: skip
            if commit:
                db.commit()
            return Entered(no, "blocked", "blocked", [problem], kind=data.kind)
        # a clean note waits for a second person to approve it (block 12, 12.7.1)
        db.execute(text("update invoice set status = 'received' where no = :n"), {"n": no})
        if commit:
            db.commit()
            from p2p.orders import closure  # noqa: PLC0415 - closure reads invoices

            noted = {ln.po_no for ln in data.lines if ln.po_no}
            if not data.lines or any(ln.po_no is None for ln in data.lines):
                # an unlinked note may correct any of this supplier's settled orders: reopen those it still blocks
                noted |= {
                    str(r[0])
                    for r in db.execute(
                        text("select no from po where supplier_code = :s and status = 'closed'"),
                        {"s": data.supplier_code},
                    )
                }
            closure.recheck(db, sorted(noted), f"{data.type.replace('_', ' ')} {no}", actor)
        return Entered(no, "received", None, kind=data.kind)
    if bill:
        return _match_bill(db, no, actor, commit=commit)
    entered = match_invoice(db, no, actor, commit=commit)
    if commit:
        _route_hold(db, no)
    return entered


def _check_credit_room(db: Session, ref: str, total: Decimal) -> None:
    """A credit note may not be more than is left of its invoice after the credit notes already against it."""
    billed = D(db.execute(text("select total from invoice where no = :n"), {"n": ref}).scalar_one())
    earlier = D(
        db.execute(
            text(
                "select coalesce(sum(total), 0) from invoice where ref_invoice_no = :n and type = 'credit_note' "
                "and status <> 'cancelled'"
            ),
            {"n": ref},
        ).scalar_one()
    )
    room = billed - earlier
    if total > room:
        raise InvoiceError(
            f"the credit note of {format_inr(total)} is more than is left of {ref}: {format_inr(room)} of "
            f"{format_inr(billed)} after earlier credit notes"
        )


def _arithmetic(
    db: Session, inv: Any, sup: Mapping[Any, Any], lines: list[dict[str, Any]], tax_tol: Decimal
) -> rules.Arithmetic:
    """The invoice adds up: lines, charges, the total, and each tax head against the lines' and charges' tax."""
    charges = db.execute(
        text("select amount, gst_rate from invoice_charge where invoice_no = :n order by id"), {"n": inv["no"]}
    ).all()
    state = _supplier_state(sup, inv["supplier_gstin"])
    place = inv["place_of_supply"] or (str(inv["buyer_gstin"])[:2] if inv["buyer_gstin"] else None)
    registration = Registration(sup["gst_reg_type"] or "regular")
    return rules.check_arithmetic(
        [
            rules.LineSums(D(x["qty"]), D(x["unit_price"]), D(x["discount"]), D(x["taxable"]), D(x["cgst"]),
                           D(x["sgst"]), D(x["igst"]))
            for x in lines
        ],
        [D(c[0]) for c in charges],
        D(inv["taxable"]), D(inv["cgst"]) + D(inv["sgst"]) + D(inv["igst"]), D(inv["round_off"]), D(inv["total"]),
        heads=rules.TaxParts(D(inv["cgst"]), D(inv["sgst"]), D(inv["igst"])),
        charge_tax=[_charge_tax(D(c[0]), D(c[1]), state, place, registration) for c in charges],
        tax_tol=tax_tol,
    )  # fmt: skip


def _charge_problems(db: Session, no: str, po_nos: list[str], tol: rules.Tolerance) -> tuple[list[str], Decimal]:
    """The invoice's charges against its orders' charges, less what other booked invoices of those orders charged."""
    billed = [
        rules.Charge(str(r[0]), D(r[1]), D(r[2]))
        for r in db.execute(text("select type, amount, gst_rate from invoice_charge where invoice_no = :n"), {"n": no})
    ]
    if not billed:
        return [], D("0.00")
    allowed = [
        rules.Charge(str(r[0]), D(r[1]), D(r[2]))
        for r in db.execute(text("select type, amount, gst_rate from po_charge where po_no = any(:p)"), {"p": po_nos})
    ]
    taken = db.execute(
        text(
            "select c.type, c.amount, c.gst_rate from invoice_charge c join invoice i on i.no = c.invoice_no "
            "where i.no <> :n and i.type = 'invoice' and i.status = any(:st) and exists (select 1 from invoice_line l "
            "where l.invoice_no = i.no and l.po_no = any(:p))"
        ),
        {"n": no, "st": list(BOOKED), "p": po_nos},
    ).all()
    allowed += [rules.Charge(str(r[0]), -D(r[1]), D(r[2])) for r in taken]
    return rules.judge_charges(billed, allowed, tol)


def _dated_before_order(db: Session, inv: Any, po_nos: list[str]) -> list[str]:
    """The orders the invoice is dated before. An order made after the goods came without one (receipt without an
    order) is dated after its supply by design; an old system's invoice at cutover keeps its own dates."""
    if inv["channel"] == "cutover":
        return []
    out: list[str] = []
    for po_no, created in db.execute(
        text(
            "select no, created_at from po where no = any(:p) and not exists "
            "(select 1 from unordered_receipt u where u.po_no = po.no) order by no"
        ),
        {"p": po_nos},
    ):
        # an order is never dated after the day the invoice was taken in against it (a back-dated booking)
        dated = min(created.astimezone(IST).date(), inv["received_on"])
        if inv["invoice_date"] < dated:
            out.append(f"The invoice is dated {inv['invoice_date']:%d %b %Y}, before {po_no} of {dated:%d %b %Y}")
    return out


def _note_words(problem: str | None) -> str | None:
    return {
        rules.TAX: "A supplier under the composition scheme or without GST registration cannot charge GST",
        rules.IRN: "The supplier must issue an e-invoice and this one carries no IRN",
        rules.GSTIN: "The GSTIN on the note does not match the supplier master or our registration",
        rules.GSTIN_MISSING: "GSTIN missing",
        rules.REVERSE: REVERSE_WORDS,
    }.get(problem or "", problem)


def _note_header(
    db: Session,
    data: InvoiceIn,
    sup: dict[str, Any],
    buyer: str | None,
    place: str | None,
    cgst: Decimal,
    sgst: Decimal,
    igst: Decimal,
    order_buyer: str | None = None,
    supplier_gstin: str | None = None,
    *,
    ours: bool = False,
) -> tuple[str | None, str | None]:
    """The header checks of a credit or debit note (10.7.5): composition, GSTINs and the tax head."""
    valid = {
        g
        for (g,) in db.execute(
            text("select gstin from supplier_address where supplier_code = :c and gstin is not null"),
            {"c": data.supplier_code},
        )
    } | {g for g in (sup["gstin"],) if g}
    header = rules.Header(
        sup["gst_reg_type"], sup["e_invoice_applicable"] in (True, "true"), data.type, data.irn,
        cgst + sgst + igst, supplier_gstin, frozenset(valid), buyer, order_buyer,
        _supplier_state(sup, supplier_gstin), place, cgst, sgst, igst, our_note=ours,
    )  # fmt: skip
    problem = rules.header_problem(header)
    if problem == rules.TAX_HEAD:
        return problem, rules.header_words(header, _state_names(db))
    return problem, _note_words(problem)


def _match_bill(db: Session, no: str, actor: Actor, *, commit: bool = True) -> Entered:
    """The header and arithmetic checks of a bill without an order; a clean one goes to its authoriser."""
    inv = db.execute(text("select * from invoice where no = :n for update"), {"n": no}).mappings().one()
    sup = db.execute(text("select * from supplier where code = :c"), {"c": inv["supplier_code"]}).mappings().one()
    lines = [
        dict(r)
        for r in db.execute(
            text("select * from invoice_line where invoice_no = :n order by line_no"), {"n": no}
        ).mappings()
    ]
    valid = {
        g
        for (g,) in db.execute(
            text("select gstin from supplier_address where supplier_code = :c and gstin is not null"),
            {"c": inv["supplier_code"]},
        )
    } | {g for g in (sup["gstin"],) if g}
    cc_gstin = db.execute(
        text("select l.gstin from cost_centre c join location l on l.code = c.location_code where c.code = :c"),
        {"c": inv["cost_centre_code"]},
    ).scalar()
    tax = D(inv["cgst"]) + D(inv["sgst"]) + D(inv["igst"])
    header = rules.Header(
        sup["gst_reg_type"], sup["e_invoice_applicable"] in (True, "true"), inv["type"], inv["irn"], tax,
        inv["supplier_gstin"], frozenset(valid), inv["buyer_gstin"], cc_gstin,
        _supplier_state(dict(sup), inv["supplier_gstin"]), inv["place_of_supply"], D(inv["cgst"]), D(inv["sgst"]),
        D(inv["igst"]),
    )  # fmt: skip
    problem = rules.header_problem(header)
    arithmetic = _arithmetic(db, inv, sup, lines, rules.TAX_LINE_ABS_DEFAULT)
    reason = problem or (rules.ARITH if arithmetic.problems else None)
    if reason:
        words = (
            rules.header_words(header, _state_names(db))
            if reason == rules.TAX_HEAD
            else _explain(reason, [], [], [], arithmetic.problems, problem)  # a bill has no order lines to compare
        )
        db.execute(
            text("update invoice set status = 'blocked', payment_block = :k, block_reason = :w where no = :n"),
            {"k": rules.BLOCK_KIND.get(reason, "tax"), "w": words, "n": no},
        )
        audit.record(
            db, actor, "invoice.match", "invoice", no,
            after={"result": "blocked", "reason": reason, "status": "blocked", "detail": words},
        )  # fmt: skip
        if commit:
            db.commit()
        return Entered(no, "blocked", "blocked", [reason], kind="non_po")
    db.execute(
        text(
            "update invoice set status = 'awaiting_authorisation', payment_block = 'none', block_reason = null where no = :n"
        ),
        {"n": no},
    )
    audit.record(
        db, actor, "invoice.match", "invoice", no,
        after={"result": "matched", "reason": None, "status": "awaiting_authorisation"},
    )  # fmt: skip
    from p2p.invoices import non_po  # noqa: PLC0415 - the bill's own service builds on this module

    db.commit()
    authoriser = non_po.to_authorise(db, tenant_of(db), no)
    return Entered(no, "awaiting_authorisation", "matched", kind="non_po", authoriser=authoriser)


def _route_hold(db: Session, no: str) -> None:
    """After a committed match: the held invoice goes to whoever can fix it, or its task closes."""
    from p2p.invoices import hold_tasks  # noqa: PLC0415 - the routing reads what the match found

    hold_tasks.after_match(db, tenant_of(db), no)


def tenant_of(db: Session) -> str:
    from p2p.platform import tenants  # noqa: PLC0415 - only the bill's emails need the tenant

    slug = db.info.get("slug")
    return str(slug) if slug else (tenants.slug_of(str(db.get_bind().engine.url.database or "")) or "")


def lock_lines(db: Session, keys: Iterable[tuple[str, int]]) -> None:
    """Lock the order lines a match, a release or a booking touches, one po at a time and in line order (OP-8).

    Every service that changes what may be invoiced takes the same locks, so two matches, a match and a receipt, or
    a match and a release on one line run one after the other.
    """
    by_po: dict[str, set[int]] = {}
    for po_no, line_no in keys:
        by_po.setdefault(po_no, set()).add(line_no)
    for po_no in sorted(by_po):
        db.execute(
            text("select 1 from po_line where po_no = :p and line_no = any(:ls) order by line_no for update"),
            {"p": po_no, "ls": sorted(by_po[po_no])},
        )


def _available(db: Session, po_no: str, line_no: int, received: Decimal, excluding: str) -> Decimal:
    """What may still be invoiced on an order line: accepted at receipt, less what other booked invoices already took."""
    taken = db.execute(
        text(
            "select coalesce(sum(l.qty), 0) from invoice_line l join invoice i on i.no = l.invoice_no "
            "where l.po_no = :p and l.po_line_no = :l and i.no <> :x and i.type = 'invoice' and i.status = any(:st)"
        ),
        {"p": po_no, "l": line_no, "x": excluding, "st": list(BOOKED)},
    ).scalar_one()
    return received - Decimal(taken)


def expected_gst(
    *,
    order_rate: Decimal,
    taxable: Decimal,
    registration: str | None,
    supplier_state: str | None,
    place_state: str | None,
    reverse_charge: bool,
) -> rules.TaxParts:
    """The tax the order expects on a line, from its rate and the two states (the invoice's taxable value)."""
    if not supplier_state or not place_state:
        return rules.TaxParts()
    split = gst_split(
        taxable, order_rate, supplier_state, place_state, Registration(registration or "regular"),
        reverse_charge=reverse_charge,
    )  # fmt: skip
    return rules.TaxParts(split.cgst, split.sgst, split.igst)


def _line_state(inv: Any, sup: Mapping[Any, Any], order_supplier_gstin: str | None) -> str | None:
    """The state a line is supplied from: the invoice's GSTIN, else the supplier master, else the order's GSTIN."""
    return _supplier_state(sup, inv["supplier_gstin"]) or (
        str(order_supplier_gstin)[:2] if order_supplier_gstin else None
    )


def _line_gst(
    ln: Mapping[Any, Any], inv: Any, sup: Mapping[Any, Any], tol: rules.Tolerance
) -> tuple[list[str], rules.TaxParts]:
    """The order's expected tax for one invoice line, and what is wrong with the line's rate and tax. Reverse charge
    is the order's, not what the invoice says."""
    order_rate = Decimal(ln["order_gst_rate"] or 0)
    taxable = Decimal(ln["taxable"])
    reverse = bool(ln["order_reverse_charge"])
    place = str(inv["place_of_supply"] or ln["order_buyer_gstin"] or "")[:2] or None
    expected = expected_gst(
        order_rate=order_rate, taxable=taxable, registration=sup["gst_reg_type"],
        supplier_state=_line_state(inv, sup, ln["order_supplier_gstin"]), place_state=place, reverse_charge=reverse,
    )  # fmt: skip
    charged = rules.TaxParts(Decimal(ln["cgst"]), Decimal(ln["sgst"]), Decimal(ln["igst"]))
    messages = rules.judge_gst(
        order_rate, Decimal(ln["gst_rate"]), expected, charged, tol.tax_line_abs, compare_amounts=not reverse,
    )  # fmt: skip
    return [f"line {ln['line_no']}: {m}" for m in messages], expected


def gst_view(db: Session, inv: Any, ln: dict[str, Any]) -> dict[str, Any]:
    """The GST comparison the invoice screen shows for a line: the two rates and the expected and charged tax."""
    sup = (
        db.execute(text("select gst_reg_type, state_code from supplier where code = :c"), {"c": inv["supplier_code"]})
        .mappings()
        .one()
    )
    po = (
        db.execute(text("select supplier_gstin, buyer_gstin, reverse_charge from po where no = :p"), {"p": ln["po_no"]})
        .mappings()
        .one()
    )
    order_rate = Decimal(ln["order_gst_rate"] or 0)
    place = str(inv["place_of_supply"] or po["buyer_gstin"] or "")[:2] or None
    expected = expected_gst(
        order_rate=order_rate, taxable=Decimal(ln["taxable"]), registration=sup["gst_reg_type"],
        supplier_state=_line_state(inv, sup, po["supplier_gstin"]), place_state=place,
        reverse_charge=bool(po["reverse_charge"]),
    )  # fmt: skip
    return {
        "order_rate": str(order_rate),
        "invoice_rate": str(Decimal(ln["gst_rate"])),
        "expected_total": str(expected.cgst + expected.sgst + expected.igst),
        "charged_total": str(Decimal(ln["cgst"]) + Decimal(ln["sgst"]) + Decimal(ln["igst"])),
        "expected": {"cgst": str(expected.cgst), "sgst": str(expected.sgst), "igst": str(expected.igst)},
        "charged": {
            "cgst": str(Decimal(ln["cgst"])),
            "sgst": str(Decimal(ln["sgst"])),
            "igst": str(Decimal(ln["igst"])),
        },
    }


def credit_pool(db: Session, no: str) -> tuple[dict[tuple[str, int], Decimal], list[str]]:
    """The credit an invoice's approved credit notes give, per order line (their lines' taxable
    value), and the notes. Only a note that names this invoice, a second person approved and no payment has used yet
    counts; a note with no lines names no order line and is not counted."""
    rows = db.execute(
        text(
            "select l.po_no, l.po_line_no, sum(l.taxable) as taxable, array_agg(distinct n.no order by n.no) as notes "
            "from invoice n join invoice_line l on l.invoice_no = n.no "
            "where n.ref_invoice_no = :n and n.type = 'credit_note' and n.status = 'approved' and n.offset_used = 0 "
            "group by l.po_no, l.po_line_no"
        ),
        {"n": no},
    ).all()
    return {(r[0], r[1]): Decimal(r[2]) for r in rows}, sorted({str(n) for r in rows for n in r[3]})


def match_invoice(
    db: Session,
    no: str,
    actor: Actor,
    *,
    commit: bool = True,
    reason: str | None = None,
) -> Entered:
    """Compare the invoice with the order and the goods received; block it or approve it for payment.

    The invoice row is locked first, then its order lines in `(po_no, line_no)` order, and only then is what may still
    be invoiced worked out, so nothing can over-invoice a line by running at the same time.
    """
    inv = db.execute(text("select * from invoice where no = :n for update"), {"n": no}).mappings().one()
    lock_lines(
        db,
        [
            (r[0], r[1])
            for r in db.execute(text("select po_no, po_line_no from invoice_line where invoice_no = :n"), {"n": no})
        ],
    )
    sup = db.execute(text("select * from supplier where code = :c"), {"c": inv["supplier_code"]}).mappings().one()
    lines = [
        dict(r)
        for r in db.execute(
            text(
                "select l.*, pl.unit_price as order_price, pl.received_qty, pl.item_code, pl.gst_rate as order_gst_rate, "
                "i.category_code, po.supplier_gstin as order_supplier_gstin, po.buyer_gstin as order_buyer_gstin, "
                "po.reverse_charge as order_reverse_charge "
                "from invoice_line l join po_line pl on pl.po_no = l.po_no and pl.line_no = l.po_line_no "
                "join po on po.no = l.po_no left join item i on i.code = pl.item_code "
                "where l.invoice_no = :n order by l.line_no"
            ),
            {"n": no},
        ).mappings()
    ]
    order = (
        db.execute(text("select buyer_gstin, supplier_gstin from po where no = :p"), {"p": lines[0]["po_no"]}).first()
        if lines
        else None
    )
    buyer_on_order = order[0] if order else None
    valid_gstins = {
        g
        for (g,) in db.execute(
            text("select gstin from supplier_address where supplier_code = :c and gstin is not null"),
            {"c": inv["supplier_code"]},
        )
    } | {g for g in (sup["gstin"], order[1] if order else None) if g}
    tax = Decimal(inv["cgst"]) + Decimal(inv["sgst"]) + Decimal(inv["igst"])
    header = rules.Header(
        sup["gst_reg_type"], sup["e_invoice_applicable"] in (True, "true"), inv["type"], inv["irn"], tax,
        inv["supplier_gstin"], frozenset(valid_gstins), inv["buyer_gstin"], buyer_on_order,
        _supplier_state(dict(sup), inv["supplier_gstin"]), (str(inv["buyer_gstin"])[:2] if inv["buyer_gstin"] else None),
        Decimal(inv["cgst"]), Decimal(inv["sgst"]), Decimal(inv["igst"]),
        order_reverse_charge=any(bool(ln["order_reverse_charge"]) for ln in lines) if lines else None,
        invoice_reverse_charge=bool(inv["reverse_charge"]),
    )  # fmt: skip
    tol_set = _tolerances(db, inv)
    tol_rows = tol_set.rows
    problem = rules.header_problem(header)
    verdicts: list[rules.LineVerdict] = []
    gst_details: list[str | None] = []
    running: dict[tuple[str, int], Decimal] = {}
    credit_left, credit_notes = credit_pool(db, no)
    for_quantity = D(0)  # credit that paid back billed goods not accepted, kept in the match's audit row
    services = {po_no: service_lines(db, po_no) for po_no in {ln["po_no"] for ln in lines}}
    for ln in lines:
        key = (ln["po_no"], ln["po_line_no"])
        available = _available(db, ln["po_no"], ln["po_line_no"], Decimal(ln["received_qty"]), no) - running.get(
            key, D(0)
        )
        tol = rules.tolerance_for(tol_rows, ln["category_code"])
        price, qty = Decimal(ln["unit_price"]) - Decimal(ln["discount"]), Decimal(ln["qty"])
        pool = credit_left.get(key, D(0))
        for_price, for_qty = rules.price_credit(pool, price, qty, available)
        verdict = rules.judge_line(
            Decimal(ln["order_price"]),
            price,
            qty,
            available,
            tol,
            service=ln["po_line_no"] in services[ln["po_no"]],
            credit=for_price,
            credited_qty=rules.credited_units(for_qty, price, qty, available),
        )
        credit_left[key] = pool - for_qty - verdict.credit
        for_quantity += for_qty
        # The tax head (IGST against CGST and SGST) is the header check; when it blocks, the amounts are not compared
        # again per line. A composition supplier stays its header reason.
        gst_messages: list[str] = []
        if problem not in (rules.TAX, rules.TAX_HEAD, rules.REVERSE):
            gst_messages, _ = _line_gst(ln, inv, sup, tol)
        if gst_messages:
            verdict = rules.LineVerdict(
                rules.BLOCKED,
                verdict.reason or rules.GST,
                verdict.price_var,
                verdict.qty_var,
                (*verdict.reasons, rules.GST),
                verdict.variance_value,
                verdict.credit,
            )
        verdicts.append(verdict)
        gst_details.append("; ".join(gst_messages) or None)
        running[key] = running.get(key, D(0)) + Decimal(ln["qty"])
    result, reason_code = rules.overall(verdicts)
    if any(d for d in gst_details):
        result, reason_code = rules.BLOCKED, reason_code or rules.GST
    arithmetic = _arithmetic(db, inv, sup, lines, rules.tolerance_for(tol_rows, None).tax_line_abs)
    po_nos = sorted({str(x["po_no"]) for x in lines})
    charge_words, charge_excess = _charge_problems(db, no, po_nos, rules.tolerance_for(tol_rows, None))
    # the invoice as a whole: its charges against the order's, and its date against the order's
    charge_words = ["Charges differ from the order: " + "; ".join(charge_words)] if charge_words else []
    whole = [(rules.PRICE, charge_words, charge_excess), (rules.EARLY, _dated_before_order(db, inv, po_nos), D(0))]
    whole = [w for w in whole if w[1]]
    if problem:
        result, reason_code = rules.BLOCKED, problem
    elif result != rules.BLOCKED and arithmetic.problems:
        result, reason_code = rules.BLOCKED, rules.ARITH
    elif result != rules.BLOCKED and whole:
        result, reason_code = rules.BLOCKED, whole[0][0]

    invoice_reasons: list[str] = [problem] if problem else []
    for v in verdicts:
        for r in v.reasons:
            if r not in invoice_reasons:
                invoice_reasons.append(r)
    if not problem and arithmetic.problems and rules.ARITH not in invoice_reasons:
        invoice_reasons.insert(0, rules.ARITH)
    for code, _, _ in whole:
        if code not in invoice_reasons:
            invoice_reasons.append(code)

    db.execute(text("delete from match_result where invoice_no = :n and resolved_at is null"), {"n": no})
    for ln, v, detail in zip(lines, verdicts, gst_details, strict=True):
        db.execute(
            text(
                "insert into match_result (invoice_no, invoice_line_no, result, reason_codes, reasons, price_var, qty_var, "
                "variance_value, detail, rules, tolerance_version) values (:n, :l, :r, :c, :rs, :p, :q, :vv, :d, 2, :tv)"
            ),
            {
                "n": no,
                "l": ln["line_no"],
                "r": v.result,
                "c": v.reason,
                "rs": list(v.reasons),
                "p": v.price_var,
                "q": v.qty_var,
                "vv": v.variance_value,
                "d": detail,
                "tv": tol_set.version,
            },  # fmt: skip
        )
    if problem or arithmetic.problems:
        detail = problem and f"{problem}: see the invoice and the order" or "; ".join(arithmetic.problems)
        db.execute(
            text(
                "insert into match_result (invoice_no, result, reason_codes, reasons, detail, rules, tolerance_version) "
                "values (:n, 'blocked', :c, :rs, :d, 2, :tv)"
            ),
            {"n": no, "c": problem or rules.ARITH, "rs": [problem or rules.ARITH], "d": detail, "tv": tol_set.version},
        )
    for code, sentences, excess in whole:
        db.execute(
            text(
                "insert into match_result (invoice_no, result, reason_codes, reasons, variance_value, detail, rules, "
                "tolerance_version) values (:n, 'blocked', :c, :rs, :vv, :d, 2, :tv)"
            ),
            {"n": no, "c": code, "rs": [code], "vv": excess, "d": "; ".join(sentences), "tv": tol_set.version},
        )
    if result == rules.BLOCKED:
        kind = "tax" if any(rules.BLOCK_KIND.get(r) == "tax" for r in invoice_reasons) else "match"
        why = (
            rules.header_words(header, _state_names(db))
            if reason_code == rules.TAX_HEAD
            else _explain(
                reason_code,
                lines,
                verdicts,
                gst_details,
                arithmetic.problems,
                problem,
                [w for _, ws, _ in whole for w in ws],
            )
        )
        db.execute(
            text(
                "update invoice set status = 'blocked', payment_block = :k, block_reason = :w, match_rules = 2 "
                "where no = :n"
            ),
            {"k": kind, "w": why, "n": no},
        )
        status = "blocked"
    else:
        # who approved a clean match: the person who entered it (the default), or the match rule itself when the company
        # says so (setting clean_match_approver = rule): then the one finance person who entered it may still pay it
        by_rule = settings.value(db, CLEAN_MATCH_APPROVER, "entered_by") == "rule"
        db.execute(
            text(
                "update invoice set status = 'approved', payment_block = 'none', block_reason = null, match_rules = 2, "
                "approved_by = case when :rule then null else coalesce(entered_by, approved_by) end where no = :n"
            ),
            {"n": no, "rule": by_rule},
        )
        from p2p.invoices import payment  # noqa: PLC0415 - payment builds on this module

        payment.book_invoice(db, no)
        status = "approved"
    db.execute(text("update invoice set tolerance_version = :v where no = :n"), {"v": tol_set.version, "n": no})
    if rules.PRICE in invoice_reasons:
        from p2p.invoices import release  # noqa: PLC0415 - the release builds on this module

        release.record_band(db, actor, no)
    accepted = _within_tolerance(lines, verdicts, tol_set) if status == "approved" else None
    if accepted is not None:  # every automatic acceptance within the tolerance is kept, however small (owner, 3 Dec)
        words, facts = accepted
        audit.record(
            db, actor, "invoice.within_tolerance", "invoice", no,
            after={**facts, "supplier": inv["supplier_code"]}, reason=words, rule_version=tol_set.label,
        )  # fmt: skip
        reason = reason or words
    audit.record(
        db,
        actor,
        "invoice.match",
        "invoice",
        no,
        after={
            "result": result, "reason": reason_code, "reasons": invoice_reasons, "status": status,
            "tolerance_version": tol_set.version, "rules": 2,
            **({"credit_notes": credit_notes, "credit": str(sum((v.credit for v in verdicts), D(0))),
                "credit_for_quantity": str(for_quantity)}
               if any(v.credit for v in verdicts) or for_quantity else {}),
        },
        reason=reason,
        rule_version=f"{tol_set.label}; match rules 2",
    )  # fmt: skip
    _refresh_invoiced(db, [(x["po_no"], x["po_line_no"]) for x in lines])
    if commit:
        db.commit()
    return Entered(no, status, result, invoice_reasons)


def _within_tolerance(
    lines: list[dict[str, Any]], verdicts: list[rules.LineVerdict], tol_set: tolerances.ToleranceSet
) -> tuple[str, dict[str, Any]] | None:
    """A price above the order but within the tolerance is accepted by rule: say so in words with the amount and the
    percentage, and the same figures for the list of such acceptances (owner decision 3 Dec)."""
    within = [(ln, v) for ln, v in zip(lines, verdicts, strict=True) if v.result == rules.WITHIN and v.price_var > 0]
    if not within:
        return None
    base = sum((D(ln["order_price"]) * D(ln["qty"]) for ln, _ in within), D(0))
    extra = sum((v.variance_value for _, v in within), D(0))
    pct = (extra * 100 / base).quantize(D("0.01")) if base > 0 else D(0)
    orders = sorted({str(ln["po_no"]) for ln, _ in within})
    limit_pct, limit_abs = tol_set.value("price_pct"), tol_set.value("price_abs")
    credit = sum((v.credit for _, v in within), D(0))
    words = (
        f"Invoice {format_inr(extra)} above {', '.join(orders)} ({pct.normalize():f}%): within the {limit_pct}% / "
        f"{format_inr(D(limit_abs or 0))} tolerance, accepted automatically ({tol_set.label})."
        + (f" Credit notes of {format_inr(credit)} against it are counted." if credit else "")
    )
    facts = {"po": orders, "amount": str(extra), "pct": f"{pct.normalize():f}", "order_value": str(base),
             "tolerance_version": tol_set.version}  # fmt: skip
    return words, facts


def _explain(
    reason: str | None,
    lines: list[dict[str, Any]],
    verdicts: list[rules.LineVerdict],
    gst_details: list[str | None],
    arithmetic: list[str],
    header: str | None = None,
    whole: list[str] | None = None,
) -> str:
    """One sentence per reason, in the order the match records them."""
    sentences: list[str] = []
    if header:
        if header == rules.TAX:
            sentences.append("A supplier under the composition scheme or without GST registration cannot charge GST")
        elif header == rules.IRN:
            sentences.append("The supplier must issue an e-invoice and this one carries no IRN")
        elif header == rules.GSTIN_MISSING:
            sentences.append("GSTIN missing")
        elif header == rules.GSTIN:
            sentences.append(
                "The GSTIN on the invoice does not match the supplier master or the order's delivery registration"
            )
        elif header == rules.TAX_HEAD:
            sentences.append("The tax heads on the invoice do not match the supply: see the invoice and the order")
        elif header == rules.REVERSE:
            sentences.append(REVERSE_WORDS)
        else:
            sentences.append(str(header))
    price_lines = [(ln["line_no"], v) for ln, v in zip(lines, verdicts, strict=True) if rules.PRICE in v.reasons]
    if price_lines:
        biggest = max(v.price_var for _, v in price_lines)
        sentences.append(
            f"Price above the order price on {count(len(price_lines), 'line')}, by up to {format_inr(biggest)} per unit"
        )
    qty = [(ln["line_no"], v.qty_var) for ln, v in zip(lines, verdicts, strict=True) if rules.QTY in v.reasons]
    if qty:
        sentences.append(
            "Quantity invoiced is more than was received and accepted: "
            + ", ".join(f"line {n} by {format_qty(q)}" for n, q in qty)
        )
    service = [(ln["line_no"], v.qty_var) for ln, v in zip(lines, verdicts, strict=True) if rules.SERVICE in v.reasons]
    if service:
        sentences.append(
            "Service not confirmed: the requester has not confirmed the service invoiced on "
            + ", ".join(f"line {n} ({q} more than confirmed)" for n, q in service)
        )
    gst = [d for d in gst_details if d]
    if gst:
        sentences.append("GST differs from the order: " + "; ".join(gst))
    if arithmetic:
        sentences.extend(arithmetic)
    sentences.extend(whole or [])
    return "; ".join(sentences) or "The invoice does not add up"


def _refresh_invoiced(db: Session, keys: list[tuple[str, int]]) -> None:
    for po_no, line_no in set(keys):
        total = db.execute(
            text(
                "select coalesce(sum(l.qty), 0) from invoice_line l join invoice i on i.no = l.invoice_no "
                "where l.po_no = :p and l.po_line_no = :l and i.type = 'invoice' and i.status = any(:st)"
            ),
            {"p": po_no, "l": line_no, "st": list(BOOKED)},
        ).scalar_one()
        db.execute(
            text("update po_line set invoiced_qty = :q where po_no = :p and line_no = :l"),
            {"q": total, "p": po_no, "l": line_no},
        )


def cancel_invoice(db: Session, no: str, reason: str, user_id: int) -> None:
    """An invoice that will not be paid (the supplier is sending a corrected one, or it was wrong)."""
    if not reason.strip():
        raise InvoiceError("a reason is needed")
    inv = db.execute(text("select status, type, kind from invoice where no = :n for update"), {"n": no}).first()
    if inv is None:
        raise InvoiceError(f"{no} does not exist")
    if inv[0] not in ("blocked", "received", "awaiting_authorisation", "awaiting_approval"):
        raise InvoiceError(f"{no} is {inv[0]}; only an invoice still being worked can be cancelled")
    booked = db.execute(text("select booked_at, advance_used from invoice where no = :n"), {"n": no}).first()
    if booked is not None and booked[0] is not None and D(booked[1]) > 0:
        raise InvoiceError(
            f"{no} had an advance taken off it: ask Finance to put the advance back before cancelling it"
        )
    db.execute(
        text("update invoice set status = 'cancelled', cancel_reason = :r where no = :n"),
        {"r": reason.strip(), "n": no},
    )
    # tax rows worked out when it was booked (a withdrawn approval) go with it; none is tied to a payment yet
    db.execute(
        text(
            "update tds_entry set status = 'cancelled', change_reason = 'invoice cancelled' "
            "where invoice_no = :n and status <> 'cancelled' and payment_no is null"
        ),
        {"n": no},
    )
    if inv[2] == "non_po":
        from p2p.platform import tasks  # noqa: PLC0415 - only a bill has these tasks

        db.execute(
            text(
                "update invoice_approval_step set status = 'cancelled' where invoice_no = :n "
                "and status in ('waiting', 'pending')"
            ),
            {"n": no},
        )
        for kind in ("invoice_authorise", "invoice_approve"):
            tasks.close(db, kind, {"invoice_no": no}, user(user_id), "The bill was cancelled.")
    audit.record(
        db,
        user(user_id),
        "invoice.cancel",
        "invoice",
        no,
        before={"status": inv[0]},
        after={"status": "cancelled"},
        reason=reason,
    )
    db.commit()


def withdraw_approval(db: Session, no: str, reason: str, user_id: int) -> None:
    """An approved invoice that is wrong goes back to review while nothing has been paid on it: it is blocked by hand,
    out of every payment list, until it is matched again, released by a proposal, or cancelled (SAP MR8M)."""
    if not reason.strip():
        raise InvoiceError("a reason is needed")
    inv = db.execute(text("select * from invoice where no = :n for update"), {"n": no}).mappings().first()
    if inv is None:
        raise InvoiceError(f"{no} does not exist")
    if inv["type"] != "invoice" or inv["kind"] != "po":
        raise InvoiceError(f"{no} is not an invoice against an order; only that kind is withdrawn here")
    if inv["status"] != "approved":
        raise InvoiceError(f"{no} is {inv['status']}; only an approved invoice has an approval to withdraw")
    paying = db.execute(
        text(
            "select p.no from payment_allocation a join payment p on p.no = a.payment_no where a.invoice_no = :n "
            "and p.status in ('planned', 'approved', 'in_file', 'recorded', 'settled') limit 1"
        ),
        {"n": no},
    ).scalar()
    if inv["in_run"] is not None or paying is not None:
        raise InvoiceError(f"{no} is in payment {paying or inv['in_run']}: take it out of the run first")
    from p2p.invoices import release  # noqa: PLC0415 - the release builds on this module

    if asked_or_confirmed(db, no, user_id):
        raise InvoiceError(
            "segregation of duties: the person who asked for or confirmed what is invoiced cannot also approve it"
        )
    if release._receipt_person(db, no, user_id):  # noqa: SLF001 - the same test as releasing a block
        raise InvoiceError(
            "segregation of duties: the person who received or inspected the goods cannot also approve it"
        )
    words = f"Approval withdrawn: {reason.strip()}"
    db.execute(
        text(
            "update invoice set status = 'blocked', payment_block = 'manual', block_reason = :w, approved_by = null "
            "where no = :n"
        ),
        {"w": words, "n": no},
    )
    audit.record(
        db, user(user_id), "invoice.withdraw_approval", "invoice", no,
        before={"status": "approved", "approved_by": inv["approved_by"]},
        after={"status": "blocked", "payment_block": "manual"}, reason=reason.strip(),
    )  # fmt: skip
    _refresh_invoiced(
        db,
        [
            (r[0], r[1])
            for r in db.execute(
                text("select po_no, po_line_no from invoice_line where invoice_no = :n and po_no is not null"),
                {"n": no},
            )
        ],
    )
    db.commit()


def request_release(db: Session, no: str, reason: str, user_id: int, *, tenant: str | None = None) -> int:
    """Ask for a blocked invoice to be paid anyway. The release rules live in `invoices/release.py` (block 11)."""
    from p2p.invoices import release  # noqa: PLC0415 - the release builds on this module

    return release.request_release(db, no, reason, user_id, tenant=tenant)


def asked_or_confirmed(db: Session, no: str, user_id: int) -> bool:
    """Whether this login is the requester of a line on the invoice, or confirmed a service on it."""
    from p2p.approvals.workflow import org_code_of  # noqa: PLC0415 - approvals pulls in more than invoices needs

    me = org_code_of(db, user_id)
    if me is None:
        return False
    return bool(
        db.execute(
            text(
                "select 1 from invoice_line il join po_line pl on pl.po_no = il.po_no and pl.line_no = il.po_line_no "
                "left join request r on r.no = pl.request_no where il.invoice_no = :n and (:me in (r.requester, r.on_behalf_of) "
                "or exists (select 1 from service_entry e where e.po_no = il.po_no and e.po_line_no = il.po_line_no "
                "and e.accepted_by = :me)) limit 1"
            ),
            {"n": no, "me": me},
        ).first()
    )


READ_PERMISSIONS = ("invoice.view", "invoice.book", "invoice.match", "invoice.approve")


def can_read(db: Session, user_id: int, no: str | None = None) -> bool:
    """Who may see an invoice (11.10): an invoice permission, a bill's own authoriser and step approvers, or the buyer
    of an order it bills (a price hold is the buyer's to decide, owner 11 Dec)."""
    from p2p.platform import permissions  # noqa: PLC0415 - permissions does not build on invoices

    granted = set(permissions.granted(db, user_id))
    if granted & set(READ_PERMISSIONS):
        return True
    if no is None:
        return False
    from p2p.approvals.workflow import org_code_of  # noqa: PLC0415 - kept local like the import below
    from p2p.invoices import non_po  # noqa: PLC0415 - the bill's own service builds on this module

    me = org_code_of(db, user_id)
    if (
        me
        and db.execute(
            text(
                "select 1 from invoice_line l join po p on p.no = l.po_no where l.invoice_no = :n and p.buyer = :me limit 1"
            ),
            {"n": no, "me": me},
        ).first()
    ):
        return True
    return non_po.reads_bill(db, user_id, no)


def rematch_invoice(db: Session, no: str, user_id: int) -> Entered:
    """Run the match again on a blocked invoice (the goods may have been received, or the order corrected, since).

    It applies the same rules; it does not override them. Only a release by another person pays a blocked invoice.
    """
    inv = db.execute(text("select status, type, kind from invoice where no = :n"), {"n": no}).first()
    if inv is None:
        raise InvoiceError(f"{no} does not exist")
    if inv[1] != "invoice":
        raise InvoiceError(f"{no} is a {str(inv[1]).replace('_', ' ')}; only an invoice is matched")
    if inv[0] != "blocked":
        raise InvoiceError(f"{no} is {inv[0]}; only a blocked invoice is matched again")
    if inv[2] == "non_po":
        return _match_bill(db, no, user(user_id))
    entered = match_invoice(db, no, user(user_id))
    _route_hold(db, no)
    return entered


from p2p.invoices import release as _release  # noqa: E402, F401 - registers the release executor and guard
