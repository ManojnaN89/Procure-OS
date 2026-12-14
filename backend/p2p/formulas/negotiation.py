"""The negotiation brief of a quoted line (task 11b.2, block 6): its figures, all worked out here.

The lowest counting offer for the whole quantity (L1) is compared with each reference: the last price paid for the
item at the place (with the threshold rule's minimum sources set to 1) and the market, the lowest counting benchmark.
Each is tested with the price-gap test (formulas/price_gap.py) with L1 in the place of the contract price: the gap is
per unit (4 places), the gap percent is on L1's price (4 places), the saving on the line's quantity (paise, half up).
A reference that passes every threshold triggers the brief. The target price is the lowest triggering reference (half
up to paise) and the saving at target = (L1 - target) x quantity (paise, half up). No trigger, no brief.
"""

from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from p2p.formulas import price_gap

PAISE = Decimal("0.01")


@dataclass(frozen=True)
class Reference:
    kind: str  # last_paid, market or quote (a plan's basis may also be cost_recipe: the buyer took the suggestion)
    price: Decimal
    on: date | None
    ref: str  # the order number, the benchmark's source name, or the supplier's name
    ref_id: int | None = None  # the benchmark id
    code: str | None = None  # the supplier's code, for a quote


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


# ---- the negotiation tab (owner, 12 Dec; target N-a, 14 Dec): ask, target and walk-away, and the figures beside each quote
# Every price here is per unit, net (after discount, without freight or packing, before GST). A round sends one price:
# the last price paid in round 1, the target in the final round (best and final). The walk-away is never sent.
# The target is the lowest of the candidates that exist (N-a): the last price paid plus the tolerance, the lowest
# counting market benchmark plus the tolerance, and the best other quote that passed the must-haves (as it stands).
# A tie goes to the earlier kind in KINDS.
# The walk-away is take-it-or-leave-it, the most we will pay (manager, 14 Dec): the last price paid plus the walk-away
# percent (no last price: the target plus it), never below the target. The buyer may set it anywhere from the target up
# (there is no upper limit: the request's estimate is usually the last price paid itself). The best offer is a separate figure: the savings and "above target"
# are measured on it, and a supplier is told Award, Can award or Drop by where its price stands against the two.

ONE_PLACE = Decimal("0.1")
KINDS = ("last_paid", "market", "quote")  # also the order a tie is settled in


@dataclass(frozen=True)
class Plan:
    ask: Decimal | None  # the last price paid; None for an item never bought here
    target: Decimal  # the lowest candidate
    walk_away: Decimal  # the most we will pay: the buyer's figure, else the default
    best: Decimal  # the best net offer now
    basis: Reference | None = None  # the candidate that set the target
    default_walk_away: Decimal | None = None  # what the walk-away is without the buyer's figure
    buyer_set: bool = False  # the walk-away is the buyer's figure


def candidate_price(c: Reference, tolerance_pct: Decimal) -> Decimal:
    """A candidate's target: our own references take the tolerance, a quote stands as quoted. To the paisa, half up."""
    if c.kind not in KINDS:
        raise ValueError(f"unknown candidate {c.kind}")
    return _paise(c.price if c.kind == "quote" else c.price * (1 + tolerance_pct / 100))


def lowest(candidates: list[Reference], tolerance_pct: Decimal) -> tuple[Decimal, Reference] | None:
    """The target and the candidate that set it, or None when there is none."""
    usable = [c for c in candidates if c.price > 0]
    if not usable:
        return None
    best = min(usable, key=lambda c: (candidate_price(c, tolerance_pct), KINDS.index(c.kind)))
    return candidate_price(best, tolerance_pct), best


@dataclass(frozen=True)
class Standing:
    """Where one net price stands against the target."""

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


def net_unit(value: Decimal, qty: Decimal) -> Decimal:
    """A quote line's net price a unit: after its discount, without freight or packing (the basis of the last price paid,
    the target and the walk-away; freight counts once for a supplier's order, in the award plan), to the paisa half up."""
    return landed_unit(value, Decimal(0), qty)


