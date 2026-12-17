"""Savings against the previous price, and the six kinds of savings opportunity (owner decision, research Q4).

Net savings = the sum over received order lines of (reference unit price - order unit price) x received quantity, before
GST. The reference is the contract price or the last price paid that the request estimated the line at (`est_source`)
and nothing else: a standard price is budget-like and may be padded, so those lines are shown apart and never counted.
A price rise subtracts. Lines with no reference, cancelled lines and lines whose item or unit changed from the request
are left out. Money is Decimal, to the paisa, half up.

Each opportunity kind has one function that works out its possible saving the conservative way and says how in words;
the service (`orders/opportunities.py`) only collects the facts.
"""

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from p2p.formulas.ppv import saving as _line_saving

PAISE = Decimal("0.01")
ZERO = Decimal("0.00")

COUNTED = "counted"  # contract or last price paid: part of the headline
STANDARD = "standard"  # a standard-price reference: shown apart, muted, never counted
NO_REFERENCE = "no_reference"  # one-off buy, or an estimate that was not a price paid (an average)
CANCELLED = "cancelled"
CHANGED = "changed"  # the item or the unit is not the one the reference was for

# the thresholds of the opportunities (company settings of the same name override these)
OFF_CONTRACT_MIN_ORDERS = 3
PRICE_CREEP_PCT = Decimal(5)
COMBINE_MIN_ORDERS = 3
COMBINE_DAYS = 30
SINGLE_SOURCE_MIN_SPEND = Decimal("100000")
CEILING_USED_PCT = Decimal(85)


def reference_basis(est_source: str | None) -> str | None:
    """Which kind of price an estimate was made from: 'contract', 'last_paid', 'standard', 'average' or None.

    The stored words are 'contract C-1', 'last price paid on PO-1', 'average_paid' and 'standard price'."""
    text = (est_source or "").strip().lower()
    for prefix, basis in (("contract", "contract"), ("last price paid", "last_paid"), ("standard", "standard"),
                          ("average", "average")):  # fmt: skip
        if text.startswith(prefix):
            return basis
    return None


def is_reference(est_source: str | None) -> bool:
    """Whether an estimate was a contract price or the last price paid (a standard price or an average is not)."""
    return reference_basis(est_source) in ("contract", "last_paid")


@dataclass(frozen=True)
class SavingLine:
    """What the formula needs of one order line."""

    reference_price: Decimal | None
    est_source: str | None
    po_price: Decimal
    received_qty: Decimal
    cancelled: bool = False
    same_item: bool = True
    same_unit: bool = True


def classify(line: SavingLine) -> str:
    """Which bucket a line falls in; only COUNTED lines make savings. A line with no usable reference is left out first
    (whatever else is true of it), then one whose item or unit is not the one the reference was for."""
    if line.cancelled:
        return CANCELLED
    basis = reference_basis(line.est_source)
    if line.reference_price is None or line.reference_price <= 0 or basis is None or basis == "average":
        return NO_REFERENCE
    if not (line.same_item and line.same_unit):
        return CHANGED
    return STANDARD if basis == "standard" else COUNTED


def line_saving(line: SavingLine) -> Decimal:
    """(reference - order price) x received quantity, to the paisa; negative when the price rose. Zero for a line the
    rules leave out of the count; use `classify` to know which."""
    if classify(line) != COUNTED or line.reference_price is None or line.received_qty <= 0:
        return ZERO
    return _line_saving(line.received_qty, line.po_price, line.reference_price)


def standard_gap(line: SavingLine) -> Decimal:
    """The same difference for a line whose reference is a standard price (shown separately, not counted)."""
    if classify(line) != STANDARD or line.reference_price is None or line.received_qty <= 0:
        return ZERO
    return _line_saving(line.received_qty, line.po_price, line.reference_price)


def net_total(amounts: list[Decimal]) -> Decimal:
    return sum(amounts, ZERO).quantize(PAISE, rounding=ROUND_HALF_UP)


# ---- the six kinds of opportunity ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Buy:
    """One order line bought in the last twelve months."""

    po_no: str
    supplier: str
    qty: Decimal
    price: Decimal
    on: date
    spend: Decimal  # taxable value of the line
    contract: bool = False


def _q(value: Decimal) -> Decimal:
    return value.quantize(PAISE, rounding=ROUND_HALF_UP)


def off_contract_saving(buys: list[Buy]) -> tuple[Decimal, str]:
    """An item bought at least three times with no contract. Conservative: only the part above the lowest price already
    paid for it in the twelve months, qty x (price - lowest price)."""
    low = min((b.price for b in buys), default=Decimal(0))
    return _q(sum((b.qty * (b.price - low) for b in buys), Decimal(0))), "Quantity bought above the lowest price paid"


def is_off_contract(buys: list[Buy], min_orders: int = OFF_CONTRACT_MIN_ORDERS) -> bool:
    """Bought `min_orders` times or more (distinct orders), none of it on a contract."""
    return len({b.po_no for b in buys}) >= min_orders and not any(b.contract for b in buys)


