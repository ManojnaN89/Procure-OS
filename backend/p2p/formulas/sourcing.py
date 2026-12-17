"""Choosing between contract prices. Plain comparisons on numbers that come from the price records."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from p2p.formulas.calendar import BusinessCalendar


@dataclass(frozen=True)
class PriceOption:
    supplier_code: str
    contract_code: str
    price: Decimal  # per unit, in the unit the item is bought in
    min_qty: Decimal  # the quantity from which this price applies (a quantity break)
    lead_days: int | None
    valid_to: date | None
    record_id: int | None = None  # the price record, so what is bought keeps the version it used


def pick_contract_price(options: Sequence[PriceOption], qty: Decimal) -> PriceOption | None:
    """The best contract price for a quantity, or None when no option applies.

    A price applies when the quantity reaches its break (a break at exactly the quantity counts). A supplier with
    several breaks is held to the highest one the quantity reaches, which is its best price for that quantity. Between
    suppliers the lowest price wins; a tie goes to the shorter lead time, then to the supplier code, so the same data
    always gives the same answer.
    """
    best_per_supplier: dict[str, PriceOption] = {}
    for option in options:
        if option.min_qty > qty:
            continue
        held = best_per_supplier.get(option.supplier_code)
        if held is None or (option.min_qty, -option.price) > (held.min_qty, -held.price):
            best_per_supplier[option.supplier_code] = option
    if not best_per_supplier:
        return None
    return min(
        best_per_supplier.values(),
        key=lambda o: (o.price, o.lead_days if o.lead_days is not None else 10_000, o.supplier_code),
    )


def reminder_due(
    *,
    last_contact: date,
    reminders_sent: int,
    max_reminders: int,
    after_days: int,
    today: date,
    due_date: date,
    calendar: BusinessCalendar,
) -> bool:
    """Whether a supplier that has not answered should be reminded today.

    `last_contact` is the day the request, or the previous reminder, went out. A reminder is due once `after_days`
    working days have passed since then, never after the reply date the supplier was given, and never more than
    `max_reminders` times. `after_days` of zero or less switches reminders off.
    """
    if after_days <= 0 or reminders_sent >= max_reminders or today > due_date:
        return False
    return today >= calendar.add_working_days(last_contact, after_days)


def is_late(received_on: date, due_date: date) -> bool:
    """A quote is late when it was received after the closing date: an RFQ closes at the end of its due date, India
    time, so a quote received on the due date itself is on time (OP-1)."""
    return received_on > due_date


def first_send_due(due_date: date, today: date, response_days: int, calendar: BusinessCalendar) -> date:
    """The closing date when an RFQ first goes out: at least `response_days` working days from the sending (OP-6), so a
    late confirmation never shortens the time suppliers have."""
    return max(due_date, calendar.add_working_days(today, response_days))


def cap_reply_due(due_date: date, need_by: date | None, calendar: BusinessCalendar) -> date:
    """A purchasing RFQ closes by the earliest line's need date on the delivery calendar."""
    return min(due_date, calendar.on_or_before(need_by)) if need_by is not None else due_date


def line_scope(
    lines: Sequence[int],
    pool: Sequence[tuple[str, frozenset[int]]],
    invited: int,
    wanted: int,
    priced: Mapping[str, frozenset[int]] | None = None,
) -> dict[str, tuple[int, ...] | None]:
    """Which RFQ lines each supplier is asked for, in the order they are asked; None means every line.

    `pool` is the eligible suppliers in invitation order, each with the lines it can supply (it has a price, an order
    or an approved source for the item); the first `invited` are asked. A supplier that can supply some lines is asked
    only for those; one with nothing for any line is asked for every line, so a new supplier is not shut out. A line
    asked of fewer than `wanted` suppliers goes to the rest of the pool: those that can supply it first, then those
    with nothing at all. A line still asked of nobody goes to the asked suppliers without a record for it, up to
    `wanted`.

    `priced` is the lines each supplier has an active price for. A line asked of at least `wanted` (at least one)
    suppliers with a price is not asked of the suppliers without one; a supplier left with no line is not asked.
    """
    every = frozenset(lines)
    known = {code: supplies & every for code, supplies in pool}
    asked = {code: set(known[code] or every) for code, _ in pool[:invited]}
    rest = [code for code, _ in pool[invited:]]
    for line in sorted(every):
        makers = [code for code in rest if line in known[code]]
        newcomers = [code for code in rest if not known[code]]
        for code in makers + newcomers:
            if sum(line in scope for scope in asked.values()) >= wanted:
                break
            asked.setdefault(code, set(known[code] or every))
        if not any(line in scope for scope in asked.values()):
            for scope in list(asked.values())[: max(wanted, 1)]:
                scope.add(line)
    if priced is not None:
        for line in every:
            with_price = {code for code, scope in asked.items() if line in scope and line in priced.get(code, ())}
            if len(with_price) >= max(wanted, 1):
                for code, scope in asked.items():
                    if code not in with_price:
                        scope.discard(line)
    return {code: None if scope == every else tuple(sorted(scope)) for code, scope in asked.items() if scope}
