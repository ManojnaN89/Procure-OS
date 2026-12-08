"""Comparing quotes: what an offer really costs, and whether a price looks too good to be true.

Plain arithmetic on the numbers in the quotes. Nothing here is a model's opinion (CLAUDE.md rule 2).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from statistics import median

from p2p.formulas.money import format_inr, round_money
from p2p.formulas.orders import quote_tax

PAISA = Decimal("0.01")


def allocate(total: Decimal, shares: Sequence[Decimal]) -> list[Decimal]:
    """Split an amount over lines in proportion to their values, to the paisa.

    The parts always add up to the amount exactly: what is left over after rounding down goes, a paisa at a time, to the
    lines with the biggest remainders (the earlier line first when two are equal). With no values to go by the amount is
    split evenly.
    """
    n = len(shares)
    if n == 0:
        return []
    total = round_money(total)
    weight = sum(shares, Decimal(0))
    raw = [total / n] * n if weight <= 0 else [total * s / weight for s in shares]
    parts = [r.quantize(PAISA, rounding=ROUND_DOWN) for r in raw]
    left = int((total - sum(parts, Decimal(0))) / PAISA)
    order = sorted(range(n), key=lambda i: (-(raw[i] - parts[i]), i))
    for i in order[:left]:
        parts[i] += PAISA
    return parts


def delivered_charges(*charges: Decimal | None) -> Decimal:
    """What a quote adds to the goods to get them to our door and ready to use: freight, packing, insurance and one-off
    charges such as tooling, all in full (a missing charge is nothing)."""
    return round_money(sum((c for c in charges if c), Decimal(0)))


def one_off_per_unit(
    amount: Decimal, quantities: Sequence[tuple[Decimal, str | None]]
) -> tuple[Decimal, Decimal] | None:
    """A one-off charge spread over the quantity bought, as (amount per unit, quantity): only when there is a charge,
    a quantity above zero and every item is counted in the same unit (otherwise there is no honest per-unit figure)."""
    units = {unit for _, unit in quantities}
    total = sum((q for q, _ in quantities), Decimal(0))
    if amount <= 0 or total <= 0 or len(units) != 1:
        return None
    return (amount / total).quantize(PAISA, rounding=ROUND_HALF_UP), total


def terms_worth(
    total: Decimal, days: int | None, shortest_days: int | None, annual_rate_pct: Decimal
) -> Decimal | None:
    """What a quote's payment credit is worth against the shortest credit on offer, at the company's cost of money: the
    total times the extra days over 365 times the yearly rate. None when the quote states no credit (an unstated term is
    not zero days)."""
    if days is None or shortest_days is None:
        return None
    return round_money(total * Decimal(days - shortest_days) / 365 * annual_rate_pct / 100)


def factor_points(weights: Sequence[Decimal], marks: Sequence[Decimal], score: Decimal) -> list[Decimal]:
    """Each factor's share of a weighted score, to one decimal, adding up to the score exactly (the leftover tenths after
    rounding down go to the biggest remainders, the earlier factor first when two are equal)."""
    tenth = Decimal("0.1")
    total_weight = sum(weights, Decimal(0))
    if total_weight <= 0:
        return [Decimal(0).quantize(tenth) for _ in weights]
    raw = [w * m / total_weight * 100 for w, m in zip(weights, marks, strict=True)]
    parts = [r.quantize(tenth, rounding=ROUND_DOWN) for r in raw]
    left = max(0, int((score - sum(parts, Decimal(0))) / tenth))
    for i in sorted(range(len(raw)), key=lambda i: (-(raw[i] - parts[i]), i))[:left]:
        parts[i] += tenth
    return parts


@dataclass(frozen=True)
class Landed:
    value: Decimal  # quantity times the net price
    charges: Decimal  # this line's share of the quote's freight, packing, insurance and one-off charges
    tax: Decimal
    total: Decimal


def landed_cost(value: Decimal, charges: Decimal, gst_rate: Decimal) -> Landed:
    """What a line costs to get to our door: its price, its share of the freight and packing, and the GST on both.

    The charges carry the rate of the goods they travel with (an approximation of the order's rule, which takes the
    highest rate among the goods).
    """
    tax = quote_tax(value, charges, gst_rate)
    return Landed(value, charges, tax, value + charges + tax)


def gap_pct(price: Decimal, reference: Decimal) -> Decimal | None:
    """How far above the reference a price is, in percent to two places (negative when it is below)."""
    if reference <= 0:
        return None
    return ((price - reference) / reference * 100).quantize(PAISA, rounding=ROUND_HALF_UP)


def price_questions(
    price: Decimal, last_price: Decimal | None, other_prices: Sequence[Decimal], threshold_pct: Decimal
) -> list[str]:
    """Reasons to ask the supplier before trusting a price: it is far below what the others offer or what we paid last.

    A price far below the rest is more often a mistake (a wrong unit, a missing item) than a bargain, so it is a question
    for a person and is never awarded without one. A threshold of zero switches the check off.
    """
    if threshold_pct <= 0:
        return []
    out: list[str] = []
    if other_prices:
        mid = Decimal(median(other_prices))
        gap = gap_pct(price, mid)
        if gap is not None and gap <= -threshold_pct:
            out.append(f"{-gap}% below the other quotes (median {format_inr(mid)})")
    if last_price is not None:
        gap = gap_pct(price, last_price)
        if gap is not None and gap <= -threshold_pct:
            out.append(f"{-gap}% below the last price paid ({format_inr(last_price)})")
    return out