def price_creep(buys: list[Buy], pct: Decimal = PRICE_CREEP_PCT) -> tuple[Decimal, Decimal, str] | None:
    """The last order's price against the one before it (same item, same supplier). Returns (saving, rise in percent,
    how) when the last price is more than `pct` percent above the previous one (exactly 5.00% is not a creep), else
    None. The saving is the rise on the last order's quantity: what going back to the previous price would have saved."""
    ordered = sorted(buys, key=lambda b: (b.on, b.po_no))
    if len(ordered) < 2:
        return None
    previous, last = ordered[-2], ordered[-1]
    if previous.price <= 0 or last.price <= previous.price:
        return None
    rise = (last.price - previous.price) * 100 / previous.price
    if rise <= pct:
        return None
    return (
        _q((last.price - previous.price) * last.qty),
        rise.quantize(PAISE, rounding=ROUND_HALF_UP),
        ("Last order's quantity at the rise over the previous price"),
    )


def several_suppliers_saving(buys: list[Buy]) -> tuple[Decimal, str] | None:
    """The same item from two or more suppliers at different prices. Conservative: each supplier's latest price is
    compared with the lowest of those latest prices, and only the quantity bought from the dearer ones counts."""
    latest: dict[str, Buy] = {}
    for b in sorted(buys, key=lambda b: (b.on, b.po_no)):
        latest[b.supplier] = b
    if len(latest) < 2:
        return None
    low = min(b.price for b in latest.values())
    if all(b.price == low for b in latest.values()):
        return None
    total = sum((b.qty * (latest[b.supplier].price - low) for b in buys if latest[b.supplier].price > low), Decimal(0))
    return _q(total), "Quantity bought from dearer suppliers, at the gap to the lowest latest price"


def combinable_orders(buys: list[Buy], days: int = COMBINE_DAYS, min_orders: int = COMBINE_MIN_ORDERS) -> list[Buy]:
    """The largest run of orders to one supplier for one item that fall inside `days` days of each other, when it has
    at least `min_orders` distinct orders (else empty). The window is `days` days counted from the first order of the
    run, so 30 days apart still counts and 31 does not."""
    ordered = sorted(buys, key=lambda b: (b.on, b.po_no))
    best: list[Buy] = []
    for i, first in enumerate(ordered):
        run = [b for b in ordered[i:] if (b.on - first.on).days <= days]
        if len({b.po_no for b in run}) > len({b.po_no for b in best}):
            best = run
    return best if len({b.po_no for b in best}) >= min_orders else []


def combine_saving(freights: list[Decimal]) -> tuple[Decimal | None, str]:
    """Combining the orders saves the freight and packing of all but the dearest one. None when no order carried a
    freight figure (nothing to base a saving on)."""
    known = sorted((f for f in freights if f > 0), reverse=True)
    if not known:
        return None, "No freight recorded on these orders"
    return _q(sum(known[1:], Decimal(0))), "Freight and packing of all but the dearest of the orders"


def is_single_source(buys: list[Buy], min_spend: Decimal = SINGLE_SOURCE_MIN_SPEND) -> bool:
    """One supplier only in the twelve months and spend above the threshold (exactly the threshold does not count)."""
    return bool(buys) and len({b.supplier for b in buys}) == 1 and sum((b.spend for b in buys), Decimal(0)) > min_spend


def single_source_saving(
    qty_price: list[tuple[Decimal, Decimal]], market: Decimal | None
) -> tuple[Decimal | None, str]:
    """Only where a market price from other sources is on record and lower: qty x (price paid - market price). None
    without one: our own data holds no second price to compare with."""
    if market is None:
        return None, "No second price on record to compare with"
    total = sum((q * (p - market) for q, p in qty_price if p > market), Decimal(0))
    return (_q(total) if total > 0 else None), "Quantity bought, at the gap to the lowest market price on record"


def ceiling_used_pct(used: Decimal, ceiling: Decimal) -> Decimal | None:
    """Share of a contract's ceiling used, to one decimal; None for no (or a zero) ceiling."""
    if ceiling <= 0:
        return None
    return (used * 100 / ceiling).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def near_ceiling(used: Decimal, ceiling: Decimal, pct: Decimal = CEILING_USED_PCT) -> bool:
    """85% used or more (exactly 85.0% counts)."""
    share = ceiling_used_pct(used, ceiling)
    return share is not None and share >= pct


def off_contract_uplift(buys_off: list[tuple[Decimal, Decimal]], contract_price: Decimal) -> Decimal | None:
    """What buying off the contract cost over its price: qty x (price paid - contract price) where above it. None when
    nothing was bought off the contract above its price."""
    total = sum((q * (p - contract_price) for q, p in buys_off if p > contract_price), Decimal(0))
    return _q(total) if total > 0 else None
