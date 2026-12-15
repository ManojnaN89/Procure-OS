"""The three-way match of a supplier invoice against the order and the goods received.

Plain rules on numbers and flags. Money is Decimal throughout. Per line, the invoice price may not be above the order
price by more than both the tolerance percentage and the rupee amount on the line (D-17, DF-12), and the quantity may
not be more than has been accepted at goods receipt and not yet invoiced (plus the quantity tolerance). Within
tolerance an invoice is paid; outside it, it is blocked until a person decides. A service line has no goods receipt:
what the requester confirmed in a service entry stands for it (a two-way match), and a service line invoiced beyond
what was confirmed is blocked as not confirmed. The GST rate and the tax on each line are compared with the order's.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

MATCHED = "matched"
WITHIN = "within_tolerance"
BLOCKED = "blocked"

# the reason an invoice is blocked, and what kind of block it puts on payment
PRICE = "price_variance"
QTY = "qty_over_received"
IRN = "irn_missing"
GSTIN = "gstin_mismatch"
GSTIN_MISSING = "gstin_missing"
TAX = "tax_not_allowed"
TAX_HEAD = "tax_head"  # block 10's header check: IGST where CGST and SGST are due, or the reverse
GST = "gst_mismatch"
ARITH = "arithmetic_mismatch"
SERVICE = "service_not_confirmed"
REVERSE = "reverse_charge_mismatch"  # the invoice's reverse charge differs from the order's, or GST is charged on it
EARLY = "dated_before_order"  # the invoice is dated before the order it bills
BLOCK_KIND = {
    PRICE: "match",
    EARLY: "match",
    REVERSE: "tax",
    QTY: "match",
    SERVICE: "match",
    ARITH: "match",
    IRN: "tax",
    GSTIN: "tax",
    GSTIN_MISSING: "tax",
    TAX: "tax",
    TAX_HEAD: "tax",
    GST: "tax",
}

TWO_PLACES = Decimal("0.01")
TAX_LINE_ABS_DEFAULT = Decimal("1.00")


@dataclass(frozen=True)
class Tolerance:
    price_pct: Decimal = Decimal(0)
    price_abs: Decimal = Decimal(0)
    qty_pct: Decimal = Decimal(0)
    tax_line_abs: Decimal = TAX_LINE_ABS_DEFAULT


def tolerance_for(rows: Sequence[Mapping[str, str]], category: str | None) -> Tolerance:
    """The company's tolerance for a category: the 'ANY' rows, overridden key by key by the category's own rows."""
    values: dict[str, Decimal] = {}
    for scope in ("ANY", category):
        if scope is None:
            continue
        for r in rows:
            if (
                r["category_code"] == scope
                and r["key"] in ("price_pct", "price_abs", "qty_pct", "tax_line_abs")
                and r["value"] not in (None, "")
            ):
                values[r["key"]] = Decimal(str(r["value"]))
    return Tolerance(
        values.get("price_pct", Decimal(0)),
        values.get("price_abs", Decimal(0)),
        values.get("qty_pct", Decimal(0)),
        values.get("tax_line_abs", TAX_LINE_ABS_DEFAULT),
    )


def normalize_invoice_no(number: str) -> str:
    """The supplier's invoice number with no leading zeros in a run of digits and then without case, spaces or
    punctuation, so 'PIS/2425/0036' and 'pis 2425 36' are one, and so are 'INV-001' and 'inv 1' (FR33). A run of
    zeros keeps one 0."""
    trimmed = re.sub(r"\d+", lambda m: m.group().lstrip("0") or "0", number.upper())
    return re.sub(r"[^A-Z0-9]", "", trimmed)


@dataclass(frozen=True)
class LineVerdict:
    result: str  # matched, within_tolerance or blocked
    reason: str | None = None  # the first reason (existing readers)
    price_var: Decimal = Decimal(0)  # invoice price less order price, per unit
    qty_var: Decimal = Decimal(0)  # invoiced quantity beyond what could be invoiced (never negative)
    reasons: tuple[str, ...] = ()  # every reason of the line, in the order price, quantity, service
    variance_value: Decimal = Decimal("0.00")  # the rupees still above the order after credit, halves up to paise
    credit: Decimal = Decimal("0.00")  # the rupee price excess that approved credit notes already take off


def price_excess(order_price: Decimal, invoice_price: Decimal, qty: Decimal) -> Decimal:
    """The rupees a line is billed above the order price (never negative), halves up to paise."""
    diff = invoice_price - order_price
    return (diff * qty).quantize(TWO_PLACES, rounding=ROUND_HALF_UP) if diff > 0 else Decimal("0.00")


def price_credit(credit: Decimal, invoice_price: Decimal, qty: Decimal, available: Decimal) -> tuple[Decimal, Decimal]:
    """Split a line's approved credit: it first pays back what the line bills but was not accepted (rejected or not yet
    received) at the invoice price, so a credit for rejected goods never hides a price above the order; only the rest
    can stand against the price. Returns (for the price, taken by the quantity), each in paise. `available` below zero
    (other invoices took more than was accepted) still leaves at most the whole line unaccepted."""
    short = min(max(qty - available, Decimal(0)), qty)
    unaccepted = (short * invoice_price).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    for_qty = min(max(credit, Decimal(0)), unaccepted)
    return max(credit - for_qty, Decimal(0)), for_qty


def credited_units(for_qty: Decimal, invoice_price: Decimal, qty: Decimal, available: Decimal) -> Decimal:
    """The billed units an approved credit note has paid back, from the part of its credit that went to goods not
    accepted (`price_credit`'s second figure): all of them when it covers their whole value, else the whole units
    its money buys at the invoice price (to four decimals)."""
    short = min(max(qty - available, Decimal(0)), qty)
    if short <= 0 or for_qty <= 0 or invoice_price <= 0:
        return Decimal(0)
    if for_qty >= (short * invoice_price).quantize(TWO_PLACES, rounding=ROUND_HALF_UP):
        return short
    return min((for_qty / invoice_price).quantize(Decimal("0.0001"), rounding=ROUND_DOWN), short)


def judge_line(
    order_price: Decimal,
    invoice_price: Decimal,
    qty: Decimal,
    available: Decimal,
    tol: Tolerance,
    *,
    service: bool = False,
    credit: Decimal = Decimal(0),
    credited_qty: Decimal = Decimal(0),
) -> LineVerdict:
    """One invoice line. The price passes only within both the percentage and the rupee limit; the quantity must be
    within what was accepted. Every reason is kept, so a price block no longer hides a quantity problem.
    For a service line `available` is what was confirmed and not yet invoiced, and too much is 'not confirmed'.
    `credit` is the taxable value of approved credit notes against this line's price excess (at most the excess): the
    price is then judged on what is still above the order, as a whole sum, so nothing is divided by the quantity."""
    diff = invoice_price - order_price
    reasons: list[str] = []
    within = False
    credit = min(max(credit, Decimal(0)), price_excess(order_price, invoice_price, qty))
    if diff > 0:
        if credit > 0:
            left = diff * qty - credit
            by_percent = left <= order_price * tol.price_pct / 100 * qty
            by_amount = left <= tol.price_abs
        else:
            by_percent = diff <= order_price * tol.price_pct / 100
            by_amount = diff * qty <= tol.price_abs
        if by_percent and by_amount:
            within = True
        else:
            reasons.append(PRICE)
    variance = price_excess(order_price, invoice_price, qty)
    if credit > 0:
        variance = max(variance - credit, Decimal("0.00"))
    allowed = available + available * tol.qty_pct / 100
    if qty - max(credited_qty, Decimal(0)) > allowed:  # units a credit note paid back are not over-invoiced
        reasons.append(SERVICE if service else QTY)
    qty_var = max(qty - available, Decimal(0))
    if reasons:
        return LineVerdict(BLOCKED, reasons[0], diff, qty_var, tuple(reasons), variance, credit)
    return LineVerdict(WITHIN if within else MATCHED, None, diff, qty_var, (), variance, credit)


def overall(verdicts: Sequence[LineVerdict]) -> tuple[str, str | None]:
    """The first line that blocks decides the invoice; otherwise one line within tolerance makes it within tolerance."""
    result = MATCHED
    for v in verdicts:
        if v.result == BLOCKED:
            return BLOCKED, v.reason
        if v.result == WITHIN:
            result = WITHIN
    return result, None


@dataclass(frozen=True)
class Header:
    """What the invoice says about itself and the supplier, against what the company holds."""

    supplier_gst_type: str | None  # regular, composition, unregistered
    e_invoice_applicable: bool
    invoice_type: str
    irn: str | None
    tax_charged: Decimal
    invoice_supplier_gstin: str | None
    valid_supplier_gstins: frozenset[
        str
    ]  # the registrations the supplier has on file, and the one the order was placed with
    invoice_buyer_gstin: str | None
    order_buyer_gstin: str | None
    supplier_state: str | None = None  # the state code of the supplier's GSTIN
    place_of_supply: str | None = None  # the state code of the buyer GSTIN
    cgst: Decimal = Decimal(0)
    sgst: Decimal = Decimal(0)
    igst: Decimal = Decimal(0)
    order_reverse_charge: bool | None = None  # None: not compared (a bill or a note has no order to say)
    invoice_reverse_charge: bool = False
    our_note: bool = False  # a debit note we raised: no IRN of the supplier's to carry


def header_problem(h: Header) -> str | None:
    """A problem with the invoice as a whole (tax or identity), which blocks payment before any line is judged."""
    if h.supplier_gst_type in ("composition", "unregistered") and h.tax_charged > 0:
        return TAX
    if h.order_reverse_charge is not None and (
        h.invoice_reverse_charge != h.order_reverse_charge or (h.order_reverse_charge and h.tax_charged > 0)
    ):
        return REVERSE  # the order decides reverse charge; on it the supplier charges no GST
    if (
        h.invoice_type in ("invoice", "credit_note", "debit_note")
        and not h.our_note
        and h.e_invoice_applicable
        and h.supplier_gst_type == "regular"
        and not (h.irn or "").strip()
    ):
        return IRN
    if h.valid_supplier_gstins and not (h.invoice_supplier_gstin or "").strip():
        return GSTIN_MISSING
    if h.order_buyer_gstin and h.invoice_buyer_gstin != h.order_buyer_gstin:
        return GSTIN
    if h.valid_supplier_gstins and h.invoice_supplier_gstin not in h.valid_supplier_gstins:
        return GSTIN
    if h.tax_charged > 0 and h.supplier_state and h.place_of_supply:
        if h.supplier_state == h.place_of_supply and h.igst > 0:
            return TAX_HEAD  # a supply within one state is taxed CGST and SGST, never IGST
        if h.supplier_state != h.place_of_supply and (h.cgst > 0 or h.sgst > 0):
            return TAX_HEAD  # a supply across states is taxed IGST, never CGST and SGST
    return None


def header_words(h: Header, states: Mapping[str, str] | None = None) -> str | None:
    """The tax-head problem in the words a person reads (block 10 owns the check; block 11 quotes it)."""
    if header_problem(h) != TAX_HEAD or not (h.supplier_state and h.place_of_supply):
        return None
    names = states or {}
    ss, pp = h.supplier_state, h.place_of_supply

    def at(code: str) -> str:
        return f"{names[code]} ({code})" if code in names else code

    if ss == pp:
        return f"IGST was charged on a supply within {at(ss)}: CGST and SGST are due"
    return f"CGST and SGST were charged on a supply from {at(ss)} to {at(pp)}: IGST is due"


@dataclass(frozen=True)
class TaxParts:
    """The three tax heads of one amount (the invoice's or the order's expected tax)."""

    cgst: Decimal = Decimal("0.00")
    sgst: Decimal = Decimal("0.00")
    igst: Decimal = Decimal("0.00")


HEADS = ("CGST", "SGST", "IGST")


def _parts(value: TaxParts | Mapping[str, Decimal]) -> tuple[Decimal, Decimal, Decimal]:
    if isinstance(value, Mapping):
        return Decimal(value.get("cgst", 0)), Decimal(value.get("sgst", 0)), Decimal(value.get("igst", 0))
    return value.cgst, value.sgst, value.igst


def _amount(value: Decimal) -> str:
    return f"{value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP):f}"


def _rate(value: Decimal) -> str:
    text = f"{value:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def judge_gst(
    order_rate: Decimal,
    invoice_rate: Decimal,
    expected: TaxParts | Mapping[str, Decimal],
    charged: TaxParts | Mapping[str, Decimal],
    tol: Decimal,
    *,
    compare_amounts: bool = True,
) -> list[str]:
    """The GST on one line against the order's: the rate always, the amounts within the rupee tolerance per head.

    A reverse-charge line compares the rate only (the tax is ours to pay, not the supplier's to charge). At exactly
    the tolerance apart the line is within.
    """
    problems: list[str] = []
    if invoice_rate != order_rate:
        problems.append(f"GST {_rate(invoice_rate)}% on the invoice, {_rate(order_rate)}% on the order")
    if not compare_amounts:
        return problems
    for head, want, got in zip(HEADS, _parts(expected), _parts(charged), strict=True):
        apart = abs(got - want)
        if apart > tol:
            problems.append(
                f"{head} {_amount(got)} against {_amount(want)} expected ({_amount(apart)} apart, more than {_amount(tol)})"
            )
    return problems


@dataclass
class LineSums:
    qty: Decimal
    unit_price: Decimal
    discount: Decimal
    taxable: Decimal
    cgst: Decimal = Decimal(0)
    sgst: Decimal = Decimal(0)
    igst: Decimal = Decimal(0)


@dataclass
class Arithmetic:
    problems: list[str] = field(default_factory=list)


def check_arithmetic(
    lines: Sequence[LineSums],
    charges: Sequence[Decimal],
    header_taxable: Decimal,
    header_tax: Decimal,
    round_off: Decimal,
    total: Decimal,
    *,
    heads: TaxParts | None = None,
    charge_tax: Sequence[TaxParts] = (),
    tax_tol: Decimal = TAX_LINE_ABS_DEFAULT,
) -> Arithmetic:
    """The invoice adds up: each line is quantity times price, and the totals are the sum of the parts.

    A line may be out by two paise (rounding of the line); the total by one rupee (it is rounded to a rupee). With
    `heads`, each tax head of the invoice must be the lines' and charges' tax of that head within `tax_tol` (at exactly
    the tolerance apart it passes).
    """
    out = Arithmetic()
    for n, ln in enumerate(lines, start=1):
        expected = (ln.qty * (ln.unit_price - ln.discount)).quantize(TWO_PLACES)
        if abs(expected - ln.taxable) > Decimal("0.02"):
            out.problems.append(f"line {n}: quantity times price is {expected}, the invoice says {ln.taxable}")
    parts = sum((ln.taxable for ln in lines), Decimal(0)) + sum(charges, Decimal(0))
    if abs(parts - header_taxable) > Decimal("0.05"):
        out.problems.append(f"the lines and charges add up to {parts}, the invoice says {header_taxable}")
    if abs(header_taxable + header_tax + round_off - total) > Decimal("1.00"):
        out.problems.append(
            f"taxable amount, tax and rounding make {header_taxable + header_tax + round_off}, the invoice total is {total}"
        )
    if heads is not None:
        parts_by_head = (
            sum((ln.cgst for ln in lines), Decimal(0)) + sum((c.cgst for c in charge_tax), Decimal(0)),
            sum((ln.sgst for ln in lines), Decimal(0)) + sum((c.sgst for c in charge_tax), Decimal(0)),
            sum((ln.igst for ln in lines), Decimal(0)) + sum((c.igst for c in charge_tax), Decimal(0)),
        )
        for head, said, parts_tax in zip(HEADS, _parts(heads), parts_by_head, strict=True):
            if abs(said - parts_tax) > tax_tol:
                out.problems.append(
                    f"the lines and charges carry {head} {_amount(parts_tax)}, the invoice says {_amount(said)}"
                )
    return out


@dataclass(frozen=True)
class Charge:
    """A freight, packing or other charge: on the invoice, or what the order allows of that type."""

    type: str
    amount: Decimal
    gst_rate: Decimal


def judge_charges(invoice: Sequence[Charge], order: Sequence[Charge], tol: Tolerance) -> tuple[list[str], Decimal]:
    """The invoice's charges against the order's, type by type: a charge the order does not carry, at another GST
    rate, or above the order's amount by more than the price tolerance (both the percentage and the rupee limit, as
    for a line price) is a price variance. Returns the sentences and the rupee amount above the order."""
    problems: list[str] = []
    excess = Decimal("0.00")
    for kind in dict.fromkeys(c.type for c in invoice):
        billed = [c for c in invoice if c.type == kind]
        allowed = [c for c in order if c.type == kind]
        amount = sum((c.amount for c in billed), Decimal(0))
        room = sum((c.amount for c in allowed), Decimal(0))
        if not allowed or room <= 0:
            problems.append(f"{kind} {_amount(amount)} is not on the order")
            excess += amount
            continue
        rates = {c.gst_rate for c in allowed}
        for c in billed:
            if c.gst_rate not in rates:
                problems.append(
                    f"{kind} at GST {_rate(c.gst_rate)}% on the invoice, "
                    f"{', '.join(_rate(r) + '%' for r in sorted(rates))} on the order"
                )
        over = amount - room
        if over > 0 and not (over <= room * tol.price_pct / 100 and over <= tol.price_abs):
            problems.append(f"{kind} {_amount(amount)} against {_amount(room)} on the order")
            excess += over
    return problems, excess.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
