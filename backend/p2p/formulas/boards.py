"""The colour rules and date buckets of the role home boards. Plain code on dates, counts and Decimal money.

A key figure is neutral by default, amber when something should be done soon and red when it is late, blocked or at
risk (the dashboard research of 3 Dec 2026). The MSME limits come from the company's settings through the caller; the
other day and percentage thresholds are the research's defaults, named here once.
"""

from datetime import date, timedelta
from decimal import Decimal

from p2p.formulas.calendar import BusinessCalendar
from p2p.formulas.kpis import working_days_between

AMBER, RED = "amber", "red"
STUCK_DAYS = 7  # a case waiting longer than this many working days at one stage is stuck
RISK_HORIZON_DAYS = 14  # production orders starting within this many calendar days are watched
SOON_WORKING_DAYS = 5  # an order at risk that starts within this many working days is red
PRODUCTION_SOON_DAYS = 10  # late supply that feeds a build within this many days is red
HOLD_AMBER_DAYS, HOLD_RED_DAYS = 7, 30  # oldest stock hold
EXPIRY_DAYS = 30  # a held batch expiring within this many days needs a decision
URGENT_WORKING_DAYS = 3  # a request needed within this many working days is red
BLOCKED_RED_DAYS = 7  # an invoice blocked longer than this many working days is red
CHECK_AMBER_DAYS = 2  # an invoice waiting to be checked longer than this is amber
BUDGET_WATCH = Decimal("0.9")  # budgets at or above 90% used are shown
DELIVERY_ORDER_STATES = ("sent", "acknowledged", "part_received")
DELIVERY_LINE_STATES = ("open", "part_received")


def ready_to_award(quotes: int, answered: int, asked: int, due: date | None, on: date) -> bool:
    return quotes > 0 and (answered >= asked or (due is not None and due < on))


def worst(*tones: str) -> str:
    """The most serious of several tones: red over amber over neutral."""
    if RED in tones:
        return RED
    return AMBER if AMBER in tones else ""


def msme_tone(on: date, deadline: date, warn_days: int) -> str:
    """Red on the legal deadline day and after it (the last day to pay has come), amber within the warning days."""
    if on >= deadline:
        return RED
    return AMBER if (deadline - on).days <= warn_days else ""


def budget_used_share(used: Decimal, budget: Decimal) -> Decimal | None:
    """What part of a budget is used, as a fraction; None when there is no budget to measure against."""
    return used / budget if budget > 0 else None


def budget_tone(used: Decimal, budget: Decimal) -> str:
    """Amber from 90% up to and including 100% of the budget, red above it."""
    share = budget_used_share(used, budget)
    if share is None:
        return ""
    if share > 1:
        return RED
    return AMBER if share >= BUDGET_WATCH else ""


def delivery_at_risk(due: date | None, promised: date | None, need_by: date | None, on: date) -> bool:
    """An open order line is at risk when its date has passed, or the supplier promised it after the date it is needed."""
    if due is not None and due < on:
        return True
    return promised is not None and need_by is not None and promised > need_by


def age_tone(days: int, amber_after: int | None, red_after: int | None = None) -> str:
    """Red after `red_after` days, amber after `amber_after` days; either may be left out."""
    if red_after is not None and days > red_after:
        return RED
    return AMBER if amber_after is not None and days > amber_after else ""


def build_tone(need_by: date, on: date, calendar: BusinessCalendar) -> str:
    """A production order at risk is red when it starts within five working days, else amber."""
    return RED if working_days_between(on, need_by, calendar) <= SOON_WORKING_DAYS else AMBER


def request_tone(need_by: date | None, lead_days: int | None, on: date, calendar: BusinessCalendar) -> str:
    """A request to buy is red when it is needed within three working days (or already late), amber when its need-by is
    closer than the item's lead time."""
    if need_by is None:
        return ""
    if need_by <= on or working_days_between(on, need_by, calendar) <= URGENT_WORKING_DAYS:
        return RED
    return AMBER if lead_days is not None and (need_by - on).days < lead_days else ""


def week_start(d: date) -> date:
    """The Monday of the week a date falls in."""
    return d - timedelta(days=d.weekday())


def week_end(d: date) -> date:
    """The Sunday that closes the week a date falls in."""
    return week_start(d) + timedelta(days=6)


def weeks_from(d: date, count: int) -> list[date]:
    """The Mondays of `count` weeks, starting with the week of `d`."""
    first = week_start(d)
    return [first + timedelta(weeks=n) for n in range(count)]


def passes_budget_on(used: Decimal, budget: Decimal, start: date, on: date) -> date | None:
    """The day spending at the year's average daily rate so far passes the budget; `on` when it already has, None when
    nothing has been spent yet."""
    if budget <= 0:
        return None
    if used >= budget:
        return on
    days = (on - start).days + 1
    if used <= 0 or days <= 0:
        return None
    daily = used / days
    return on + timedelta(days=int((budget - used) / daily) + 1)


def due_slot(due: date, on: date) -> str:
    """Where a pay-by date sits for the table of payments due: before today, the rest of this week (to Sunday), next
    week, or later."""
    if due < on:
        return "overdue"
    if due <= week_end(on):
        return "week"
    return "next" if due <= week_end(on) + timedelta(days=7) else "later"


ESCALATED_LATE_DAYS = 3  # a delivery this many working days late (or more) is escalated to the Manager
BUDGET_ATTENTION = Decimal("0.8")  # the Manager's budget figure counts lines at or above 80% used


def delivery_escalated(
    due: date | None,
    promised: date | None,
    need_by: date | None,
    on: date,
    calendar: BusinessCalendar,
    build_need_by: date | None,
) -> bool:
    """An open order line is escalated when it is 3 or more working days late, or it is at risk (late, or promised after
    it is needed) and feeds a production order that starts within 10 days."""
    if due is not None and due < on and working_days_between(due, on, calendar) >= ESCALATED_LATE_DAYS:
        return True
    if not delivery_at_risk(due, promised, need_by, on):
        return False
    return build_need_by is not None and build_need_by <= on + timedelta(days=PRODUCTION_SOON_DAYS)


def budget_needs_attention(used: Decimal, budget: Decimal) -> bool:
    """Used share (spent plus held by requests and orders) at or above 80% of a budget, over 100% included."""
    share = budget_used_share(used, budget)
    return share is not None and share >= BUDGET_ATTENTION