def _percent(value: str | None, default: Decimal) -> Decimal:
    try:
        got = Decimal(str(value)) if value not in (None, "") else default
    except ArithmeticError:
        return default
    return got if got.is_finite() and 0 <= got <= 100 else default


def tolerance(value: str | None, default: Decimal = Decimal(2)) -> Decimal:
    """The company's tolerance over the last price paid, in percent (the setting `negotiation_tolerance_pct`)."""
    return _percent(value, default)


def walk_away_pct(value: str | None, default: Decimal = Decimal(5)) -> Decimal:
    """The company's walk-away over the last price paid, in percent (the setting `negotiation_walk_away_pct`)."""
    return _percent(value, default)


def last_paid_max_days(value: str | None, default: int = 90) -> int:
    """How old the last price paid may be before the tab warns of it (the setting `negotiation_last_paid_max_days`)."""
    try:
        got = int(str(value)) if value not in (None, "") else default
    except ValueError:
        return default
    return got if got > 0 else default


def last_paid_age(paid_on: date, today: date) -> int:
    """Whole days since the last price was paid."""
    return (today - paid_on).days


def aged(age_days: int, max_days: int) -> bool:
    """Older than the limit: exactly the limit is not yet old (90 days is fine, 91 is not)."""
    return age_days > max_days


def default_walk_away(last_paid: Decimal | None, target: Decimal | None, pct: Decimal) -> Decimal | None:
    """The most we will pay with no figure from the buyer: the last price paid plus `pct` (the target plus it when
    nothing was paid; None with neither), to the paisa half up. Never below the target."""
    base = last_paid if last_paid is not None and last_paid > 0 else target
    if base is None:
        return None
    got = _paise(base * (1 + pct / 100))
    return max(got, target) if target is not None else got


def walk_away_problem(price: Decimal, target: Decimal) -> str | None:
    """Why the buyer's walk-away cannot stand, or None: it is never below the target; there is no upper limit."""
    if price != price.quantize(PAISE):
        return "paise"
    if price < target:
        return "below_target"
    return None


@dataclass(frozen=True)
class Taken:
    """The target and walk-away a buyer took from a cost recipe for the item (sourcing/cost_suggestion.py `apply`)."""

    target: Decimal
    walk_away: Decimal
    on: date


def plan(  # noqa: PLR0913 - the company's two percents and the line's own figures
    best_net: Decimal,
    tolerance_pct: Decimal,
    candidates: list[Reference],
    *,
    walk_pct: Decimal = Decimal(5),
    chosen: Decimal | None = None,
    taken: Taken | None = None,
) -> Plan | None:
    """The ask is the last price paid (when there is one), the target the lowest candidate, the walk-away the buyer's
    figure (`chosen`) while it is not below the target, else the default. A suggestion the buyer took from the item's
    cost recipe (`taken`) is the target and the default walk-away instead of the candidates and the percent. None when no
    candidate exists and nothing was taken."""
    if best_net <= 0:
        raise ValueError("prices must be above zero")
    got = lowest(candidates, tolerance_pct)
    if taken is not None:
        target, basis = _paise(taken.target), Reference("cost_recipe", _paise(taken.target), taken.on, "cost recipe")
    elif got is None:
        return None
    else:
        target, basis = got
    paid = next((c.price for c in candidates if c.kind == "last_paid" and c.price > 0), None)
    ask = _paise(paid) if paid is not None else None
    default = max(_paise(taken.walk_away), target) if taken is not None else default_walk_away(ask, target, walk_pct)
    assert default is not None  # a target exists
    buyer = chosen is not None and walk_away_problem(_paise(chosen), target) is None
    walk = _paise(chosen) if buyer and chosen is not None else default
    return Plan(ask, target, walk, _paise(best_net), basis, default, buyer)


def ask_for_round(p: Plan, final: bool) -> Decimal | None:
    """The one price a round sends (manager, 14 Dec): the last price paid, and in the final round (best and final) the
    target. None when round 1 has no last price paid to send."""
    return p.target if final else p.ask


