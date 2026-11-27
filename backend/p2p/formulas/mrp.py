"""MRP arithmetic: explode the plan down the bills of materials, net each item, size the lot and offset the lead time.

Pure: no database, no clock, no money. Every input is a row the caller read and every output is a row the caller stores,
so a run can be replayed exactly against the data it used. The rules:

* a plan row is demand for a finished item at the date it is needed;
* a MAKE item's planned quantity (not its gross) becomes demand for its components, at the date the item must be
  *ordered* (its need date less its lead time), so the explosion walks back up the calendar;
* an item is netted once, after every parent has claimed it: items are processed in low-level-code order, which is
  exactly the rule that makes a shared component appear once in the result;
* cover is usable stock plus acknowledged incoming that arrives by the need date, less the safety stock that must stay
  on the shelf: `net = max(0, gross + safety - on_hand - incoming)`;
* lot for lot, but never below the item's minimum lot;
* order by the need date less the lead time, counted in working days of the business calendar.

Two kinds of bill of materials, told apart by data (`ItemFacts.batch_size`), never by the business:

* an **assembly bill** is written per unit of the parent (`qty_per` pieces of a component per pump), and a planned
  quantity is any number of units;
* a **formula bill** is written per batch of the parent (`qty_per` kilograms of flour per 250 kg dough batch), and a
  planned quantity is a whole number of batches. `batch_size` is what one batch holds before the process loses its
  `yield_pct` to baking, filling or trimming, so one batch gives `batch_size x yield%` good units; the plan is rounded
  up to whole batches of good output and every component is claimed once per batch started.
"""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation

from p2p.formulas.calendar import BusinessCalendar

QTY = Decimal("0.0001")


