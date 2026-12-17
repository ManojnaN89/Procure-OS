"""Setting stock aside for material requests and what is left to buy. Plain arithmetic in the item's base unit."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from p2p.formulas.calendar import BusinessCalendar

ZERO = Decimal(0)


def to_reserve(want: Decimal, free: Decimal) -> Decimal:
    """How much of the free stock a line takes: what it still wants, never more than is free, never below zero.

    Free stock is on hand less what is already set aside; when the books fall below what is set aside it is negative,
    and then nothing more is set aside.
    """
    return max(min(want, free), ZERO)


def still_short(
    need: Decimal, issued: Decimal, reserved: Decimal, requested: Decimal, incoming: Decimal = ZERO
) -> Decimal:
    """What a line still lacks: the need less what was issued, set aside, asked for and usable incoming supply."""
    return max(need - issued - reserved - requested - incoming, ZERO)


def earmarked(need: Decimal, issued: Decimal, reserved: Decimal, requested: Decimal) -> Decimal:
    """The part of a line's purchase requests still to arrive for it: what it lacks after issue and stock set aside, up to
    what was requested. Stock on order for it is not free for other uses."""
    return max(min(requested, need - issued - reserved), ZERO)


def releasable(need: Decimal, issued: Decimal, reserved: Decimal, requested: Decimal, open_cover: Decimal) -> Decimal:
    """Of what live purchase requests bring for a line, how much stock may take over: only cover on request lines not yet
    with the buyer (`open_cover`), never more than the line lacks once its uncovered part is counted."""
    lacking = max(need - issued - reserved, ZERO)
    return max(min(open_cover, lacking - still_short(need, issued, reserved, requested)), ZERO)


def allocate(wants: list[tuple[Decimal, Decimal]], free: Decimal) -> list[tuple[Decimal, Decimal]]:
    """Share the free stock of one item-location among lines in need-by order. Each want is (uncovered, releasable).

    First every line takes what no purchase request covers, earliest first; what is left then goes, earliest first, to
    the part that a request not yet with the buyer covers (that request is cut by as much). So a line is never both
    stocked and bought for, and the total set aside never exceeds what is free.
    Returns per line (taken for the uncovered part, taken over from a request).
    """
    left = max(free, ZERO)
    first: list[Decimal] = []
    for uncovered, _ in wants:
        take = to_reserve(uncovered, left)
        left -= take
        first.append(take)
    out: list[tuple[Decimal, Decimal]] = []
    for (_, covered), take in zip(wants, first, strict=True):
        over = to_reserve(covered, left)
        left -= over
        out.append((take, over))
    return out


def net_want(need: Decimal, issued: Decimal, reserved: Decimal, requested: Decimal, bought: Decimal) -> Decimal:
    """What a net line (the ERP already counted the stock) may set aside: only what arrived on what was bought for it
    and is not yet set aside or issued, never more than it still lacks."""
    arrived = max(bought - requested, ZERO)
    return max(min(arrived - reserved - issued, still_short(need, issued, reserved, requested)), ZERO)


# ---- safety stock (C4) ------------------------------------------------------------------------------


def free_stock(on_hand: Decimal, reserved: Decimal, safety: Decimal | None) -> Decimal:
    """What stock is free to set aside or issue: usable on hand less what is set aside and less the safety stock. It may be
    negative (safety stock raised after stock was set aside); nothing is then taken from it."""
    return on_hand - reserved - (safety or ZERO)


def safety_held(free: Decimal, safety: Decimal | None) -> Decimal:
    """Of the safety stock, what is on the shelf and kept from being set aside only by being safety stock (B7): with
    `free` as `free_stock` gives it, the part of the safety stock actually there, never below zero."""
    s = max(safety or ZERO, ZERO)
    return min(s, max(free + s, ZERO))


# ---- time-phased cover (rule Q17) -------------------------------------------------------------------


@dataclass(frozen=True)
class Part:
    """Supply still to come on one document line, in the stock unit, dated as rule Q17 says."""

    qty: Decimal
    date: date
    ref: Any = None  # what the caller needs to name it (document, line, kind of date)


# ---- D-5: acknowledged incoming counts only when it is usable before the need date -------------------
#
# One rule for both paths (the store check and MRP, Q11): supply counts for a need only when it arrives by the need-by
# moved back the receiving and inspection buffer, `receiving_buffer_days` working days on the place's calendar. The
# buffer is the QA lead time: goods promised before the need date but not usable by it are late, not cover. `in_time`
# is the only comparison either path makes.


def latest_arrival(need_by: date, buffer_days: int, calendar: BusinessCalendar) -> date:
    """The last day supply may arrive for a need: the need-by moved back `buffer_days` working days on the place's
    calendar (D-5: goods must be received and inspected before they are needed). A buffer of 0 is the need-by itself,
    whatever day it is."""
    day = need_by
    left = max(int(buffer_days), 0)
    while left > 0:
        day -= timedelta(days=1)
        if calendar.is_working_day(day):
            left -= 1
    return day


def in_time(arrival: date, need_by: date, buffer_days: int, calendar: BusinessCalendar) -> bool:
    """Whether supply arriving on `arrival` is usable by `need_by` under D-5: it is on or before the latest arrival.
    Both the store check and MRP ask this, and nothing else."""
    return arrival <= latest_arrival(need_by, buffer_days, calendar)


def supply_date(promised: date | None, asked: date, today: date) -> date:
    """When a supply part is expected: the promise, else the date asked for; a date already passed with the goods not in
    counts as today."""
    return max(promised or asked, today)


def allocate_supply(
    parts: list[Part],
    needs: list[tuple[Any, date, Decimal]],
    buffer_days: int,
    calendar: BusinessCalendar,
) -> dict[Any, list[Part]]:
    """Share acknowledged incoming among the needs of one item-location under D-5, each part used once (Q11).

    `needs` is (key, need_by, want). Needs are served earliest first; a part goes to a need only when it is usable by
    that need's date, so a part late for an early need can still cover a later one, and no two needs claim the same
    quantity. Returns the parts given to each need, split to what it wanted.
    """
    queue = sorted(parts, key=lambda p: (p.date, str(p.ref)))
    left = [p.qty for p in queue]
    out: dict[Any, list[Part]] = {}
    for key, need_by, want in sorted(needs, key=lambda n: (n[1], str(n[0]))):
        got: list[Part] = []
        need = max(want, ZERO)
        for i, part in enumerate(queue):
            if need <= 0:
                break
            if left[i] <= 0 or not in_time(part.date, need_by, buffer_days, calendar):
                continue
            take = min(need, left[i])
            got.append(Part(take, part.date, part.ref))
            left[i] -= take
            need -= take
        out[key] = got
    return out


@dataclass(frozen=True)
class OrderSource:
    """One source of an acknowledged order line that no material request bought for (`po_line_source`), in the order
    unit, with what its line has lost to a short close and to pegs (`pegged`, stock unit)."""

    po_no: str
    line_no: int
    qty: Decimal
    received: Decimal
    line_qty: Decimal
    line_base: Decimal
    short_closed: Decimal
    pegged: Decimal
    promised: date
    ref: Any = None


@dataclass(frozen=True)
class FreeLine:
    """What one order line still brings that nobody bought for: before pegs (`remaining`) and free for any need."""

    date: date
    remaining: Decimal
    free: Decimal
    ref: Any = None


def free_order_supply(sources: list[OrderSource], today: date) -> dict[tuple[str, int], FreeLine]:
    """Open order supply free at a place (stock unit), per order line: each source's balance (ordered less received),
    less the line's short close and what a confirmation pegged. The day it is expected
    is the promise, a promise already passed with the goods not in counts as today. The one rule for what an order nobody
    bought for brings: the store check shares it among its needs with `allocate_supply`; MRP nets the same pool."""
    out: dict[tuple[str, int], FreeLine] = {}
    by_line: dict[tuple[str, int], list[OrderSource]] = {}
    for s in sources:
        by_line.setdefault((s.po_no, s.line_no), []).append(s)
    for key, group in by_line.items():
        head = group[0]
        per = head.line_base / head.line_qty if head.line_qty else Decimal(1)
        balance = sum((max(s.qty - s.received, ZERO) * per for s in group), ZERO)
        remaining = max(balance - head.short_closed * per, ZERO)
        free = max(remaining - head.pegged, ZERO)
        if remaining > 0:
            out[key] = FreeLine(supply_date(head.promised, head.promised, today), remaining, free, head.ref)
    return out


# ---- freshness (the stock figure a check is confirmed on must be recent enough) ---------------------


def fresh_enough(stock_date: date | None, as_of: date, days: int) -> bool:
    """Whether a stock figure dated `stock_date` may be used on `as_of`: no older than `days` days. A figure with no
    date at all (nothing ever moved at that place) is not stale."""
    if stock_date is None or days <= 0:
        return True
    return (as_of - stock_date).days <= days


def stock_age(stock_date: date | None, as_of: date) -> int | None:
    """How many days old the stock figure is on `as_of` (None when it has no date)."""
    return None if stock_date is None else (as_of - stock_date).days


def time_phase(parts: list[Part], wants: list[Decimal]) -> list[list[Part]]:
    """Share the parts still to come on one request line among the material request lines it buys for: earliest part
    first, to the lines in their need-by order, each up to what is still coming for it (`wants`). Returns the parts per
    line. A line wanting more than the parts hold gets nothing more here."""
    queue = sorted(parts, key=lambda p: p.date)
    left = [p.qty for p in queue]
    out: list[list[Part]] = []
    i = 0
    for want in wants:
        got: list[Part] = []
        need = max(want, ZERO)
        while need > 0 and i < len(queue):
            take = min(need, left[i])
            if take > 0:
                got.append(Part(take, queue[i].date, queue[i].ref))
                need -= take
                left[i] -= take
            if left[i] <= 0:
                i += 1
        out.append(got)
    return out


@dataclass(frozen=True)
class Cover:
    """A material request line's cover split by date (stock unit)."""

    lacking: Decimal  # need less issued less set aside
    timely: Decimal  # still coming by the latest arrival
    late: Decimal  # still coming after it
    at_risk: Decimal  # of what is lacking, what only late supply covers
    short: Decimal  # of what is lacking, what nothing covers


