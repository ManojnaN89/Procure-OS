"""How much to order when stock has fallen to its reorder point. Quantities only; prices are applied by the caller."""

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal

from p2p.formulas.money import ceil_to_multiple
from p2p.formulas.moq import moq_round
from p2p.mrp.quantities import round_purchase

QTY = Decimal("0.001")
USAGE_DAYS = 90


def lead_time_need(usage: Decimal, lead_days: int, position: Decimal, maximum: Decimal | None) -> Decimal:
    """Top up to the stock expected to be used during lead time, capped at the configured maximum."""
    target = usage * lead_days / USAGE_DAYS
    if maximum is not None:
        target = min(target, maximum)
    return max(Decimal(0), target - position)


def shortfall(policy: str | None, position: Decimal, *, max_qty: Decimal | None, order_qty: Decimal | None) -> Decimal:
    """What is needed, in the stock unit, to bring the inventory position (on hand plus on order) back to plan.

    min/max planning orders up to the maximum. Reorder-point planning orders its fixed lot. Zero means nothing to order.
    """
    if policy == "minmax":
        need = (max_qty or Decimal(0)) - position
    elif policy == "rop":
        need = order_qty or Decimal(0)
    else:
        need = Decimal(0)
    return max(need, Decimal(0))


def purchase_quantity(
    need_base: Decimal,
    *,
    base_per_purchase_unit: Decimal,
    moq: Decimal,
    whole: bool = False,
    whole_purchase: bool = False,
) -> Decimal:
    """The quantity to put on the request, in the unit the item is bought in.

    The need (stock unit) is turned into purchase units and rounded up: to whole packs when the item is bought in a pack
    (you cannot buy 1.4 cartons), to 0.001 when it is bought in its stock unit (weights and lengths). The result is then
    lifted to the supplier's minimum order. Nothing needed means nothing ordered, whatever the minimum.
    """
    if need_base <= 0:
        return Decimal(0)
    if base_per_purchase_unit <= 0:
        raise ValueError("a purchase unit must contain a positive number of stock units")
    step = QTY if base_per_purchase_unit == 1 and not whole_purchase else Decimal(1)
    units = ceil_to_multiple(need_base / base_per_purchase_unit, step)
    return round_purchase(moq_round(units, moq, step), base_per_purchase_unit, whole, step=step)


@dataclass(frozen=True)
class Sized:
    """A purchase sized for a need: the quantity (purchase unit), what it buys above the need (stock unit) and why."""

    qty: Decimal
    excess: Decimal
    reason: str | None  # 'moq' (the supplier's minimum order), 'pack' (whole packs), None (exactly the need)
    moq_qty: Decimal  # the quantity the minimum order makes it (what a buyer is asked about when not rounded up)


def size_purchase(
    need_base: Decimal,
    *,
    base_per_purchase_unit: Decimal,
    moq: Decimal,
    whole: bool = False,
    whole_purchase: bool = False,
    round_up_moq: bool = True,
) -> Sized:
    """`purchase_quantity` with what the rounding added and why: the pack first, then the minimum order. With
    `round_up_moq` off the minimum is not applied (the buyer decides); the pack always is."""
    args = {"base_per_purchase_unit": base_per_purchase_unit, "whole": whole, "whole_purchase": whole_purchase}
    packed = purchase_quantity(need_base, moq=Decimal(0), **args)  # type: ignore[arg-type]
    full = purchase_quantity(need_base, moq=moq, **args)  # type: ignore[arg-type]
    qty = full if round_up_moq else packed
    excess = max(qty * base_per_purchase_unit - max(need_base, Decimal(0)), Decimal(0))
    reason = None if not excess else "moq" if qty > packed else "pack"
    return Sized(qty, excess, reason, full)


def capped_purchase_quantity(
    need_base: Decimal, *, base_per_purchase_unit: Decimal, moq: Decimal, room: Decimal | None
) -> Decimal:
    """Take the largest purchasable quantity within the maximum if a final pack would go over."""
    wanted = purchase_quantity(need_base, base_per_purchase_unit=base_per_purchase_unit, moq=moq)
    if room is None or wanted * base_per_purchase_unit <= room:
        return wanted
    step = QTY if base_per_purchase_unit == 1 else Decimal(1)
    fitting = (room / base_per_purchase_unit / step).to_integral_value(rounding=ROUND_FLOOR) * step
    return fitting if fitting > 0 and fitting >= moq else Decimal(0)
