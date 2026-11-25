"""Consolidation at sourcing (WP10, step A11.0): what one order or several, and one delivery or several, cost.

Plain arithmetic on approved request lines for one item, supplier and place (planning/handoff/p1-consolidation-design.md
§3). A model never computes any of these figures (CLAUDE.md rule 2); the buyer confirms the option a person chooses.

Which lines may be merged at all (urgent, contract, single-source, touchless, no supplier, no price) is decided before
the engine runs, in the sourcing service; this module trusts the candidates it is given and compares the five options:

* A - one order and one delivery per line, on its own need date (what happens today);
* B - one order, one delivery on the earliest need date, carrying every line;
* C - one order, one delivery on each distinct need date;
* D - one order, deliveries grouped where need dates lie within `group_days` of the group's first date;
* X - one order, one delivery on the latest need date; infeasible unless every need date is the same.

The price is the break for the whole order quantity, so 210 units get the 200+ break on every option; holding cost is
charged on calendar days early at that price, summed at full precision and rounded to the paise once per option.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from p2p.formulas.money import format_qty, round_money, to_decimal
from p2p.formulas.words import count

ZERO = Decimal("0.00")
CODES = ("A", "B", "C", "D", "X")
_ORDER = {code: i for i, code in enumerate(CODES)}  # A < B < C < D on an otherwise equal total
_DAYS_IN_YEAR = Decimal(365)
_PERCENT = Decimal(100)


@dataclass(frozen=True)
class Candidate:
    """One approved request line that may be merged. `unit_price` is the price it would buy at alone, kept for the
    proposal record; every option is priced from the same break schedule."""

    request_no: str
    line_no: int
    qty: Decimal
    need_by: date
    unit_price: Decimal
    shelf_life_days: int | None = None
    cost_centre: str | None = None
    gl_code: str | None = None


@dataclass(frozen=True)
class PriceBasis:
    """The supplier's price breaks and freight lane, and how soon the goods can arrive."""

    breaks: tuple[tuple[Decimal, Decimal], ...]  # (min_qty, price), any order
    freight_per_delivery: Decimal | None  # None = unknown, so freight is counted as nothing
    freight_included: bool  # the price already carries the freight
    lead_days: int  # working days from today
    earliest_delivery: date


@dataclass(frozen=True)
class Costs:
    """The figures that decide the comparison. `moq`, `pack_size`, `location` and `supplier_problem` are group facts:
    the group is one item at one place with one supplier, so one value each."""

    ordering_cost_per_po: Decimal
    holding_pct_pa: Decimal
    group_days: int
    storage_capacity: Decimal | None = None  # None = no limit
    budget_blocked_dates: frozenset[date] = frozenset()  # a day in a month whose allocation has no room
    moq: Decimal | None = None
    pack_size: Decimal | None = None
    supplier_problem: str | None = None  # why the supplier cannot be used, already checked by the service
    location: str | None = None  # the delivery place's name, for the words only


@dataclass(frozen=True)
class DeliveryLine:
    request_no: str
    line_no: int
    qty: Decimal
    need_by: date
    shelf_life_days: int | None = None
    cost_centre: str | None = None
    gl_code: str | None = None


@dataclass(frozen=True)
class Delivery:
    date: date
    lines: tuple[DeliveryLine, ...]

    @property
    def qty(self) -> Decimal:
        return sum((line.qty for line in self.lines), ZERO)


@dataclass(frozen=True)
class Option:
    code: str
    deliveries: tuple[Delivery, ...]
    pos: int  # how many purchase orders the option makes
    order_qty: Decimal
    goods: Decimal
    freight: Decimal
    ordering: Decimal
    holding: Decimal
    total: Decimal
    saving: Decimal | None  # None for A, which the others are compared with
    freight_unknown: bool
    reasons: tuple[str, ...]  # empty when feasible

    @property
    def feasible(self) -> bool:
        return not self.reasons


@dataclass(frozen=True)
class Evaluation:
    options: dict[str, Option]  # A, B, C, D, X in that order, every figure and reason
    recommended: str | None  # None when no option is feasible
    saving: Decimal | None  # what the recommended option saves on A; None when A is recommended

    @property
    def recommended_option(self) -> Option | None:
        return None if self.recommended is None else self.options[self.recommended]