def quantity(value: Decimal | int | str | None) -> Decimal:
    """A quantity as the database keeps it: four places, half up, never None."""
    if value is None:
        return Decimal("0.0000")
    try:
        return Decimal(value).quantize(QTY, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return Decimal("0.0000")


@dataclass(frozen=True)
class Demand:
    """One requirement: an item to have, a quantity, and the date it is needed."""

    item: str
    qty: Decimal
    need_date: date
    parent: str | None = None  # what claimed it (a MAKE item), None when the plan did
    order_no: str | None = None  # the plan row or production order it came from


@dataclass(frozen=True)
class BomPart:
    parent: str
    component: str
    qty_per: Decimal
    scrap_pct: Decimal = Decimal("0")
    uom: str | None = None

    def required_for(self, qty: Decimal) -> Decimal:
        """How much of the component `qty` of the parent needs, scrap included (an assembly bill, or one batch)."""
        return quantity(qty * self.qty_per * (Decimal(1) + self.scrap_pct / Decimal(100)))

    def required_for_batches(self, batches: Decimal) -> Decimal:
        """How much of the component the batches started need: the same arithmetic, named for a formula bill."""
        return self.required_for(batches)


@dataclass(frozen=True)
class ItemFacts:
    code: str
    uom: str = "NOS"
    make_or_buy: str = "buy"
    lead_days: int = 0
    lot_size_min: Decimal = Decimal("0")
    low_level: int = 0
    # a formula item: what one batch holds, and the share of it the process turns into good units. Zero is an item
    # made to an assembly bill (or bought), netted and exploded per unit as before.
    batch_size: Decimal = Decimal("0")
    yield_pct: Decimal = Decimal("100")

    @property
    def formula(self) -> bool:
        return self.batch_size > 0

    @property
    def good_per_batch(self) -> Decimal:
        """The good units one batch gives: what the process holds less the share it loses."""
        if not self.formula:
            return Decimal("0")
        return quantity(self.batch_size * self.yield_pct / Decimal(100))


@dataclass(frozen=True)
class Bucket:
    """What the store and the suppliers already provide for one item, as of the run."""

    on_hand: Decimal = Decimal("0")  # usable only: quarantine and blocked never cover a need
    incoming: Decimal = Decimal("0")  # acknowledged orders that arrive by the need date
    safety: Decimal = Decimal("0")


@dataclass
class Planned:
    item: str
    level: int
    need_date: date
    gross: Decimal
    on_hand: Decimal
    incoming: Decimal
    safety: Decimal
    net: Decimal
    planned_qty: Decimal
    order_by: date
    make_or_buy: str
    pegged_parent: str | None
    pegged_order_no: str | None
    uom: str
    lead_days: int
    batches: Decimal = Decimal("0")  # whole batches a formula item starts; the planned quantity itself otherwise


def net_requirement(gross: Decimal, on_hand: Decimal, incoming: Decimal, safety: Decimal) -> Decimal:
    """What is still missing once the shelf, the incoming orders and the safety stock are counted."""
    missing = quantity(gross) + quantity(safety) - quantity(on_hand) - quantity(incoming)
    return quantity(max(missing, Decimal("0")))


def planned_quantity(
    net: Decimal,
    lot_size_min: Decimal,
    batch_size: Decimal = Decimal("0"),
    yield_pct: Decimal = Decimal("100"),
) -> Decimal:
    """Lot for lot: exactly the net, unless the item is only bought in a larger minimum lot. Nothing needed, nothing
    planned: a minimum lot is a floor on an order, never an order of its own.

    A formula item is made in whole batches, so the quantity is also raised to the next whole batch of good output
    (`batch_size x yield%`): half a batch cannot be mixed.
    """
    missing = quantity(net)
    if missing <= 0:
        return Decimal("0.0000")
    wanted = quantity(max(missing, quantity(lot_size_min)))
    if batch_size <= 0:
        return wanted
    good = quantity(batch_size * yield_pct / Decimal(100))
    if good <= 0:
        raise ValueError("a formula batch must produce more than nothing")
    return quantity((wanted / good).to_integral_value(rounding=ROUND_CEILING) * good)


def batches_started(planned: Decimal, batch_size: Decimal, yield_pct: Decimal = Decimal("100")) -> Decimal:
    """The whole batches a planned quantity of a formula item takes: one batch gives `batch_size x yield%` good units.

    A planned quantity is already a whole number of batches; a ceiling keeps it exact for a quantity that is not.
    """
    if batch_size <= 0:
        return quantity(planned)
    good = quantity(batch_size * yield_pct / Decimal(100))
    if good <= 0:
        raise ValueError("a formula batch must produce more than nothing")
    return quantity((quantity(planned) / good).to_integral_value(rounding=ROUND_CEILING))


def offset(need_date: date, lead_days: int, calendar: BusinessCalendar) -> date:
    """The day the item must be ordered: `lead_days` working days before it is needed."""
    day = need_date
    left = max(int(lead_days), 0)
    while left > 0:
        day -= timedelta(days=1)
        if calendar.is_working_day(day):
            left -= 1
    return day


def indented(parts: Sequence[BomPart], items: Mapping[str, ItemFacts]) -> dict[str, list[BomPart]]:
    """Components by parent, in line order, so one parent is exploded once."""
    out: dict[str, list[BomPart]] = {}
    for part in parts:
        out.setdefault(part.parent, []).append(part)
    return out


def loop(edges: Mapping[str, Sequence[str]], start: str | None = None) -> list[str] | None:
    """The first path that comes back to where it started (`[A, B, A]`), or None.

    A bill of materials that comes round again can never be exploded, so the caller refuses it and shows the planner the
    items that make the loop. `start` asks about one item (does its bill, or a bill under it, come round?); without it
    every item is tried. Depth first with the path kept, so a large bill is walked once.
    """
    done: set[str] = set()
    for origin in [start] if start is not None else sorted(edges):
        if origin in done:
            continue
        path, on_path = [origin], {origin}
        stack: list[tuple[str, Iterator[str]]] = [(origin, iter(edges.get(origin, ())))]
        while stack:
            node, children = stack[-1]
            step = next(children, None)
            if step is None:
                stack.pop()
                path.pop()
                on_path.discard(node)
                done.add(node)
            elif step in on_path:
                return [*path[path.index(step) :], step]
            elif step not in done:
                path.append(step)
                on_path.add(step)
                stack.append((step, iter(edges.get(step, ()))))
    return None


def explode(
    plan: Sequence[Demand],
    parts: Sequence[BomPart],
    items: Mapping[str, ItemFacts],
    buckets: Mapping[str, Bucket],
    calendar: BusinessCalendar,
) -> list[Planned]:
    """Run the plan through the bills of materials and return one planned line per item, lowest level first.

    Items missing from `items` are netted as bought, with no lead time and no components, rather than silently dropped:
    a plan line that names an unknown item must still show up on the screen as a line with nothing to explode.

    A `ValueError` names the items when a bill of materials loops: only a made item is exploded, so only its bill can
    come round again.

    A formula item (`ItemFacts.batch_size` above zero) is planned in whole batches of good output, and its components
    are claimed once per batch; every other item keeps the per-unit arithmetic above.
    """
    children = indented(parts, items)
    gross: dict[str, Decimal] = {}
    need: dict[str, date] = {}
    peg: dict[str, tuple[str | None, str | None]] = {}

    def claim(item: str, qty: Decimal, on: date, parent: str | None, order_no: str | None) -> None:
        gross[item] = quantity(gross.get(item, Decimal("0")) + quantity(qty))
        if item not in need or on < need[item]:
            need[item] = on
        if item not in peg and (parent is not None or order_no is not None):
            peg[item] = (parent, order_no)

    for row in plan:
        claim(row.item, row.qty, row.need_date, row.parent, row.order_no)

    def facts_of(code: str) -> ItemFacts:
        return items.get(code, ItemFacts(code=code))

    circle = loop(
        {
            parent: [part.component for part in kids]
            for parent, kids in children.items()
            if facts_of(parent).make_or_buy == "make"
        }
    )
    if circle is not None:
        raise ValueError(f"the bill of materials loops: {' -> '.join(circle)}")

    planned: list[Planned] = []
    while gross:
        code = min(gross, key=lambda c: (facts_of(c).low_level, c))
        facts = facts_of(code)
        bucket = buckets.get(code, Bucket())
        gross_qty = gross.pop(code)
        net = net_requirement(gross_qty, bucket.on_hand, bucket.incoming, bucket.safety)
        qty = planned_quantity(net, facts.lot_size_min, facts.batch_size, facts.yield_pct)
        started = batches_started(qty, facts.batch_size, facts.yield_pct)
        planned.append(
            Planned(
                item=code,
                level=facts.low_level,
                need_date=need[code],
                gross=gross_qty,
                on_hand=quantity(bucket.on_hand),
                incoming=quantity(bucket.incoming),
                safety=quantity(bucket.safety),
                net=net,
                planned_qty=qty,
                order_by=offset(need[code], facts.lead_days, calendar),
                make_or_buy=facts.make_or_buy,
                pegged_parent=peg.get(code, (None, None))[0],
                pegged_order_no=peg.get(code, (None, None))[1],
                uom=facts.uom,
                lead_days=facts.lead_days,
                batches=started,
            )
        )
        need.pop(code, None)
        if facts.make_or_buy == "make" and qty > 0:
            root = planned[-1].pegged_order_no  # the plan order this branch belongs to, so a child can name it
            for part in children.get(code, []):
                # a formula bill is claimed once per batch started, an assembly bill once per unit made
                claim(part.component, part.required_for_batches(started), planned[-1].order_by, code, root)
    planned.sort(key=lambda line: (line.level, line.item))
    return planned
