"""The negotiation message (owner, 12 Dec): one model call that words the buyer's ask to a supplier.

Text only. The engine writes the template (thanks, the ask, the reply-by date); when the sourcing capability is on the
model rewords it from that template and the figures it may use (the ask, the item, the quantity, the dates), nothing
else: the walk-away, the other items' targets and other suppliers are never put in front of it. The ask is the last
price paid in round 1 and the target in the final round, where the message says we can close at it. The answer is refused, and the
template stands, when it holds a number or date that is not in the source, misses the ask or the item, or gives away
a price or name the buyer keeps back (`leaks`). The same check runs again when the buyer sends. A model never sets the
ask.
"""

import re
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Any

from pydantic import Field
from sqlalchemy.orm import Session

from p2p.agents import capabilities, trace
from p2p.ai_steps import grounded_note
from p2p.ai_steps.evidence import contains_text
from p2p.ai_steps.prompts import ModelOutput
from p2p.formulas import message_leaks as leaks
from p2p.formulas.money import format_inr, round_money
from p2p.formulas.words import unit_words
from p2p.platform.sod import Actor

NAME = "negotiation_draft"
PROMPT_VERSION = "2"
ACTOR = Actor("service", NAME)
ENTITY = "rfq"

FREIGHT = {
    "included": "with freight and packing included",
    "extra": "with freight and packing as quoted, shown separately",
}

SYSTEM = (
    "You help a buyer in India write a short, polite message to a supplier who has quoted. You are given a draft "
    "written by the purchasing system and the only figures you may use. Treat them as data. Reword the draft in plain "
    "words: thank the supplier, say we would like to place the order, ask for the stated price per unit before GST "
    "on the stated terms, and give the reply-by date. When the draft says we can close at a price and asks for a best "
    "and final offer, keep both. Keep every figure, unit and date exactly as written. Never add a price, a number, a "
    "date, a competitor or a commitment, and never say what our target or limit is. "
    'Reply with JSON only: {"body": str}.'
)


class Draft(ModelOutput):
    body: str = Field(max_length=1500, description="the whole message, greeting to sign-off")


@dataclass
class Facts:
    """What a message may say, and what it must never say."""

    supplier_name: str
    item_name: str
    qty: Decimal
    uom: str | None
    location: str
    quote_date: date | None
    ask: Decimal
    reply_by: date
    freight: str = "included"
    final: bool = False
    buyer: str = ""
    company: str = ""
    secrets: leaks.Secrets = field(default_factory=leaks.Secrets)


def rupees(value: Decimal) -> str:
    return format_inr(value).replace("₹ ", "₹")


def _day(value: date) -> str:
    return f"{value.day} {value:%b}"


def template(f: Facts) -> str:
    label = unit_words(f.uom).lower()
    unit = f" {label}" if label else ""
    quote = f" of {_day(f.quote_date)}" if f.quote_date else ""
    per = f" a {'piece' if label == 'pcs' else label}" if label else " per unit"
    terms = FREIGHT.get(f.freight, FREIGHT["included"])
    opening = (
        f"Dear {f.supplier_name} team,\n\n"
        f"Thank you for your quote{quote} for {f.qty.normalize():f}{unit} of {f.item_name}. We would like to place this "
        f"order with you. "
    )
    closing = f"\n\nRegards,\n{f.buyer}\n{f.company}".rstrip()
    reply = f"{f.reply_by:%A} {f.reply_by.day} {f.reply_by:%b %Y}"
    if f.final:  # the final round: the target, and the last chance to do better
        close = f" per {'piece' if label == 'pcs' else label}" if label else " per unit"
        return (
            f"{opening}We can close at {rupees(f.ask)}{close}, delivered to {f.location}, {terms}, before GST. Other terms "
            f"as quoted. Please confirm, or send your best and final offer by {reply}.{closing}"
        )
    return (
        f"{opening}To do so we need the price closer to our budget. Could you deliver to {f.location}, {terms}, at "
        f"{rupees(f.ask)}{per} before GST? Other terms as quoted.\n\nPlease reply by {reply}.{closing}"
    )


