"""Indian financial year: 1 April to 31 March."""

from datetime import date, timedelta


def fy_start_year(d: date) -> int:
    return d.year if d.month >= 4 else d.year - 1


def financial_year(d: date) -> str:
    """'2025-26' for any date from 1 Apr 2025 to 31 Mar 2026."""
    y = fy_start_year(d)
    return f"{y}-{(y + 1) % 100:02d}"


def fy_bounds(d: date) -> tuple[date, date]:
    y = fy_start_year(d)
    return date(y, 4, 1), date(y + 1, 3, 31)


def quarter(d: date) -> int:
    """Quarter of the financial year: Apr-Jun is 1 ... Jan-Mar is 4."""
    return ((d.month - 4) % 12) // 3 + 1


BUDGET_BASES = ("month", "quarter", "year")  # the company setting `budget_period` (decision 12)


def budget_period_label(d: date, basis: str = "month") -> str:
    """The budget period a check made on this day counts, in words (owner, 11 Dec).

    month: 1 April to the end of this month, named by quarter when the month closes one: 'FY 2026-27 Q3' on any day of
    December, 'FY 2026-27 to Nov 2026' in November. quarter: 'FY 2026-27 Q3' on any day of the quarter. year: 'FY 2026-27'.
    """
    if basis == "year":
        return f"FY {financial_year(d)}"
    if basis == "quarter" or d.month % 3 == 0:  # June, September, December and March end a quarter
        return f"FY {financial_year(d)} Q{quarter(d)}"
    return f"FY {financial_year(d)} to {d:%b %Y}"


def budget_window(d: date, basis: str = "month") -> tuple[str, str]:
    """The months a budget check made on this day counts, first and last ('2026-04', '2026-12'): always from 1 April,
    to the end of this month, of this quarter or of the year (decision 12). What was not used in an earlier month is
    still there, because the window starts in April."""
    start, end = fy_bounds(d)
    last = {"quarter": quarter_end(d), "year": end}.get(basis, d)
    return f"{start:%Y-%m}", f"{last:%Y-%m}"


def quarter_end(d: date) -> date:
    """The last day of the financial-year quarter holding this day: 30 Jun, 30 Sep, 31 Dec or 31 Mar."""
    month = 3 * quarter(d) % 12 + 3  # 6, 9, 12, then 3 (Jan-Mar is the fourth quarter)
    after = date(d.year + (month == 12), month % 12 + 1, 1)
    return after - timedelta(days=1)
