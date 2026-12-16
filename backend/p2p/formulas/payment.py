"""When an invoice is due, what tax is held back, and what late payment to a small supplier costs. Plain rules on dates
and Decimal money."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from p2p.formulas.calendar import BusinessCalendar
from p2p.formulas.fy import financial_year

TWO = Decimal("0.01")
MSME_CATEGORIES = ("micro", "small")  # medium enterprises are outside the 45-day rule
# The day limits of the MSMED Act, section 15, are data: the settings `msme_max_days` and `msme_no_agreement_days`
# (invoices/payment.py msme_limits). These are the statute's figures, used when a company has not set them.
STATUTORY_DAYS = 45  # the most a buyer may take, agreed in writing, from acceptance
NO_AGREEMENT_DAYS = 15  # without a written agreement


@dataclass(frozen=True)
class MsmeLimits:
    max_days: int = STATUTORY_DAYS
    no_agreement_days: int = NO_AGREEMENT_DAYS


PAYMENT_RUN_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
DEFAULT_PAYMENT_RUN_DAY = "Friday"


def payment_run_priority(pay_by: date, deadline: date | None, invoice_no: str) -> tuple[bool, date, date, str]:
    """Small suppliers first by legal deadline, then other invoices by their pay-by day."""
    return deadline is None, deadline or pay_by, pay_by, invoice_no


def msme_deadline(accepted_on: date, agreement: bool, agreed_days: int | None, limits: MsmeLimits) -> date:
    """The last day a micro or small supplier may be paid: the days agreed in writing (never more than the maximum), or
    the no-agreement days, counted in calendar days from the day the goods or service were accepted."""
    if agreement:
        return accepted_on + timedelta(days=min(limits.max_days, int(agreed_days or limits.max_days)))
    return accepted_on + timedelta(days=limits.no_agreement_days)


def days_late(deadline: date, on: date) -> int:
    """Days past the deadline on a date: 0 on the deadline itself, negative while there is still time."""
    return (on - deadline).days


# The tax rules are data: the section, the rates, the thresholds, the charge basis and the Income-tax Act 2025
# reference all come from the reference table `ref_tds_section` (invoices/tds.py `section_row`); none is held here.
EXCESS_BASIS = "excess over threshold"  # tax on the part of the year above the threshold (194Q)
ENTIRE_BASIS = "entire amount"  # tax on the whole sum once a threshold is passed
NEW_ACT = "2025"  # the `act` value of the rows that quote the Income-tax Act 2025


def q2(x: Decimal) -> Decimal:
    return x.quantize(TWO, rounding=ROUND_HALF_UP)


def due_date(
    *,
    baseline: str,
    days: int,
    invoice_date: date,
    accepted_on: date,
    msme_category: str | None,
    msme_agreement: bool,
    agreed_days: int | None,
    limits: MsmeLimits | None = None,
) -> date:
    """The payment terms' day count from their baseline (the invoice date, or the day the goods were accepted).

    A micro or small supplier must be paid within what was agreed in writing, never more than 45 days from acceptance,
    and within 15 days if nothing was agreed in writing (the limits as the company has them). Whatever the terms say,
    the earlier of the two dates stands (DF-30).
    """
    base = invoice_date if baseline == "invoice_date" else accepted_on
    due = base + timedelta(days=days)
    if msme_category in MSME_CATEGORIES:
        deadline = msme_deadline(accepted_on, msme_agreement, agreed_days, limits or MsmeLimits())
        return min(due, deadline)
    return due


def covered_on(acceptances: Sequence[tuple[date, Decimal]], before: Decimal, qty: Decimal) -> date | None:
    """The day an order line's acceptances first cover what earlier invoices took plus this invoice's quantity: the
    invoice's acceptance day, also for an invoice that came before the goods. None when they never do."""
    running = Decimal(0)
    for day, accepted in sorted(acceptances):
        running += accepted
        if running >= before + qty:
            return day
    return None


def pay_by(due: date, calendar: BusinessCalendar) -> date:
    """The last day a run may pay an invoice and still be on time: its due date, or the working day before it (OP-3)."""
    return calendar.on_or_before(due)


def bank_rate(on: date, rates: Sequence[tuple[date, Decimal]]) -> Decimal:
    """The RBI bank rate in force on a date (the first one on file if the date is earlier than all of them)."""
    ordered = sorted(rates)
    rate = ordered[0][1]
    for effective, value in ordered:
        if effective <= on:
            rate = value
    return rate


