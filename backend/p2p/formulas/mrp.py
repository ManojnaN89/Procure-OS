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

from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation
from fractions import Fraction
from graphlib import TopologicalSorter
from itertools import groupby
from math import lcm
from typing import Any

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


@dataclass
class PlanResult:
    lines: list[dict[str, Any]]
    exceptions: list[dict[str, Any]]


def _units(value: Decimal, quantum: Decimal) -> int:
    if not value.is_finite() or value < 0 or value % quantum:
        raise ValueError("Quantity must be a non-negative multiple of the allocation quantum")
    return int(value / quantum)


def lot_qty(
    net: Decimal,
    minimum: Decimal,
    fixed: Decimal | None,
    pack: Decimal | None,
    good_per_batch: Decimal | None,
    quantum: Decimal,
) -> Decimal:
    """Return the smallest lot that satisfies all enabled increments."""
    if not quantum.is_finite() or quantum <= 0:
        raise ValueError("Quantity quantum must be positive")
    increments = [_units(q, quantum) for q in (fixed, pack, good_per_batch) if q is not None]
    if 0 in increments:
        raise ValueError("Enabled lot increments must be positive")
    if net <= 0:
        return Decimal(0)
    multiple = lcm(1, *increments)
    wanted = int((max(net, minimum) / quantum).to_integral_value(rounding=ROUND_CEILING))
    return ((wanted + multiple - 1) // multiple * multiple) * quantum


def split_qty(qty: Decimal, shares: Sequence[Mapping[str, Any]], quantum: Decimal) -> list[dict[str, Any]]:
    """Allocate whole quanta by largest remainder, with supplier-code tie breaking."""
    if not quantum.is_finite() or quantum <= 0:
        raise ValueError("Quantity quantum must be positive")
    units = _units(qty, quantum)
    percentages = {str(row["supplier_code"]): Decimal(row["pct"]) for row in shares}
    if (
        not units
        or len(percentages) != len(shares)
        or any(not code or not pct.is_finite() or pct <= 0 for code, pct in percentages.items())
        or sum(percentages.values()) != 100
    ):
        raise ValueError("Use a positive quantity and unique positive shares totalling 100%")
    exact = {code: units * Fraction(pct) / 100 for code, pct in percentages.items()}
    floors = {code: int(share) for code, share in exact.items()}
    ranked = sorted(exact, key=lambda code: (floors[code] - exact[code], code))
    for code in ranked[: units - sum(floors.values())]:
        floors[code] += 1
    return [{"supplier_code": code, "qty": floors[code] * quantum} for code in sorted(floors) if floors[code]]


def _day(value: Any) -> date:
    return value if isinstance(value, date) else date.fromisoformat(value)


def effective_boms(boms: Sequence[dict[str, Any]], on: date) -> dict[str, dict[str, Any]]:
    selected: dict[str, dict[str, Any]] = {}
    for row in sorted(boms, key=lambda bom: (bom["parent"], bom["version"])):
        if (
            row["status"] == "active"
            and _day(row["effective_from"]) <= on
            and (row["effective_to"] is None or _day(row["effective_to"]) >= on)
        ):
            selected[row["parent"]] = row
    return selected


def _levels(edges: Mapping[str, Sequence[str]]) -> dict[str, int]:
    if circle := loop(edges):
        raise ValueError(f"the bill of materials loops: {' -> '.join(circle)}")
    parents: dict[str, set[str]] = {parent: set() for parent in edges}
    for parent, children in edges.items():
        for child in children:
            parents.setdefault(child, set()).add(parent)
    levels: dict[str, int] = {}
    for item in TopologicalSorter(parents).static_order():
        levels[item] = max((levels[parent] + 1 for parent in parents[item]), default=0)
    return levels


def _workdays(start: date, end: date, calendar: BusinessCalendar) -> int:
    if start > end:
        return -_workdays(end, start, calendar)
    return sum(calendar.is_working_day(start + timedelta(days=day)) for day in range(1, (end - start).days + 1))


@dataclass
class _Supply:
    ref: str
    qty: Decimal
    due: date
    firm: bool
    source_type: str
    components_accounted: bool
    pegs: list[dict[str, Any]]

    @property
    def reschedulable(self) -> bool:
        return self.source_type != "released_requirement"


def _advice(
    row: _Supply,
    line: dict[str, Any],
    kind: str,
    qty: Decimal,
    target: date | None,
    fence_end: date | None,
    policy: Mapping[str, Any],
    calendar: BusinessCalendar,
) -> dict[str, Any] | None:
    if not row.reschedulable or qty <= Decimal(policy.get("qty_tolerance", 0)):
        return None
    if target is not None and abs(_workdays(row.due, target, calendar)) <= policy.get("date_tolerance_workdays", 0):
        return None
    return {
        "line_no": line["line_no"],
        "item_code": line["item_code"],
        "source_ref": row.ref,
        "kind": kind,
        "qty": qty,
        "uom": line["uom"],
        "current_due_on": row.due,
        "target_due_on": target,
        "firm": row.firm,
        "inside_fence": fence_end is not None and min(row.due, target or row.due) <= fence_end,
        "policy_revision": line["policy_revision"],
    }


def _cover(
    remaining: Decimal,
    rows: Sequence[_Supply],
    target: date,
    need: date,
    *,
    late: bool,
) -> tuple[Decimal, list[tuple[_Supply, Decimal]]]:
    used = []
    for row in rows:
        cutoff = target if row.reschedulable else need
        if (row.due > cutoff) != late or (late and not row.reschedulable) or not row.qty or not remaining:
            continue
        take = min(remaining, row.qty)
        row.qty -= take
        remaining -= take
        used.append((row, take))
    return remaining, used


def _components(
    demands: dict[str, list[dict[str, Any]]],
    code: str,
    bom: Mapping[str, Any],
    total: Decimal,
    per_batch: Decimal | None,
    start: date,
    pegs: list[dict[str, Any]],
    parent_due: date,
    lead_days: int,
) -> None:
    for child in bom["parts"]:
        part = BomPart(code, child["component"], Decimal(child["qty_per"]), Decimal(child.get("scrap_pct", 0)))
        required = part.required_for(total / per_batch if per_batch else total)
        cumulated = assigned = Decimal(0)
        for peg in pegs:
            cumulated += peg["qty"]
            share = quantity(required * cumulated / total) - assigned
            assigned += share
            if share:
                demands[part.component].append(
                    {
                        **peg,
                        "qty": share,
                        "need_on": start,
                        "parent": code,
                        "parent_due": parent_due,
                        "parent_lead_days": lead_days,
                    }
                )


def _plan_item(
    code: str,
    item: Mapping[str, Any],
    bom: dict[str, Any] | None,
    stock: Mapping[str, Any],
    supply: list[_Supply],
    policy: Mapping[str, Any],
    demands: dict[str, list[dict[str, Any]]],
    result: PlanResult,
    day: date,
    calendar: BusinessCalendar,
) -> None:
    make = item["make_or_buy"] == "make"
    required = sorted(
        demands[code], key=lambda row: (_day(row["need_on"]), row["demand_ref"] or "", row["project_code"] or "")
    )
    starts = [row for row in supply if make and row.firm and not row.components_accounted]
    if make and (required or starts) and (bom is None or not bom["parts"]):
        refs = sorted({claim["demand_ref"] for claim in required if claim["demand_ref"]} | {row.ref for row in starts})
        origin = f"{', '.join(refs)} asks for " if refs else ""
        raise ValueError(
            f"{origin}{code}, which is made but has no bill of materials in force: "
            f"add its bill of materials or mark {code} as bought"
        )
    good = None
    if make and bom and bom["batch_qty"] is not None:
        good = quantity(Decimal(bom["batch_qty"]) * Decimal(bom["yield_pct"]) / 100)
        if good <= 0:
            raise ValueError(f"A formula batch for {code} must produce a positive quantity")
    buffer = policy.get("receiving_buffer_workdays", 0)
    lead = item["lead_days"]
    for row in starts:
        if good is not None and row.qty % good:
            raise ValueError(f"Firm supply {row.ref} for {code} is not a whole number of good batches")
        old_total = sum((Decimal(peg["qty"]) for peg in row.pegs), Decimal(0))
        apportioned = cumulative = Decimal(0)
        pegs = []
        for peg in row.pegs:
            cumulative += Decimal(peg["qty"])
            share = quantity(row.qty * cumulative / old_total) - apportioned
            apportioned += share
            if share:
                pegs.append({**peg, "qty": share})
        if not pegs:
            pegs = [{"demand_ref": row.ref, "project_code": None, "qty": row.qty}]
        _components(demands, code, bom or {}, row.qty, good, offset(row.due, lead, calendar), pegs, row.due, lead)

    fence = policy.get("fence_workdays")
    fence_end = calendar.add_working_days(day, fence) if fence is not None else None
    on_hand = Decimal(stock.get("usable", 0))
    safety = Decimal(stock.get("safety", 0)) if required else Decimal(0)
    gross_total = stock_used = incoming = net_total = reschedule_qty = Decimal(0)
    pegged: dict[tuple[str | None, str | None, bool], dict[str, Any]] = {}
    earliest_short = None
    portions: list[tuple[str, _Supply, Decimal, date]] = []
    firm_refs = {row.ref for row in supply if row.firm}
    shortages = []
    # Give timely supply to each date before considering reschedules for earlier shortages.
    for need, grouped in groupby(required, key=lambda row: _day(row["need_on"])):
        claims = list(grouped)
        gross = sum((row["qty"] for row in claims), Decimal(0))
        wanted = gross + (safety if not gross_total else Decimal(0))
        gross_total += gross
        used = min(on_hand, wanted)
        stock_used += used
        on_hand -= used
        target = offset(need, buffer, calendar)
        net, timely = _cover(wanted - used, supply, target, need, late=False)
        net_total += net
        incoming += sum((qty for _, qty in timely), Decimal(0))
        portions.extend(("push_out", row, qty, target) for row, qty in timely)
        shortages.append((need, target, gross, net, claims))
    for need, target, gross, net, claims in shortages:
        # Suggested reschedules are separate from the confirmed cover used to size the release.
        _, late = _cover(net, supply, target, need, late=True)
        reschedule_qty += sum((qty for _, qty in late), Decimal(0))
        if net and earliest_short is None:
            earliest_short = need
        portions.extend(("bring_forward", row, qty, target) for row, qty in late)
        cover = max(gross - net, Decimal(0))
        for claim in claims:
            taken = min(cover, claim["qty"])
            cover -= taken
            if taken < claim["qty"]:
                key = claim["demand_ref"], claim["project_code"], claim.get("components_accounted", False)
                if key in pegged:
                    pegged[key]["qty"] += claim["qty"] - taken
                else:
                    pegged[key] = {**claim, "qty": claim["qty"] - taken}

    need = earliest_short or (_day(required[0]["need_on"]) if required else day)
    order_by = offset(need, lead, calendar)
    fixed = policy.get("fixed_lot")
    pack = policy.get("pack_qty")
    minimum = Decimal(item["lot_size_min"])
    planned = lot_qty(
        net_total,
        minimum,
        Decimal(fixed) if fixed is not None else None,
        Decimal(pack) if pack is not None else None,
        good,
        Decimal(policy.get("qty_quantum", QTY)),
    )
    held = bool(planned and fence_end is not None and order_by <= fence_end)
    pegs = list(pegged.values())
    unallocated = planned - sum((peg["qty"] for peg in pegs), Decimal(0))
    if unallocated > 0:
        pegs.append({"demand_ref": None, "project_code": None, "qty": unallocated})
    line = {
        "line_no": len(result.lines) + 1,
        "item_code": code,
        "need_on": need,
        "order_by": order_by,
        "uom": item["uom"],
        "gross": gross_total,
        "on_hand": stock_used,
        "incoming": incoming,
        "safety": safety,
        "net": net_total,
        "reschedule_qty": reschedule_qty,
        "planned_qty": planned,
        "release_qty": planned if planned and not held and not make else Decimal(0),
        "batches": planned / good if good else Decimal(0),
        "disposition": "held_by_fence" if held else "ready" if planned else "no_new_supply",
        "policy_revision": policy.get("revision"),
        "bom_version": bom["version"] if bom else None,
        "firm_refs": sorted(firm_refs),
        "supply_refs": sorted({row.ref for _, row, _, _ in portions}),
        "pegs": [
            {key: peg[key] for key in ("demand_ref", "project_code", "qty", "need_on") if key in peg} for peg in pegs
        ],
        "claims": [
            {
                key: claim[key]
                for key in ("demand_ref", "qty", "need_on", "parent", "parent_due", "parent_lead_days")
                if key in claim
            }
            for claim in required
        ],
        "first_need_on": _day(required[0]["need_on"]) if required else None,
        "usable_on_hand": stock.get("on_hand"),
        "minimum_lot_applied": minimum if 0 < net_total < minimum else None,
        "level": 0,
        "make_or_buy": item["make_or_buy"],
        "lead_days": lead,
        "pegged_parent": next((claim["parent"] for claim in demands[code] if claim.get("parent")), None),
        "pegged_order_no": next((claim["demand_ref"] for claim in required if claim["demand_ref"]), None),
    }
    result.lines.append(line)
    for kind, row, qty, target in portions:
        if message := _advice(row, line, kind, qty, target, fence_end, policy, calendar):
            result.exceptions.append(message)
    for row in supply:
        if message := _advice(row, line, "cancel_extra", row.qty, None, fence_end, policy, calendar):
            result.exceptions.append(message)
    if make and planned:
        _components(
            demands,
            code,
            bom or {},
            planned,
            good,
            order_by,
            [peg for peg in pegs if not peg.get("components_accounted")],
            need,
            lead,
        )


def plan(snapshot: Mapping[str, Any]) -> PlanResult:
    """Replay a normalized snapshot using only the facts it contains."""
    result = plan_with_details(snapshot)
    legacy = {
        "level",
        "make_or_buy",
        "lead_days",
        "pegged_parent",
        "pegged_order_no",
        "supply_refs",
        "claims",
        "first_need_on",
        "usable_on_hand",
        "minimum_lot_applied",
    }
    return PlanResult(
        [
            {
                **{key: value for key, value in line.items() if key not in legacy},
                "pegs": [{key: value for key, value in peg.items() if key != "need_on"} for peg in line["pegs"]],
            }
            for line in result.lines
        ],
        result.exceptions,
    )


def plan_with_details(snapshot: Mapping[str, Any]) -> PlanResult:
    """Include the existing run view's fields and supply provenance for persistence."""
    day = _day(snapshot["business_date"])
    schedule = snapshot["calendar"]
    weekdays = set(schedule["working_weekdays"])
    if not weekdays or not weekdays <= set(range(7)):
        raise ValueError("Use at least one valid working weekday")
    calendar = BusinessCalendar(frozenset(map(_day, schedule["holidays"])), frozenset(set(range(7)) - weekdays))
    items = {row["code"]: row for row in snapshot["items"]}
    boms = effective_boms(snapshot["boms"], day)
    levels = _levels(
        {
            code: [part["component"] for part in bom["parts"]]
            for code, bom in boms.items()
            if code in items and items[code]["make_or_buy"] == "make"
        }
    )
    demands: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in snapshot["demands"]:
        demands[row["item"]].append(
            {
                "demand_ref": row["ref"],
                "qty": Decimal(row["qty"]),
                "need_on": row["need_on"],
                "project_code": row.get("project_code"),
                "components_accounted": row.get("components_accounted", False),
            }
        )
    supply: dict[str, list[_Supply]] = defaultdict(list)
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for row in snapshot["supply"]:
        key = row["source_type"], row["ref"]
        if key in seen:
            if seen[key] != row:
                raise ValueError(f"Conflicting facts for incoming supply {row['ref']}")
            continue
        seen[key] = row
        supply[row["item"]].append(
            _Supply(
                row["ref"],
                Decimal(row["qty"]),
                _day(row["due_on"]),
                row["firm"],
                row["source_type"],
                row.get("components_accounted", row["source_type"] == "production_order"),
                row.get("pegs", []),
            )
        )
    stock = {row["item"]: row for row in snapshot["stock"]}
    policies = {row["item"]: row for row in snapshot["policy"]}
    result = PlanResult([], [])
    for code in sorted(
        items.keys() | demands.keys() | supply.keys() | levels.keys(), key=lambda code: (levels.get(code, 0), code)
    ):
        if code not in demands and code not in supply:
            continue
        if code not in items:
            raise ValueError(f"Unknown planning item {code}")
        first = len(result.lines)
        _plan_item(
            code,
            items[code],
            boms.get(code),
            stock.get(code, {}),
            sorted(supply[code], key=lambda row: (row.due, row.ref)),
            policies.get(code, {}),
            demands,
            result,
            day,
            calendar,
        )
        for line in result.lines[first:]:
            line["level"] = levels.get(code, 0)
        for part in boms.get(code, {}).get("parts", []):
            component = part["component"]
            if demands.get(component) and part.get("uom") and part["uom"] != items.get(component, {}).get("uom"):
                raise ValueError(f"Bill of materials for {code} uses a different unit for {component}")
    result.exceptions.sort(
        key=lambda row: (row["item_code"], row["source_ref"], row["kind"], row["target_due_on"] or date.min)
    )
    return result
