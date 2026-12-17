"""The To pay list's plain rules on dates: which due-date group an invoice falls in, and how long a changed bank
account stays flagged."""

from datetime import date, timedelta

BANK_CHANGE_DAYS = 30  # a supplier's bank details count as just changed for this many days


def due_bucket(due: date, today: date) -> str:
    """'overdue' before today; 'this_week' through the coming Sunday (the day itself when today is Sunday);
    'next_week' for the Monday to Sunday after that; else 'later'."""
    if due < today:
        return "overdue"
    this_sunday = today + timedelta(days=6 - today.weekday())
    if due <= this_sunday:
        return "this_week"
    if due <= this_sunday + timedelta(days=7):
        return "next_week"
    return "later"