@dataclass(frozen=True)
class RoundAsk:
    """What one item asks of a supplier in a round: a price, and which kind of ask it is."""

    price: Decimal | None  # None: "your best and final price", no figure
    kind: str  # last_paid, target or best_final
    reveals_target: bool  # the price sent is the target itself


ASK_KINDS = ("last_paid", "target", "best_final")


def figure_may_be_sent(p: Plan) -> bool:
    """The target may be named to a supplier only when it comes from our own references (the last price paid or the
    market): a target that is another supplier's quote is that supplier's price (owner rule: never reveal it)."""
    return p.basis is None or p.basis.kind != "quote"


def round_ask(p: Plan | None, final: bool) -> RoundAsk:
    """The ask of one item (owner, 14 Dec): round 1 the last price paid, the final round the target. An item never bought
    here has no last price paid: it goes straight to one best-and-final ask at the target, in whatever round it is
    first asked. With no target, or a target that is another supplier's quote, it asks for the best and final price
    with no figure."""
    if p is None or (p.ask is None or final) and not figure_may_be_sent(p):
        return RoundAsk(None, "best_final", False)
    if p.ask is None:
        return RoundAsk(p.target, "best_final", True)
    if final:
        return RoundAsk(p.target, "target", True)
    return RoundAsk(p.ask, "last_paid", False)


TICKED_SUPPLIERS = 3  # the lead and the next two cheapest that replied


def default_ticks(quotes: list[tuple[str, Decimal]], count: int = TICKED_SUPPLIERS) -> list[str]:
    """The suppliers ticked by default for an item: the lowest net prices (code, price), ties to the earlier code."""
    return [code for code, _ in sorted(quotes, key=lambda q: (_paise(q[1]), q[0]))[:count]]


OUTCOMES = {"award": "Award", "can_award": "Can award", "drop": "Drop"}


def outcome(price: Decimal, target: Decimal, walk_away: Decimal) -> str:
    """What to do with a supplier's latest net price once the final round has answered: at or below the target,
    award; above it but within the walk-away, can award; above the walk-away, drop (the key of OUTCOMES)."""
    price = _paise(price)
    if price <= _paise(target):
        return "award"
    return "can_award" if price <= _paise(walk_away) else "drop"


def next_supplier(others: list[tuple[str, Decimal]]) -> tuple[str, Decimal] | None:
    """The supplier to go to when one is dropped: the lowest latest net price of the other eligible suppliers
    (code, price), ties to the earlier code; None when there is no other."""
    return min(others, key=lambda o: (_paise(o[1]), o[0]), default=None)


def standing(price: Decimal, target: Decimal, qty: Decimal) -> Standing:
    gap = _paise(price - target)
    return Standing(gap, pct_of(gap, target), _paise(gap * qty))


def saving_at_target(p: Plan, qty: Decimal) -> Decimal:
    """What reaching the target saves against the best offer now, (best offer - target) x quantity; nothing when the
    best offer is inside the target already. The walk-away is the most we will pay, not what we would pay now."""
    return max(_paise((p.best - p.target) * qty), Decimal("0.00"))


def saving_at_ask(p: Plan, qty: Decimal) -> Decimal | None:
    """What getting the ask (the last price paid) would save against the best offer now; None with no ask."""
    if p.ask is None:
        return None
    return max(_paise((p.best - p.ask) * qty), Decimal("0.00"))


def above_target(p: Plan) -> bool:
    return p.best > p.target


def move(first: Decimal, now: Decimal, qty: Decimal) -> Move:
    delta = _paise(now - first)
    return Move(delta, pct_of(delta, first), _paise(delta * qty))


def tiles(items: list[ItemFigures]) -> Tiles:
    """The four boxes' sums over the items still above their target (an item inside it adds nothing). The best offers
    are the offers themselves, and the saving is (best offer - target) x quantity: the walk-away does not enter."""
    open_items = [i for i in items if above_target(i.plan)]
    best = sum((i.plan.best * i.qty for i in open_items), Decimal(0))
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