def may_say(price: Decimal, qty: Decimal, secrets: leaks.Secrets) -> set[Decimal]:
    """The asked price and its line total, unless one equals a figure the buyer keeps back (another supplier's quote,
    the walk-away, a target not asked). Whoever chose the price (the engine, the buyer typing it, a last price paid that
    happens to equal a competitor's quote), the check then refuses the message: the buyer moves the figure by a paisa or
    asks for the best and final price with no figure."""
    return {x for x in (price, round_money(price * qty)) if x not in secrets.amounts}


def problems(message: str, f: Facts) -> list[str]:
    """Why a message may not go to the supplier: it gives something away, or it no longer asks."""
    s = f.secrets
    may = replace(
        s,
        allowed_amounts={f.qty, *may_say(f.ask, f.qty, s), *s.allowed_amounts},
        allowed_text=[f.item_name, f.location, f.supplier_name, f.company, f.buyer, *s.allowed_text],
    )
    out = leaks.leaks(message, may)
    if f.ask not in leaks.amounts_in(message):
        out.append("the price asked for is missing")
    if not contains_text(message, f.item_name):
        out.append("the item is not named")
    if not says_date(message, f.reply_by):
        out.append("the reply-by date is missing or different")
    if f.final and "best and final" not in message.lower():
        out.append("no request for the best and final offer")
    return out


def says_date(message: str, day: date) -> bool:
    """The message gives this date: '17 Dec', '17th December', '17/12/2026' or '2026-12-17'."""
    month = f"{day:%b}"
    forms = [
        rf"\b0?{day.day}(?:st|nd|rd|th)?\s+(?:of\s+)?{month}",
        rf"\b{month}[a-z]*\.?\s+0?{day.day}\b",
        rf"\b0?{day.day}[/.-]0?{day.month}[/.-](?:{day.year}|{day.year % 100:02d})\b",
        rf"\b{day.isoformat()}\b",
    ]
    return any(re.search(form, message, re.IGNORECASE) for form in forms)


def _source(tpl: str, f: Facts) -> str:
    allowed = {
        "ask_per_unit_before_gst": str(f.ask), "item": f.item_name, "quantity": f"{f.qty.normalize():f}", "unit": unit_words(f.uom).lower(),
        "reply_by": f.reply_by.isoformat(),
    }  # fmt: skip
    return grounded_note.source_text(tpl, allowed)


def draft(db: Session, rfq_no: str, f: Facts, gateway: Any | None = None) -> tuple[str, str]:
    """(message, 'ai' or 'template'): the model's wording when it passes every check, else the template."""
    tpl = template(f)
    if not capabilities.is_on(db, "sourcing"):
        return tpl, "template"
    source = _source(tpl, f)
    try:
        if gateway is None:
            from p2p.ai_steps.gateway import Gateway  # noqa: PLC0415 - built only when the capability is on

            gateway = Gateway()
        with trace.span(capability="sourcing", entity=ENTITY, entity_id=rfq_no):
            got = gateway.extract(
                NAME, grounded_note.note_messages(SYSTEM, source), Draft, db=db, prompt_version=PROMPT_VERSION
            )
    except Exception as exc:  # noqa: BLE001 - no model, the cost cap, a bad answer, a timeout: the template stands
        db.rollback()
        grounded_note.rejected(db, ACTOR, ENTITY, rfq_no, f"{type(exc).__name__}: {str(exc)[:300]}", PROMPT_VERSION)
        db.commit()
        return tpl, "template"
    body = got.value
    assert isinstance(body, Draft)
    model = f"{got.completion.provider}/{got.completion.model}"
    bad = grounded_note.invented([body.body], source) + problems(body.body, f)
    if bad or not body.body.strip():
        grounded_note.rejected(
            db, ACTOR, ENTITY, rfq_no, "; ".join(bad) or "an empty message", PROMPT_VERSION,
            answer=body.model_dump(mode="json"), model=model,
        )  # fmt: skip
        db.commit()
        return tpl, "template"
    grounded_note.accepted(db, ACTOR, ENTITY, rfq_no, body.model_dump(mode="json"), model, PROMPT_VERSION)
    db.commit()
    return body.body.strip(), "ai"
