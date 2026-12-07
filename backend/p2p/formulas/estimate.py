"""The price a purchase request is estimated at, before anyone has quoted. It chooses the approver and is checked against
the budget; the price paid comes later from the contract or the quotes. Every request is estimated the same way, whoever
or whatever raised it (the form, the plain-words intake, replenishment, the store check)."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from p2p.formulas.money import round_money
from p2p.formulas.period import add_months

CONTRACT = "contract"
LAST_PAID = "last price paid"
AVERAGE_PAID = "average_paid"
STANDARD = "standard price"
DEFAULT_LAST_PAID_DAYS = 90
DEFAULT_AVERAGE_PAID_MONTHS = 12


@dataclass(frozen=True)
class Purchase:
    price: Decimal
    qty: Decimal
    po_no: str
    on: date


@dataclass(frozen=True)
class Estimate:
    price: Decimal
    basis: str
    ref: str | None = None  # the contract, or the order the last price was paid on

    @property
    def source(self) -> str:
        """The basis stored on the request line, with the contract or PO reference when applicable."""
        if self.ref is None:
            return self.basis
        return f"{self.basis} on {self.ref}" if self.basis == LAST_PAID else f"{self.basis} {self.ref}"


def purchase_cutoffs(as_of: date, last_paid_days: int, average_paid_months: int) -> tuple[date, date]:
    """Inclusive start dates for the latest price and weighted average windows."""
    return as_of - timedelta(days=last_paid_days), add_months(as_of, -average_paid_months)


def estimated_price(
    contract: tuple[Decimal, str | None] | None,
    purchases: Sequence[Purchase],
    standard: Decimal | None,
    *,
    as_of: date,
    last_paid_days: int = DEFAULT_LAST_PAID_DAYS,
    average_paid_months: int = DEFAULT_AVERAGE_PAID_MONTHS,
) -> Estimate | None:
    """Use the contract, a recent PO, the weighted price history, or the standard price, in that order.

    Purchases on the same date are supplied newest first.
    """
    if contract is not None and contract[0] > 0:
        return Estimate(round_money(contract[0]), CONTRACT, contract[1])
    recent_from, average_from = purchase_cutoffs(as_of, last_paid_days, average_paid_months)
    latest = max((p for p in purchases if recent_from <= p.on <= as_of), key=lambda p: p.on, default=None)
    if latest is not None and latest.price > 0:
        return Estimate(round_money(latest.price), LAST_PAID, latest.po_no)
    history = [p for p in purchases if average_from <= p.on <= as_of and p.qty > 0 and p.price > 0]
    if history:
        qty = sum((p.qty for p in history), Decimal(0))
        value = sum((p.qty * p.price for p in history), Decimal(0))
        return Estimate(round_money(value / qty), AVERAGE_PAID)
    if standard is not None and standard > 0:
        return Estimate(round_money(standard), STANDARD)
    return None


def line_value(qty: Decimal, price: Decimal | None) -> Decimal:
    """A request line's estimated value, rounded to paise on its own (no price counts as nothing)."""
    return round_money(Decimal(qty) * Decimal(price or 0))


def request_total(lines: Iterable[tuple[Decimal, Decimal | None]]) -> Decimal:
    """A request's estimated total: the sum of its lines, each rounded first, so it always equals the lines shown."""
    return sum((line_value(qty, price) for qty, price in lines), Decimal(0))
