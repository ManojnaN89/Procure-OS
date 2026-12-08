"""Plain rules of the Manager's approvals: how a decision reads, what is safe to approve in bulk, the budget left."""

from collections.abc import Iterable
from decimal import Decimal
from typing import Any

from p2p.formulas.money import round_money
from p2p.formulas.savings import is_reference

# the tabs of the inbox, in this order, "All" last; a kind with no entry here gets a tab of its own
TYPE_ORDER = ("requisition", "purchase_order", "award", "budget_change", "stock_check", "supplier", "price_change")


def band_sentence(subject: str, band: str | None) -> str:
    """'The estimate is above ₹1,00,000' from the rule's band ('Above ₹1,00,000'); no band, no sentence."""
    if not band:
        return ""
    return f"{subject} is {band[0].lower()}{band[1:]}"


def budget_left_after(budget: Decimal, spent: Decimal, held: Decimal, requested: Decimal) -> Decimal:
    """What is left of a budget once the request is counted: budget - spent - held by orders and requests - requested."""
    return round_money(budget - spent - held - requested)


def tightest(entries: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    """The budget level with the least left after the request (the one that decides)."""
    levels = [
        (budget_left_after(e["budget"], e["spent"], e["committed"], e["requested"]), e)
        for e in entries
        if e["budget"] > 0
    ]
    return min(levels, key=lambda pair: pair[0])[1] if levels else None


def request_within_policy(budget_statuses: Iterable[str], est_sources: Iterable[str | None]) -> bool:
    """A request is safe to approve in bulk when every budget it touches is fine and every line is priced from a contract
    or the last price paid (a standard price, or none, needs a look)."""
    return all(s == "ok" for s in budget_statuses) and all(is_reference(src) for src in est_sources)
