"""Which rows of a supplier invoice are not products: freight, packing and forwarding, insurance, loading, round off.

A model may read such a row as an item line. Code decides, by a closed list of words: a description made only of these
words (and filler like 'charges') is a charge; one word more ('Packing tape') makes it a product.
"""

import re
from dataclasses import dataclass
from decimal import Decimal

from p2p.formulas.money import round_money

ROUND_OFF = "round_off"  # not a charge: the invoice's total rounds itself, so the row is only left out

# charge type -> the words that name it
_NAMES = {
    "freight": ("freight", "transport", "transportation", "carriage", "cartage", "courier"),
    "packing_forwarding": ("packing", "packaging", "forwarding", "p", "f", "pf"),
    "insurance": ("insurance",),
    "other": ("loading", "unloading", "handling"),
    ROUND_OFF: ("round", "rounding", "rounded", "off", "adjustment"),
}
_FILLER = {
    "charges",
    "charge",
    "cost",
    "costs",
    "fee",
    "fees",
    "amount",
    "and",
    "on",
    "the",
    "inward",
    "outward",
    "of",
    "premium",
}
_WORD_TYPE = {word: kind for kind, words in _NAMES.items() for word in words}
_ROUND_WORDS = {"round", "rounding", "rounded"}  # 'Adjustment' alone is not a round off: a person looks at it


def charge_type(description: str) -> str | None:
    """The charge type a description names, or None when it is (or may be) a product. All its words must be on the list;
    with several (freight and insurance) the first one named decides."""
    words = re.findall(r"[a-z]+", description.casefold())
    named = [w for w in words if w in _WORD_TYPE]
    if not _ROUND_WORDS.intersection(words):
        named = [w for w in named if _WORD_TYPE[w] != ROUND_OFF]
    if not named or any(w not in _WORD_TYPE and w not in _FILLER for w in words):
        return None
    return _WORD_TYPE[named[0]]


@dataclass(frozen=True)
class RowCharge:
    type: str
    amount: Decimal
    rate: Decimal | None


def row_amount(qty: Decimal | None, unit_price: Decimal | None, taxable: Decimal | None) -> Decimal | None:
    """The amount a charge row prints, before GST: its own amount column, else price times quantity (one when none)."""
    if taxable is not None:
        return round_money(taxable)
    if unit_price is None:
        return None
    return round_money(unit_price * (qty if qty is not None else 1))