def msme_interest(total: Decimal, due: date, paid: date, rates: Sequence[tuple[date, Decimal]]) -> Decimal:
    """Interest on a payment to a small supplier after its due date: three times the bank rate, compounded monthly."""
    if paid <= due:
        return Decimal(0)
    days = (paid - due).days
    r = bank_rate(due, rates) * 3 / 100
    return q2(total * ((1 + r / 12) ** (Decimal(days) / Decimal("30.4")) - 1))


@dataclass(frozen=True)
class Tds:
    section: str
    base: Decimal  # what the tax is worked out on
    rate: Decimal
    amount: Decimal


def quarter_label(on: date) -> str:
    """'2026-27 Q2': the financial year and its quarter (April to June is the first)."""
    return f"{financial_year(on)} Q{(on.month - 4) % 12 // 3 + 1}"


# ---- tax at source on every section ------------------------------------------------------------


@dataclass(frozen=True)
class TdsSection:
    """One row of the tax table as it applies on the booking date: the figures the decision used."""

    id: int | None
    code: str  # the section as the table holds it: 194Q, 194C, 194J(a), 194-I(b), 194H ...
    label: str  # as the books quote it on that date
    rate_pct: Decimal
    rate_no_pan_pct: Decimal
    threshold_single: Decimal | None
    threshold_annual: Decimal | None
    base_rule: str  # ENTIRE_BASIS or EXCESS_BASIS (the row's `charge_basis`)
    payee_type: str = "ANY"
    act: str = "1961"  # which Act's row this is
    new_act_ref: str | None = None  # the Income-tax Act 2025 reference, when the data has one
    effective_from: date | None = None  # the version of the row in force


def section_label(code: str, act: str, new_act_ref: str | None) -> str:
    """The section as the books quote it, from the row in force: the old section on a 1961 row; on a row of the
    Income-tax Act 2025 its reference with the section in brackets, or the old section alone, marked, when the data
    has no reference for it yet (the tax adviser's to set)."""
    if act != NEW_ACT:
        return code
    if new_act_ref:
        return f"{new_act_ref} [{code}]"
    return f"{code} (new-Act reference not yet set)"


def payee_type(pan: str | None) -> str:
    """194C's two rates: an individual or Hindu undivided family (the PAN's fourth letter P or H), or anyone else."""
    return "individual_huf" if pan and len(pan) >= 4 and pan[3].upper() in ("P", "H") else "others"


def tds_for(
    rule: TdsSection,
    base: Decimal,
    cumulative_before: Decimal,
    single: Decimal,
    *,
    pan_inoperative: bool = False,
    lower_rate: Decimal | None = None,
    lower_limit: Decimal | None = None,
) -> Tds:
    """The tax to hold back under one section (2.5, OP-9).

    `base` is this invoice's taxable value under the section; `cumulative_before` is what the supplier was booked for
    under it this year; `single` is the order's value (the single-sum threshold). 194Q charges the part of the year
    above the annual threshold. Every other section charges the whole base once the year is above its annual
    threshold or the order is above its single-sum threshold, and nothing below both: exactly at a threshold is not
    above it, and earlier sums are never made up (OP-9). A lower-rate certificate applies while it is valid and the
    year stays inside its limit; a PAN the department says is inoperative takes the no-PAN rate.
    """
    after = cumulative_before + base
    if rule.base_rule == ENTIRE_BASIS:
        over_annual = rule.threshold_annual is None or after > rule.threshold_annual
        over_single = rule.threshold_single is not None and single > rule.threshold_single
        charged = base if (over_annual or over_single) else Decimal(0)
    else:  # EXCESS_BASIS: only the part of the year's purchases above the threshold
        threshold = rule.threshold_annual or Decimal(0)
        charged = max(Decimal(0), after - max(threshold, cumulative_before))
    rate = rule.rate_no_pan_pct if pan_inoperative else rule.rate_pct
    if not pan_inoperative and lower_rate is not None and lower_limit is not None and after <= lower_limit:
        rate = lower_rate
    return Tds(rule.label, charged, rate, q2(charged * rate / 100))


# ---- a bank reference --------------------------------------------------------------------------


