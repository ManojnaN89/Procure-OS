"""What waits for a supplier on its portal: the state of an RFQ, an order, an invoice, and how late a delivery is.

One set of words for every screen, so a menu badge, a tab count, a dashboard tile and the bell all count the same
records. Plain rules on dates and Decimal quantities.
"""

from datetime import date
from decimal import Decimal

from p2p.formulas.calendar import BusinessCalendar
from p2p.formulas.kpis import working_days_between

# An order's state as the supplier sees it.
TO_CONFIRM, CHANGE_ASKED, TO_SHIP, SHIPPED, CLOSED = "to_confirm", "change_asked", "to_ship", "shipped", "closed"
# A quotation request's state for one supplier.
TO_QUOTE, QUOTED, AWARDED, NOT_AWARDED, DECLINED, RFQ_CLOSED = (
    "to_quote",
    "quoted",
    "awarded",
    "not_awarded",
    "declined",
    "closed",
)


def order_state(status: str, answer_status: str, left: Decimal) -> str:
    """To confirm, change asked (waiting for the buyer), to ship (accepted, something not yet sent), shipped, closed."""
    if answer_status == "declined" or status in ("cancelled", "closed", "received"):
        return CLOSED
    if answer_status == "unanswered":
        return TO_CONFIRM
    if answer_status == "change_pending":
        return CHANGE_ASKED
    return TO_SHIP if left > 0 else SHIPPED


def order_needs_supplier(state: str) -> bool:
    return state in (TO_CONFIRM, TO_SHIP)


def rfq_state(*, is_open: bool, declined: bool, quoted: bool, awarded: bool, decided: bool) -> str:
    """The request as this supplier sees it. `decided` is true once the buyer has awarded the request to anyone; only
    this supplier's own result is ever shown."""
    if declined:
        return DECLINED
    if awarded:
        return AWARDED
    if decided and quoted:
        return NOT_AWARDED
    if quoted:
        return QUOTED
    return TO_QUOTE if is_open else RFQ_CLOSED


def rfq_tab(state: str) -> str:
    return state if state in (TO_QUOTE, QUOTED) else "closed"


def late_working_days(due: date | None, today: date, calendar: BusinessCalendar) -> int:
    """Working days past the due date: 0 on the day itself and before it."""
    return working_days_between(due, today, calendar) if due and due < today else 0


def working_days_left(cutoff: date, today: date, calendar: BusinessCalendar) -> int:
    """Working days from today to the quote cut-off: 0 on the day itself."""
    return working_days_between(today, cutoff, calendar)


def invoice_tab(status: str) -> str:
    """On hold, paid, or due (everything approved and not yet paid, including a payment that went wrong)."""
    return "on_hold" if status == "on_hold" else "paid" if status == "paid" else "due"
