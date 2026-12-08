"""A line's delivery schedule against what arrived: each promised slot (date and quantity), what was received into it and
what is short. Receipts fill the slots earliest promise first, oldest receipt first; anything beyond the last slot is
excess and belongs to none."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

RECEIVED = "received"  # the slot is covered
SHORT = "short"  # some arrived, the promised day came, and not all
PART = "part"  # some arrived and the promised day has not come
LATE = "late"  # nothing arrived and the promised day has gone
NOT_DUE = "not_due"  # nothing arrived and the day has not gone yet


@dataclass(frozen=True)
class Promise:
    on: date | None
    qty: Decimal


@dataclass(frozen=True)
class Receipt:
    ref: str
    on: date
    qty: Decimal


@dataclass
class Slot:
    on: date | None
    qty: Decimal
    state: str = NOT_DUE
    short: Decimal = Decimal(0)
    received: list[Receipt] = field(default_factory=list)  # the parts of receipts that fell into this slot

    @property
    def received_qty(self) -> Decimal:
        return sum((r.qty for r in self.received), Decimal(0))


def schedule(promises: Sequence[Promise], receipts: Sequence[Receipt], *, today: date) -> list[Slot]:
    slots = [Slot(p.on, p.qty) for p in sorted(promises, key=lambda p: (p.on is None, p.on or date.min))]
    open_slots = iter(slots)
    slot = next(open_slots, None)
    for receipt in sorted(receipts, key=lambda r: (r.on, r.ref)):
        left = receipt.qty
        while left > 0 and slot is not None:
            take = min(left, slot.qty - slot.received_qty)
            if take > 0:
                slot.received.append(Receipt(receipt.ref, receipt.on, take))
                left -= take
            if slot.received_qty >= slot.qty:
                slot = next(open_slots, None)
    for s in slots:
        got = s.received_qty
        if got >= s.qty:
            s.state = RECEIVED
        elif got > 0:
            s.state = SHORT if s.on is not None and s.on <= today else PART
            s.short = s.qty - got if s.state == SHORT else Decimal(0)
        else:
            s.state = LATE if s.on is not None and s.on < today else NOT_DUE
    return slots
