"""The negotiation brief of a quoted line (task 11b.2, block 6): its figures, all worked out here.

The lowest counting offer for the whole quantity (L1) is compared with each reference: the last price paid for the
item at the place (with the threshold rule's minimum sources set to 1) and the market, the lowest counting benchmark.
Each is tested with the price-gap test (formulas/price_gap.py) with L1 in the place of the contract price: the gap is
per unit (4 places), the gap percent is on L1's price (4 places), the saving on the line's quantity (paise, half up).
A reference that passes every threshold triggers the brief. The target price is the lowest triggering reference (half
up to paise) and the saving at target = (L1 - target) x quantity (paise, half up). No trigger, no brief.
"""

import re
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from p2p.formulas import price_gap

PAISE = Decimal("0.01")


@dataclass(frozen=True)
class Reference:
    kind: str  # last_paid or market
    price: Decimal
    on: date | None
    ref: str  # the order number, or the benchmark's source name
    ref_id: int | None = None  # the benchmark id


@dataclass(frozen=True)
class Trigger:
    reference: Reference
    gap: price_gap.Gap


@dataclass(frozen=True)
class Brief:
    triggers: list[Trigger]
    target: Decimal
    saving_at_target: Decimal


def _paise(value: Decimal) -> Decimal:
    return value.quantize(PAISE, rounding=ROUND_HALF_UP)


def brief(
    l1: Decimal,
    qty: Decimal,
    rule: price_gap.ThresholdRule,
    *,
    last_paid: Reference | None,
    markets: list[Reference],
) -> Brief | None:
    """The brief, or None when no reference triggers it."""
    triggers: list[Trigger] = []
    if last_paid is not None:
        gap = price_gap.test(l1, [last_paid.price], qty, replace(rule, min_sources=1))
        if gap.goes_ahead:
            triggers.append(Trigger(last_paid, gap))
    if markets:
        lowest = min(markets, key=lambda m: (m.price, m.ref_id or 0))
        gap = price_gap.test(l1, [m.price for m in markets], qty, rule)
        if gap.goes_ahead:
            triggers.append(Trigger(lowest, gap))
    if not triggers:
        return None
    target = _paise(min(t.reference.price for t in triggers))
    return Brief(triggers, target, _paise((l1 - target) * qty))


# ---- the negotiation tab (owner, 12 Dec): ask, target and walk-away, and the figures beside each quote -------------
# Every price here is per unit, landed (price and the quote's freight and packing, before GST). The ask is the last
# price paid and is the only number a supplier is ever sent; the target and the walk-away stay with the buyer.

ONE_PLACE = Decimal("0.1")


@dataclass(frozen=True)
class Plan:
    ask: Decimal  # the last price paid
    target: Decimal  # the last price paid plus the tolerance
    walk_away: Decimal  # the best landed offer now


@dataclass(frozen=True)
class Standing:
    """Where one landed price stands against the target."""

    gap: Decimal  # a unit, above the target (negative: inside it)
    gap_pct: Decimal | None  # on the target, one place
    gap_value: Decimal  # the gap on the quantity


@dataclass(frozen=True)
class Move:
    """What a quote changed from its first price to its price now."""

    delta: Decimal  # a unit (negative: it came down)
    pct: Decimal | None  # on the first price, one place
    value: Decimal  # on the quantity


@dataclass(frozen=True)
class ItemFigures:
    """What the summary boxes add up: one item above its target."""

    qty: Decimal
    plan: Plan


@dataclass(frozen=True)
class Tiles:
    best_offers: Decimal
    at_target: Decimal
    saving_at_target: Decimal
    above_target_pct: Decimal | None


def pct_of(part: Decimal, whole: Decimal) -> Decimal | None:
    """`part` as a percent of `whole`, one place half up; None when there is nothing to measure against."""
    if whole <= 0:
        return None
    return (part / whole * 100).quantize(ONE_PLACE, rounding=ROUND_HALF_UP)


def landed_unit(value: Decimal, charges: Decimal, qty: Decimal) -> Decimal:
    """A quote line's price a unit with its share of freight and packing, before GST, to the paisa."""
    if qty <= 0:
        raise ValueError("the quantity must be above zero")
    return _paise((value + charges) / qty)


def tolerance(value: str | None, default: Decimal = Decimal(2)) -> Decimal:
    """The company's tolerance over the last price paid, in percent (the setting `negotiation_tolerance_pct`)."""
    try:
        got = Decimal(str(value)) if value not in (None, "") else default
    except ArithmeticError:
        return default
    return got if got.is_finite() and 0 <= got <= 100 else default


