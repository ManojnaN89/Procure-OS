"""Business calendar: working days, holidays and working hours. Used for due times and SLAs (FR41)."""

import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from p2p.formulas.money import to_decimal

IST = ZoneInfo("Asia/Kolkata")

_pinned_today: date | None = None
_PINNED_ENV = "P2P_PINNED_BUSINESS_DATE"


def business_today() -> date:
    """Today's date in India. Everything that needs 'today' for a business decision (which approval rule is in force,
    how many days late a delivery is, a financial year) asks here, so the answer is the same everywhere and is the
    calendar day people in India see, not the UTC day. Tests pin it with pin_today()."""
    if _pinned_today is not None:
        return _pinned_today
    pinned = os.environ.get(_PINNED_ENV)
    return date.fromisoformat(pinned) if pinned else datetime.now(IST).date()


def pin_today(day: date | None) -> None:
    """Pin the business day for this process and its child commands (CLI scenarios and evals)."""
    global _pinned_today
    _pinned_today = day
    if day is None:
        os.environ.pop(_PINNED_ENV, None)
    else:
        os.environ[_PINNED_ENV] = day.isoformat()


def today_is_pinned() -> bool:
    """True while a test or a scenario has pinned the business date (even to the real calendar day)."""
    return _pinned_today is not None or _PINNED_ENV in os.environ


def business_now() -> datetime:
    """The current instant, or 09:00 on a pinned business day so tests and child CLIs use one clock."""
    if today_is_pinned():
        return datetime.combine(business_today(), time(9), tzinfo=IST)
    return datetime.now(IST)


@dataclass(frozen=True)
class BusinessCalendar:
    holidays: frozenset[date] = field(default_factory=frozenset)
    weekly_off: frozenset[int] = frozenset({5, 6})  # Monday is 0; the default is Saturday and Sunday off
    day_start: time = time(9, 0)
    day_end: time = time(18, 0)

    @classmethod
    def of(cls, holidays: Iterable[date] = (), *, saturday_working: bool = False) -> "BusinessCalendar":
        return cls(frozenset(holidays), frozenset({6}) if saturday_working else frozenset({5, 6}))

    def is_working_day(self, d: date) -> bool:
        return d.weekday() not in self.weekly_off and d not in self.holidays

    def next_working_day(self, d: date) -> date:
        """The first working day strictly after d."""
        d += timedelta(days=1)
        while not self.is_working_day(d):
            d += timedelta(days=1)
        return d

    def on_or_before(self, d: date) -> date:
        """The day itself when it is a working day, else the latest working day before it (never late)."""
        while not self.is_working_day(d):
            d -= timedelta(days=1)
        return d

    def add_working_days(self, d: date, n: int) -> date:
        for _ in range(n):
            d = self.next_working_day(d)
        return d

    def add_business_hours(self, start: datetime, hours: Decimal | int | str) -> datetime:
        """Move forward by working hours only. Time outside working hours or on a holiday does not count."""
        remaining = to_decimal(hours)
        if remaining < 0:
            raise ValueError("hours must not be negative")
        if start.tzinfo is None:
            raise ValueError("start must carry a time zone")
        t = self._into_working_time(start.astimezone(IST))
        while remaining > 0:
            end_of_day = datetime.combine(t.date(), self.day_end, tzinfo=IST)
            available = Decimal((end_of_day - t).total_seconds()) / Decimal(3600)
            if remaining <= available:
                return t + timedelta(seconds=float(remaining * 3600))
            remaining -= available
            t = self._into_working_time(end_of_day)
        return t

    @property
    def hours_per_day(self) -> Decimal:
        span = datetime.combine(date.min, self.day_end) - datetime.combine(date.min, self.day_start)
        return Decimal(int(span.total_seconds())) / Decimal(3600)

    def working_days_later(self, start: datetime, days: Decimal | int | str) -> datetime:
        """The same point a number of working days on: Friday 11:00 plus one working day is Monday 11:00 (Tuesday when
        Monday is a holiday). Counted in working hours, so time outside working hours or on a holiday does not count."""
        return self.add_business_hours(start, to_decimal(days) * self.hours_per_day)

    def _into_working_time(self, t: datetime) -> datetime:
        day_start = datetime.combine(t.date(), self.day_start, tzinfo=IST)
        day_end = datetime.combine(t.date(), self.day_end, tzinfo=IST)
        if not self.is_working_day(t.date()) or t >= day_end:
            return datetime.combine(self.next_working_day(t.date()), self.day_start, tzinfo=IST)
        return max(t, day_start)


def sla_due(assigned: datetime, sla_hours: Decimal | int | str, calendar: BusinessCalendar) -> datetime:
    """FR41: due time = assigned time + SLA hours counted on the business calendar."""
    return calendar.add_business_hours(assigned, sla_hours)
