"""Exact, model-independent calculations for the AI capability services."""

from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

ZERO = Decimal(0)
HUNDRED = Decimal(100)


def month_at(day: date, offset: int) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 + offset, 12)
    return date(year, month + 1, 1)


def forecast(
    history: Sequence[Decimal | None], adjustments: Mapping[str, Decimal], scale: int
) -> tuple[Decimal, dict[str, Decimal]] | None:
    if not history or any(value is None for value in history):
        return None
    raw = sum((value for value in history if value is not None), ZERO) / len(history)
    quantum = Decimal(1).scaleb(-scale)
    return raw.quantize(quantum, rounding=ROUND_HALF_UP), {
        option: max(ZERO, raw * (1 + adjustment / HUNDRED)).quantize(quantum, rounding=ROUND_HALF_UP)
        for option, adjustment in adjustments.items()
    }


def unusual(actual: Decimal, baseline: Decimal, increase_pct: Decimal) -> bool:
    return actual > baseline * (1 + increase_pct / HUNDRED)


def variance(value: Decimal | None, baseline: Decimal | None) -> Decimal | None:
    return (value - baseline) * HUNDRED / baseline if value is not None and baseline else None


def risk(
    counts: Iterable[tuple[Decimal, Decimal]], weights: Iterable[Decimal], scale: int
) -> tuple[list[Decimal | None], Decimal | None]:
    rates = [numerator * HUNDRED / denominator if denominator else None for numerator, denominator in counts]
    available = [(rate, weight) for rate, weight in zip(rates, weights, strict=True) if rate is not None]
    denominator = sum((weight for _, weight in available), ZERO)
    quantum = Decimal(1).scaleb(-scale)
    score = sum((rate * weight for rate, weight in available), ZERO) / denominator if denominator else None
    return (
        [rate.quantize(quantum, rounding=ROUND_HALF_UP) if rate is not None else None for rate in rates],
        score.quantize(quantum, rounding=ROUND_HALF_UP) if score is not None else None,
    )


def rank_match(query: str, code: str, name: str) -> int | None:
    term, key, label = query.casefold().strip(), code.casefold(), name.casefold()
    if not term:
        return None
    if term == key:
        return 0
    if term == label:
        return 1
    if label.startswith(term):
        return 2
    if all(token in label.split() or token in key.split() for token in term.split()):
        return 3
    return None


# Dashboard recommendation thresholds. Financial quantities and rates stay exact until presentation.
DUPLICATE_DAYS = 14
RFQ_COUNT = 3
DELIVERY_COUNT = 10
MSME_NOTICE_DAYS = 3
DOCUMENT_NOTICE_DAYS = 30


def within_days(day: date, end: date, days: int) -> bool:
    return 0 <= (end - day).days <= days


def price_premium(value: Decimal, baseline: Decimal | None) -> Decimal | None:
    return variance(value, baseline) if baseline is not None and value > baseline > ZERO else None


def delivery_history(deliveries: Sequence[tuple[date, date]]) -> tuple[int, int]:
    recent = deliveries[:DELIVERY_COUNT]
    return sum(received > promised for received, promised in recent), len(recent)


def budget_exceeded(used: Decimal | None, limit: Decimal) -> bool:
    return used is not None and used > limit


def stock_runs_out(
    available: Decimal,
    usage: Decimal,
    usage_days: int,
    today: date,
    next_delivery: date,
) -> bool:
    wait = (next_delivery - today).days
    return wait > 0 and usage > ZERO and max(available, ZERO) * usage_days < usage * wait


def forecast_above_plan(forecast_qty: Decimal | None, planned: Decimal) -> bool:
    return forecast_qty is not None and forecast_qty > planned