_UTR = re.compile(r"[A-Za-z0-9]{6,30}")


def utr_ok(value: str | None) -> bool:
    """A bank reference is letters and digits, 6 to 30 of them (a person or a bank line gives it, never the system)."""
    return bool(value) and bool(_UTR.fullmatch(str(value).strip()))


# ---- notes netted in a payment -----------------------------------------------------------------


def offset(payable: Decimal, notes: Sequence[tuple[str, Decimal]]) -> tuple[list[tuple[str, Decimal]], Decimal]:
    """How much of each note is used against what is still to pay, in the order given: never more than is due, never
    a negative payment. Returns what each note used and what is left to pay (the rest of a note waits for a later run).
    """
    left = max(payable, Decimal(0))
    used: list[tuple[str, Decimal]] = []
    for ref, amount in notes:
        take = min(max(amount, Decimal(0)), left)
        if take <= 0:
            continue
        used.append((ref, take))
        left -= take
    return used, left


# ---- advances -----------------------------------------------------------------------------------


def advance_amounts(order_total: Decimal, order_taxable: Decimal, advance_pct: Decimal) -> tuple[Decimal, Decimal]:
    """What is paid in advance on an order: the percentage of its total, and of its taxable value (the tax at source
    on the advance is worked out on the taxable part)."""
    return q2(order_total * advance_pct / 100), q2(order_taxable * advance_pct / 100)


def advance_use(
    left_gross: Decimal, left_taxable: Decimal, invoice_total: Decimal, invoice_taxable: Decimal
) -> tuple[Decimal, Decimal]:
    """How much of what is left of an advance an invoice takes: as much as it can, in total and in taxable value."""
    return min(left_gross, invoice_total), min(left_taxable, invoice_taxable)


# ---- early-payment discount ---------------------------------------------------------------------


def discount_window_end(baseline_date: date, discount_days: int) -> date:
    """The last day on which paying earns the discount (the day itself still does)."""
    return baseline_date + timedelta(days=discount_days)


def early_discount(
    payable_taxable: Decimal, discount_pct: Decimal, discount_days: int, baseline_date: date, paid_on: date
) -> Decimal:
    """The cash discount for paying within the window, on the taxable value still to be paid.

    The invoice's tax stays as invoiced and so does the tax at source: the discount only reduces the cash paid.
    """
    if discount_pct <= 0 or discount_days <= 0 or paid_on > discount_window_end(baseline_date, discount_days):
        return Decimal(0)
    return q2(payable_taxable * discount_pct / 100)


def bank_return_reason(reason: str) -> str:
    """Explain a return code in words (the code itself is not shown) and keep any detail supplied by the bank."""
    words = {
        "R01": "Insufficient funds",
        "R02": "Account closed",
        "R03": "Account could not be located",
        "R04": "Invalid account number",
    }
    raw = reason.strip()
    code = raw.strip("()").upper()
    if re.fullmatch(r"R[0-9]{2}", code):
        return words.get(code, "Bank returned the payment")

    trailing = re.search(r"\s+\((R[0-9]{2})\)(\.?$)", raw, re.IGNORECASE)
    if not trailing:
        return reason
    code = trailing[1].upper()
    label = words.get(code)
    detail = raw[: trailing.start()]
    if label is None or detail.casefold().endswith(label.casefold()):
        return f"{detail.rstrip('.')}{trailing[2]}"
    return f"{detail.rstrip('.')}. {label}{trailing[2]}"


def run_shown(status: str, tally: dict[str, int]) -> tuple[str, str] | None:
    """What a payment run reads as when some of its payments came back: (word key, counts in words), else None.
    The stored status stays what it is; this is derived from the run's payments wherever the run is read."""
    total = sum(tally.values())
    reversed_, returned, settled = tally.get("reversed", 0), tally.get("failed", 0), tally.get("settled", 0)
    if status not in ("paid", "file_generated") or not (reversed_ or returned):
        return None
    back = [f"{n} {word}" for n, word in ((reversed_, "reversed"), (returned, "returned")) if n]
    if status == "file_generated":
        waiting = total - settled - reversed_ - returned
        return "returned", ", ".join([*back, f"{waiting} waiting for the bank"] if waiting else back)
    if not settled:
        return "reversed", ", ".join(back)
    return "part_paid", ", ".join([f"{settled} of {total} paid", *back])