def price_at(breaks: Sequence[tuple[Decimal, Decimal]], qty: Decimal) -> Decimal:
    """The price for the whole order quantity: the break with the highest minimum at or below `qty` (a break exactly at
    `qty` counts). Below every break the lowest break's price applies."""
    rows = [(to_decimal(min_qty), i, to_decimal(price)) for i, (min_qty, price) in enumerate(breaks)]
    if not rows:
        raise ValueError("a price needs at least one break")
    wanted = to_decimal(qty)
    eligible = [row for row in rows if row[0] <= wanted]
    if eligible:  # the highest minimum; a later row wins on an equal minimum
        return max(eligible)[2]
    lowest = min(row[0] for row in rows)
    return max(row for row in rows if row[0] == lowest)[2]


# ---- deliveries per option (§3.2) ---------------------------------------------------------------


def deliveries(code: str, candidates: Sequence[Candidate], *, group_days: int) -> tuple[Delivery, ...]:
    """The deliveries of one option: their dates and the request lines each carries, earliest date first."""
    ordered = _ordered(candidates)
    if not ordered:
        raise ValueError("a group needs at least one line")
    if code not in CODES:
        raise ValueError(f"unknown option {code}: use one of {', '.join(CODES)}")
    groups: list[tuple[date, tuple[int, ...]]]
    if code == "A":
        groups = [(candidate.need_by, (i,)) for i, candidate in enumerate(ordered)]
    elif code == "B":
        groups = [(ordered[0].need_by, tuple(range(len(ordered))))]
    elif code == "C":
        groups = [(day, _at(ordered, day)) for day in _dates(ordered)]
    elif code == "D":
        groups = _grouped(ordered, group_days)
    else:
        groups = [(ordered[-1].need_by, tuple(range(len(ordered))))]
    return tuple(Delivery(day, tuple(_line(ordered[i]) for i in indexes)) for day, indexes in groups)


def _ordered(candidates: Sequence[Candidate]) -> list[Candidate]:
    return sorted(candidates, key=lambda c: (c.need_by, c.request_no, c.line_no))


def _dates(ordered: Sequence[Candidate]) -> list[date]:
    return sorted({c.need_by for c in ordered})


def _at(ordered: Sequence[Candidate], day: date) -> tuple[int, ...]:
    return tuple(i for i, c in enumerate(ordered) if c.need_by == day)


def _line(candidate: Candidate) -> DeliveryLine:
    return DeliveryLine(
        candidate.request_no,
        candidate.line_no,
        candidate.qty,
        candidate.need_by,
        candidate.shelf_life_days,
        candidate.cost_centre,
        candidate.gl_code,
    )


def _grouped(ordered: Sequence[Candidate], group_days: int) -> list[tuple[date, tuple[int, ...]]]:
    """Option D: from the earliest ungrouped date, group every date within `group_days` of it and deliver on it."""
    groups: list[tuple[date, tuple[int, ...]]] = []
    anchor: date | None = None
    for day in _dates(ordered):
        if anchor is None or (day - anchor).days > group_days:
            groups.append((day, ()))
            anchor = day
        groups[-1] = (groups[-1][0], (*groups[-1][1], *_at(ordered, day)))
    return groups


# ---- money and feasibility (§3.3, §3.4) ---------------------------------------------------------


def _option(code: str, candidates: Sequence[Candidate], basis: PriceBasis, costs: Costs) -> Option:
    plan = deliveries(code, candidates, group_days=costs.group_days)
    order_qty = sum((candidate.qty for candidate in candidates), ZERO)
    pos = len(plan) if code == "A" else 1  # A orders each line on its own
    goods = ZERO
    holding_raw = ZERO
    for delivery in plan:
        price = price_at(basis.breaks, delivery.qty if code == "A" else order_qty)
        early_price = price * costs.holding_pct_pa / _PERCENT / _DAYS_IN_YEAR
        for line in delivery.lines:
            goods += round_money(line.qty * price)
            early = max(0, (line.need_by - delivery.date).days)  # a late delivery holds nothing, it is short
            holding_raw += line.qty * Decimal(early) * early_price
    freight_unknown = not basis.freight_included and basis.freight_per_delivery is None
    freight = (
        ZERO
        if basis.freight_included or basis.freight_per_delivery is None
        else round_money(Decimal(len(plan)) * basis.freight_per_delivery)
    )
    ordering = round_money(Decimal(pos) * costs.ordering_cost_per_po)
    holding = round_money(holding_raw)
    po_qtys = [delivery.qty for delivery in plan] if code == "A" else [order_qty]
    return Option(
        code=code,
        deliveries=plan,
        pos=pos,
        order_qty=order_qty,
        goods=goods,
        freight=freight,
        ordering=ordering,
        holding=holding,
        total=goods + freight + ordering + holding,
        saving=None,
        freight_unknown=freight_unknown,
        reasons=tuple(_reasons(plan, po_qtys, basis, costs)),
    )


