"""The negotiation message to one supplier about several items (owner, 14 Dec): one message, every ticked item with its
own ask. Written from a template by the engine, never by a model (a model would have several asks and the targets of
other items in front of it); the buyer may edit it, and the same check runs again when the buyer sends. The single-item
message with a figure is the one in negotiation_message.py.

An ask is a price per unit before GST; an item with no figure asks for the supplier's best and final price. A message
is refused when it holds the walk-away, a target it does not ask, another supplier's price or name, or when it leaves an
ask, an item, the reply-by date or the best-and-final request out.
"""

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from p2p.ai_steps.evidence import contains_text
from p2p.ai_steps.negotiation_message import FREIGHT, rupees, says_date
from p2p.formulas import message_leaks as leaks
from p2p.formulas.money import round_money
from p2p.formulas.words import unit_words


@dataclass
class Ask:
    """One item of the message."""

    item_name: str
    qty: Decimal
    uom: str | None
    price: Decimal | None  # None: its best and final price, no figure
    best_final: bool = False  # asked for its best and final price whatever the round
    from_target: bool = False  # the price is the item's target, not the last price paid


@dataclass
class RoundFacts:
    supplier_name: str
    location: str
    reply_by: date
    asks: list[Ask]
    freight: str = "extra"  # the asks are net prices: freight and packing stay as quoted
    final: bool = False  # the round is the last one
    buyer: str = ""
    company: str = ""
    secrets: leaks.Secrets = field(default_factory=leaks.Secrets)

    @property
    def best_and_final(self) -> bool:
        return self.final or any(a.best_final or a.price is None for a in self.asks)


def _unit(ask: Ask) -> str:
    label = unit_words(ask.uom).lower()
    return "piece" if label == "pcs" else label or "unit"


def _line(n: int, ask: Ask, final: bool) -> str:
    qty = f"{ask.qty.normalize():f}"
    unit = unit_words(ask.uom).lower()
    quantity = f"{qty} {unit}".strip()
    if ask.price is None:
        return f"{n}. {ask.item_name}, {quantity}: your best and final price a {_unit(ask)}"
    tail = " (best and final)" if ask.best_final and not final else ""
    return f"{n}. {ask.item_name}, {quantity}: {rupees(ask.price)} a {_unit(ask)}{tail}"


def template(f: RoundFacts) -> str:
    terms = FREIGHT.get(f.freight, FREIGHT["included"])
    reply = f"{f.reply_by:%A} {f.reply_by.day} {f.reply_by:%b %Y}"
    lines = "\n".join(_line(n, ask, f.final) for n, ask in enumerate(f.asks, start=1))
    opening = f"Dear {f.supplier_name} team,\n\nThank you for your quote. We would like to place this order with you. "
    closing = f"\n\nRegards,\n{f.buyer}\n{f.company}".rstrip()
    if f.final:
        body = (
            f"We can close at these prices, delivered to {f.location}, {terms}, before GST. Other terms as quoted. "
            f"Please confirm, or send your best and final offer by {reply}.\n\n{lines}"
        )
    else:
        body = (
            f"To do so we need the prices closer to our budget. Could you deliver to {f.location}, {terms}, at these "
            f"prices before GST? Other terms as quoted. For an item where we ask for your best and final price, that "
            f"is the one to send.\n\n{lines}\n\nPlease reply by {reply}."
        )
    return f"{opening}{body}{closing}"


def _may_say(a: Ask, s: leaks.Secrets) -> list[Decimal]:
    """The asked price and its line total. A price taken from the target is never allowed when it equals a figure the
    buyer keeps back (another supplier's quote, a walk-away): the check then refuses the message."""
    if a.price is None:
        return []
    out = [a.price, round_money(a.price * a.qty)]
    return [x for x in out if not (a.from_target and x in s.amounts)]


def problems(message: str, f: RoundFacts) -> list[str]:
    """Why a message may not go to the supplier: it gives something away, or it no longer asks."""
    s = f.secrets
    amounts = {x for a in f.asks for x in (a.qty, *_may_say(a, s))}
    may = replace(
        s,
        allowed_amounts={*amounts, *s.allowed_amounts},
        allowed_text=[
            *(a.item_name for a in f.asks), f.location, f.supplier_name, f.company, f.buyer, *s.allowed_text,
        ],
    )  # fmt: skip
    out = leaks.leaks(message, may)
    said = leaks.amounts_in(message)
    for a in f.asks:
        if a.price is not None and a.price not in said:
            out.append(f"the price asked for {a.item_name} is missing")
        if not contains_text(message, a.item_name):
            out.append(f"{a.item_name} is not named")
    if not says_date(message, f.reply_by):
        out.append("the reply-by date is missing or different")
    if f.best_and_final and "best and final" not in message.lower():
        out.append("no request for the best and final offer")
    return out