def plan(last_paid: Decimal, best_landed: Decimal, tolerance_pct: Decimal) -> Plan:
    """The ask is the last price paid, the target adds the tolerance (to the paisa, half up), the walk-away is the best
    landed offer now."""
    if last_paid <= 0 or best_landed <= 0:
        raise ValueError("prices must be above zero")
    return Plan(_paise(last_paid), _paise(last_paid * (1 + tolerance_pct / 100)), _paise(best_landed))


def standing(price: Decimal, target: Decimal, qty: Decimal) -> Standing:
    gap = _paise(price - target)
    return Standing(gap, pct_of(gap, target), _paise(gap * qty))


def saving_at_target(p: Plan, qty: Decimal) -> Decimal:
    """What reaching the target saves against the walk-away; nothing when the best offer is inside it already."""
    return max(_paise((p.walk_away - p.target) * qty), Decimal("0.00"))


def saving_at_ask(p: Plan, qty: Decimal) -> Decimal:
    """What getting the ask (the last price paid) would save against the walk-away."""
    return max(_paise((p.walk_away - p.ask) * qty), Decimal("0.00"))


def above_target(p: Plan) -> bool:
    return p.walk_away > p.target


def move(first: Decimal, now: Decimal, qty: Decimal) -> Move:
    delta = _paise(now - first)
    return Move(delta, pct_of(delta, first), _paise(delta * qty))


def tiles(items: list[ItemFigures]) -> Tiles:
    """The four boxes' sums over the items still above their target (an item inside it adds nothing)."""
    open_items = [i for i in items if above_target(i.plan)]
    best = sum((i.plan.walk_away * i.qty for i in open_items), Decimal(0))
    at_target = sum((i.plan.target * i.qty for i in open_items), Decimal(0))
    saving = sum((saving_at_target(i.plan, i.qty) for i in open_items), Decimal(0))
    return Tiles(_paise(best), _paise(at_target), _paise(saving), pct_of(best - at_target, at_target))


def days_left(valid_until: date | None, on: date) -> int | None:
    """Whole days to the end of a quote's validity (it is valid on the day itself); negative once it has ended."""
    return (valid_until - on).days if valid_until else None


def suggested(
    *,
    rfq_value: Decimal,
    line_value: Decimal,
    abc_class: str | None,
    rfq_min: Decimal,
    line_min: Decimal,
) -> bool:
    """A line is worth a negotiation (N-b, N-h): an A item, a line worth the line minimum or more, or any line of an
    RFQ worth the RFQ minimum or more."""
    return abc_class == "A" or line_value >= line_min or rfq_value >= rfq_min


# ---- what a message to a supplier must not hold -----------------------------------------------------------------

_AMOUNT = re.compile(r"(?<![\w.])(?:₹|rs\.?|inr)?\s*(\d[\d,]*(?:\.\d+)?)", re.IGNORECASE)
_DOCUMENT_NO = re.compile(r"\b[A-Z][A-Za-z]*-[\w-]*\d[\w-]*")  # RFQ-2627-00067 is not an amount
_WORDS = re.compile(r"walk[\s-]?away|\b(?:our|the)\s+target\b", re.IGNORECASE)


def amounts_in(message: str) -> set[Decimal]:
    """Every number in a message as a value: commas and the rupee sign do not matter (1,75,032.00 is 175032)."""
    found: set[Decimal] = set()
    for token in _AMOUNT.findall(_DOCUMENT_NO.sub(" ", message)):
        try:
            found.add(Decimal(token.replace(",", "")))
        except ArithmeticError:
            continue
    return found


def leaks(
    message: str,
    *,
    secret_amounts: set[Decimal],
    allowed_amounts: set[Decimal],
    other_names: list[str],
) -> list[str]:
    """What the message gives away: a secret price (the target, the walk-away, another supplier's price), a secret's
    own word, or the full name of another supplier. An amount that is also allowed (the ask, a quantity) is not one."""
    problems: list[str] = []
    secrets = {_paise(a) for a in secret_amounts} - {_paise(a) for a in allowed_amounts}
    seen = {_paise(a) for a in amounts_in(message)}
    if seen & secrets:
        problems.append("a price the buyer keeps back")
    if _WORDS.search(message):
        problems.append("the words walk-away or target")
    lowered = message.lower()
    problems += [f"the name of {name}" for name in other_names if name and name.lower() in lowered]
    return problems