def cover(need: Decimal, issued: Decimal, reserved: Decimal, timely: Decimal, late: Decimal) -> Cover:
    """Rule Q17 for one line: supply counts for the need only when it comes by the latest arrival; what only late supply
    covers is at risk, and what nothing covers is short (it is bought; the late part is not bought again)."""
    lacking = max(need - issued - reserved, ZERO)
    at_risk = min(late, max(lacking - timely, ZERO))
    short = max(lacking - timely - late, ZERO)
    return Cover(lacking, timely, late, at_risk, short)


def releasable_timed(c: Cover, open_cover: Decimal) -> Decimal:
    """Of the cover requests not yet with the buyer bring, how much stock may take over once the line has what is short
    and at risk: never more than the line still lacks after that."""
    return max(min(open_cover, c.lacking - c.short - c.at_risk), ZERO)


# ---- why a line is short (the planning capability explains these, it never works them out) --------


CAUSES = ("covered", "held_for_earlier", "held_quality", "late_supply", "no_stock", "on_order", "safety_stock", "short")


def causes(
    c: Cover,
    *,
    need: Decimal,
    issued: Decimal,
    reserved: Decimal,
    usable: Decimal,
    set_aside_elsewhere: Decimal,
    safety: Decimal,
    held: Decimal,
) -> list[str]:
    """The engine's reasons for a line, sorted: covered (issued and set aside reach the need), on_order (timely supply),
    late_supply (something at risk), short (nothing covers part of it); and, for a line still lacking, no_stock (no usable
    stock at the place), held_for_earlier (usable stock there is set aside for other lines), safety_stock (stock is free
    before the safety stock but not after it), held_quality (quarantine or blocked stock there)."""
    found: set[str] = set()
    if issued + reserved >= need:
        found.add("covered")
    if c.timely > 0:
        found.add("on_order")
    if c.at_risk > 0:
        found.add("late_supply")
    if c.short > 0:
        found.add("short")
    if c.lacking > 0:
        free_before = usable - set_aside_elsewhere - reserved
        if usable <= 0:
            found.add("no_stock")
        if set_aside_elsewhere > 0:
            found.add("held_for_earlier")
        if free_before > 0 and free_before - safety <= 0:
            found.add("safety_stock")
        if held > 0:
            found.add("held_quality")
    return sorted(found)
