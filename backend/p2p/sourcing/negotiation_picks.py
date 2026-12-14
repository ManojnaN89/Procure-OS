"""The items one message to one supplier asks about (owner, 14 Dec): which are ticked and what each asks for.

A round sends one message to a supplier that lists every item of the RFQ ticked for it, each with its own ask (round 1 the
last price paid, the final round the target; an item never bought here goes straight to one best-and-final ask at the
target, or with no target to a request for its best and final price with no figure). Per item the default ticks are the
lead and the next two cheapest suppliers that replied (the map's `tick`); the buyer may untick. Reads the map's items only.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from p2p.formulas import negotiation as figures
from p2p.formulas.money import format_inr, round_money


class AskError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Pick:
    """One item of the message: the map's item, this supplier's lane, the round's ask and the price this message asks."""

    item: dict[str, Any]
    lane: dict[str, Any]
    ask: figures.RoundAsk
    price: Decimal | None  # None: no figure is sent


def lane_of(item: dict[str, Any], supplier: str) -> dict[str, Any] | None:
    return next((x for x in item["lanes"] if x["supplier"] == supplier and x["eligible"]), None)


def refusal(item: dict[str, Any], supplier: str) -> str | None:
    """Why this supplier cannot be asked about this item, or None."""
    lane = lane_of(item, supplier)
    if lane is None:
        return "That supplier has no quote that can be awarded for this item."
    if not item["suggested"]:
        return "This item is not one the company negotiates."
    if item["awarded"]:
        return "This item is already awarded."
    if not item["open"]:
        return "The best offer is already inside the target."
    if (item["plan"] is None or item["plan"]["ask"] is None) and lane["asked_before"]:
        return "This supplier was already asked for its best and final price on this item."
    return None


def default_lines(items: list[dict[str, Any]], supplier: str, opener: int) -> list[int]:
    """The items ticked for this supplier: those it is among the lead and next two cheapest on, and the one the buyer
    opened the panel from. An item it cannot be asked about is left out, not refused."""
    out = []
    for item in items:
        lane = lane_of(item, supplier)
        if refusal(item, supplier) is None and lane is not None and (lane["tick"] or item["line"] == opener):
            out.append(int(item["line"]))
    return out


def round_ask(item: dict[str, Any], final: bool) -> figures.RoundAsk:
    plan = item["plan"]
    if plan is None:
        return figures.round_ask(None, final)
    ask = Decimal(plan["ask"]) if plan["ask"] else None
    basis = figures.Reference(plan["target_basis"], Decimal(plan["target"]), None, "") if plan["target_basis"] else None
    return figures.round_ask(
        figures.Plan(ask, Decimal(plan["target"]), Decimal(plan["walk_away"]), Decimal(plan["best"]), basis), final
    )


def too_high(most: Decimal, final: bool) -> AskError:
    why = "the target is the most to ask in the last round" if final else "the last price paid is the most to ask"
    return AskError(f"Ask for {format_inr(most)} or less: {why}.", 422)


def resolve(
    items: list[dict[str, Any]], supplier: str, lines: list[int], final: bool, prices: dict[int, Decimal]
) -> list[Pick]:
    """The picks for these lines, each at the round's ask or at a lower price the buyer set. A line that cannot be asked
    about is refused by name."""
    by_line = {int(i["line"]): i for i in items}
    picks = []
    for number in sorted(set(lines)):
        item = by_line.get(number)
        if item is None:
            raise AskError(f"Item {number} is not on this RFQ.", 422)
        why = refusal(item, supplier)
        if why:
            raise AskError(f"{item['name']}: {why}", 422)
        got = round_ask(item, final)
        price = got.price
        if price is not None and number in prices:
            if prices[number] <= 0 or prices[number] > price:
                raise too_high(price, final)
            price = round_money(prices[number])
        lane = lane_of(item, supplier)
        assert lane is not None
        picks.append(Pick(item, lane, got, price))
    if not picks:
        raise AskError("Tick at least one item to ask this supplier about.", 422)
    return picks
