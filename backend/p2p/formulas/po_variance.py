"""The price variance of an order line: the order price against a named reference price, per unit, on the line and in
percent. The reference is the contract price the line was bought at, else the last price paid before this order, else the
estimate the request line carried (the same order of trust as `formulas/estimate.py`). Positive is above the reference
(unfavourable). Amounts are to the paisa and the percent to one place, half up (`formulas/ppv.py` does the arithmetic)."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from p2p.formulas.ppv import PRICE, measure

CONTRACT = "contract"
LAST_PAID = "last_paid"
ESTIMATE = "estimate"
HUNDRED = Decimal(100)
ONE_PLACE = Decimal("0.1")


@dataclass(frozen=True)
class Reference:
    kind: str  # CONTRACT, LAST_PAID or ESTIMATE
    price: Decimal
    on: date | None = None  # when the last price was paid


@dataclass(frozen=True)
class Variance:
    reference: Reference
    per_unit: Decimal  # order price - reference price
    amount: Decimal  # per unit x quantity, to the paisa
    pct: Decimal | None  # of the reference price; none when that is zero


def pick_reference(
    contract: Decimal | None, last_paid: tuple[Decimal, date] | None, estimate: Decimal | None
) -> Reference | None:
    """The first reference with a price above zero, in the order contract, last price paid, estimate."""
    if contract is not None and contract > 0:
        return Reference(CONTRACT, contract)
    if last_paid is not None and last_paid[0] > 0:
        return Reference(LAST_PAID, last_paid[0], last_paid[1])
    if estimate is not None and estimate > 0:
        return Reference(ESTIMATE, estimate)
    return None


def pct_of(amount: Decimal, base: Decimal) -> Decimal | None:
    """`amount` as a percent of `base`, one place, half up; none when there is nothing to measure against."""
    if base <= 0:
        return None
    return (amount / base * HUNDRED).quantize(ONE_PLACE, rounding=ROUND_HALF_UP)


def line_variance(qty: Decimal, price: Decimal, reference: Reference) -> Variance:
    per_unit = (price - reference.price).quantize(PRICE, rounding=ROUND_HALF_UP)
    return Variance(
        reference, per_unit, measure(qty, price, reference.price), pct_of(price - reference.price, reference.price)
    )


def total_variance(lines: Iterable[tuple[Decimal, Variance]]) -> tuple[Decimal, Decimal | None]:
    """The amount and percent over every line that has a reference: percent of what the same quantities cost at the
    reference prices."""
    amount = Decimal(0)
    base = Decimal(0)
    for qty, variance in lines:
        amount += variance.amount
        base += qty * variance.reference.price
    return amount, pct_of(amount, base)
