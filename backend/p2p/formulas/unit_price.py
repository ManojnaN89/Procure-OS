"""The price of one unit from a price printed for a quantity ('Rs 1,820 per 10 kg'). Code divides, never the model."""

from decimal import ROUND_HALF_UP, Decimal

PRICE_QUANTUM = Decimal("0.0001")  # unit prices keep four decimals, as a price without GST does


def divide_price(price: Decimal, basis_qty: Decimal) -> Decimal | None:
    """The price of one unit, or None when the basis quantity is not above zero."""
    if basis_qty <= 0:
        return None
    return (price / basis_qty).quantize(PRICE_QUANTUM, rounding=ROUND_HALF_UP)
