"""The small decisions a person may take alone below the Manager (owner, 12 Dec): the limits and the tests.

Plain comparisons on Decimal numbers (CLAUDE.md rules 1 and 2). A limit is "at most": a figure exactly on it is inside,
one paisa over is outside. The limits are one versioned row each (`small_decision_rule`, `platform/small_rules.py`).
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from p2p.formulas.money import round_money

D = Decimal
HUNDRED = D(100)
KINDS = ("award_other", "late_quote", "budget_topup", "price_rise", "po_split")
BUYER, OPERATIONS, FINANCE, MANAGER, AUTO = "buyer", "operations", "finance", "manager", "auto"
# the limits each kind needs, with the starting numbers the owner approved (12 Dec)
STARTING: dict[str, dict[str, str]] = {
    "award_other": {"max_pct": "5", "max_extra": "2500", "max_award": "50000"},
    "late_quote": {"buyer_max_days": "7", "buyer_max_value": "25000"},
    "budget_topup": {"auto_max": "25000", "plant_pct": "90"},
    "price_rise": {"max_pct": "2", "max_line": "2000", "max_order_pct": "5"},
    "po_split": {"window_days": "7"},
}


def pct_of(part: Decimal, whole: Decimal) -> Decimal:
    """`part` as a percent of `whole`, to two places (zero when there is no whole)."""
    if whole <= 0:
        return D(0)
    return (part * HUNDRED / whole).quantize(D("0.01"), rounding=ROUND_HALF_UP)


def limits(kind: str, raw: dict[str, str]) -> dict[str, Decimal]:
    """A row's limits as numbers; a missing or unreadable one is refused, never guessed."""
    out: dict[str, Decimal] = {}
    for key in STARTING[kind]:
        try:
            value = D(str(raw[key]))
        except Exception:  # noqa: BLE001 - a missing key and a bad number are the same refusal
            raise ValueError(f"{kind}: the limit {key} must be a number") from None
        if value < 0:
            raise ValueError(f"{kind}: the limit {key} cannot be below zero")
        out[key] = value
    return out


@dataclass(frozen=True)
class Verdict:
    decider: str  # buyer, operations, finance, manager or auto
    within: bool  # inside the limit of the lowest decider
    why: str  # in words, for the screen and the review list
    pct: Decimal | None = None
    extra: Decimal | None = None


def award_other(extra: Decimal, recommended_total: Decimal, award_value: Decimal, lim: dict[str, Decimal]) -> Verdict:
    """A non-recommended supplier: the buyer decides when the extra cost is at most the percent and the amount and the
    award is at most its value limit; else the Manager."""
    extra = round_money(max(extra, D(0)))
    pct = pct_of(extra, recommended_total)
    over = []
    if pct > lim["max_pct"]:
        over.append(f"the extra cost is {pct}% (limit {lim['max_pct']}%)")
    if extra > lim["max_extra"]:
        over.append("the extra cost is above its amount limit")
    if award_value > lim["max_award"]:
        over.append("the award is above its value limit")
    if over:
        return Verdict(MANAGER, False, "; ".join(over), pct, extra)
    return Verdict(BUYER, True, "inside the buyer's limit", pct, extra)


def late_quote(
    days_late: int, award_value: Decimal, cover_days: Decimal | None, lim: dict[str, Decimal]
) -> Verdict:
    """A late quote. With stock cover for the days late: the buyer up to the days and value limits, else Operations.
    Without cover (or no use measured, so the cover is unknown) production would wait: the Manager."""
    if cover_days is None or cover_days < D(days_late):
        return Verdict(MANAGER, False, "stock does not cover the days late, so production would wait")
    if days_late <= lim["buyer_max_days"] and award_value <= lim["buyer_max_value"]:
        return Verdict(BUYER, True, "stock covers the delay and it is inside the buyer's limit")
    return Verdict(OPERATIONS, False, "stock covers the delay; above the buyer's days or value limit")


def budget_topup(amount: Decimal, plant_used_pct: Decimal, lim: dict[str, Decimal]) -> Verdict:
    """A budget top-up: automatic up to the cap while the plant is under its percent; the Manager above the cap or with
    the plant over it; Finance in between (the plant exactly at the percent)."""
    if amount > lim["auto_max"]:
        return Verdict(MANAGER, False, "the top-up is above the automatic limit")
    if plant_used_pct > lim["plant_pct"]:
        return Verdict(MANAGER, False, f"the plant budget is {plant_used_pct}% used (limit {lim['plant_pct']}%)")
    if plant_used_pct == lim["plant_pct"]:
        return Verdict(FINANCE, False, f"the plant budget is at {plant_used_pct}% used")
    return Verdict(AUTO, True, "inside the automatic limit and the plant has room")


def price_rise(
    line_pct: Decimal, line_amount: Decimal, order_pct: Decimal, contract_item: bool, lim: dict[str, Decimal]
) -> Verdict:
    """A supplier's price rise: the buyer up to the percent and the rupees on a line and the percent on the whole order;
    the Manager above that, or on a contract item."""
    over = []
    if contract_item:
        over.append("the item is on a contract")
    if line_pct > lim["max_pct"]:
        over.append(f"the line rises {line_pct}% (limit {lim['max_pct']}%)")
    if line_amount > lim["max_line"]:
        over.append("the line rises by more than its amount limit")
    if order_pct > lim["max_order_pct"]:
        over.append(f"the order has risen {order_pct}% in all (limit {lim['max_order_pct']}%)")
    if over:
        return Verdict(MANAGER, False, "; ".join(over), line_pct, line_amount)
    return Verdict(BUYER, True, "inside the buyer's limit", line_pct, line_amount)


def split_value(this_order: Decimal, earlier: list[Decimal]) -> Decimal:
    """The value an order's approval tier is judged on: its own, plus earlier orders for the same item and supplier
    within the window (so splitting one purchase into small orders does not slip under the tier)."""
    return round_money(this_order + sum(earlier, D(0)))
