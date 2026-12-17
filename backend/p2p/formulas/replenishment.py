"""How much to order when stock has fallen to its reorder point. Quantities only; prices are applied by the caller."""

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