def _reasons(plan: Sequence[Delivery], po_qtys: Sequence[Decimal], basis: PriceBasis, costs: Costs) -> list[str]:
    """Everything that makes an option impossible, in the order the design lists it (empty when feasible). A's MOQ and
    pack are judged on each of its orders, the other options on their one order."""
    out: list[str] = []
    if plan[0].date < basis.earliest_delivery:
        out.append(
            f"cannot be delivered before {_day(basis.earliest_delivery)} "
            f"({count(basis.lead_days, 'working day')} from today)"
        )
    for delivery in plan:
        for line in delivery.lines:
            late = (delivery.date - line.need_by).days
            if late > 0:
                out.append(f"delivers {count(late, 'day')} after the {_day(line.need_by)} line is needed")
    if costs.moq is not None:
        short = next((qty for qty in po_qtys if qty < to_decimal(costs.moq)), None)
        if short is not None:
            out.append(f"{format_qty(short)} is below the minimum order of {format_qty(costs.moq)}")
    if costs.pack_size is not None and to_decimal(costs.pack_size) > 0:
        pack = to_decimal(costs.pack_size)
        odd = next((qty for qty in po_qtys if qty % pack), None)
        if odd is not None:
            out.append(f"not a whole number of packs of {format_qty(pack)}")
    if costs.storage_capacity is not None:
        out.extend(_capacity_reasons(plan, to_decimal(costs.storage_capacity), costs.location))
    for delivery in plan:
        for line in delivery.lines:
            early = (line.need_by - delivery.date).days
            if line.shelf_life_days is not None and early > line.shelf_life_days:
                out.append(
                    f"{_day(delivery.date)} is {count(early, 'day')} before the {_day(line.need_by)} need; "
                    f"the item keeps {count(line.shelf_life_days, 'day')}"
                )
    out.extend(_budget_reasons(plan, costs))
    if costs.supplier_problem:
        out.append(costs.supplier_problem)
    return out


def _capacity_reasons(plan: Sequence[Delivery], capacity: Decimal, location: str | None) -> list[str]:
    """What the store would be holding beyond the capacity at each delivery date: lines not needed yet."""
    out: list[str] = []
    place = f" at {location}" if location else ""
    for delivery in plan:
        held = sum(
            (
                line.qty
                for previous in plan
                if previous.date <= delivery.date
                for line in previous.lines
                if line.need_by > delivery.date
            ),
            ZERO,
        )
        if held > capacity:
            out.append(
                f"holds {format_qty(held)}{place} on {_day(delivery.date)}; the store takes {format_qty(capacity)}"
            )
    return out


def _budget_reasons(plan: Sequence[Delivery], costs: Costs) -> list[str]:
    blocked = {(day.year, day.month) for day in costs.budget_blocked_dates}
    out: list[str] = []
    seen: set[tuple[int, int]] = set()
    for delivery in plan:
        month = (delivery.date.year, delivery.date.month)
        if month in blocked and month not in seen:
            seen.add(month)
            who = delivery.lines[0].cost_centre or "the cost centre"
            out.append(f"{who} has no budget left in {delivery.date:%B} (block policy)")
    return out


def _day(day: date) -> str:
    return f"{day.day} {day:%b}"


# ---- the recommendation (§3.5) and how the option table is read ---------------------------------


def evaluate(candidates: Sequence[Candidate], price: PriceBasis, costs: Costs) -> Evaluation:
    """Every option with its figures and reasons, and the cheapest feasible one (A when separate orders genuinely are)."""
    if not candidates:
        raise ValueError("a group needs at least one line")
    options = {code: _option(code, candidates, price, costs) for code in CODES}
    total_a = options["A"].total
    options = {
        code: replace(option, saving=None if code == "A" else total_a - option.total)
        for code, option in options.items()
    }
    feasible = [option for option in options.values() if option.feasible]
    recommended = min(feasible, key=rank).code if feasible else None
    saving = None if recommended in (None, "A") else total_a - options[recommended].total
    return Evaluation(options=options, recommended=recommended, saving=saving)


def rank(option: Option) -> tuple[Decimal, int, int, int]:
    """The order the options are compared in: cheapest, then fewer orders, fewer deliveries, and A < B < C < D (X never
    ties ahead of them). Public so a caller that adds a rule of its own (the approval band, A11.3) picks the same way."""
    return option.total, option.pos, len(option.deliveries), _ORDER[option.code]
