"""The wording of the quotation request email: a template the company can edit, with a few fields filled in.

A field is a name in curly braces, like {items}. Only the fields listed here exist; anything else in braces is refused
when the template is saved, so a typo cannot reach a supplier. Filling the fields is plain text replacement, nothing is
evaluated.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

FIELDS = {
    "contact": "the supplier contact's name",
    "company": "your company",
    "reference": "the RFQ number",
    "due_date": "the date to reply by",
    "deliver_to": "where the goods go",
    "items": "the list of items and quantities",
    "validity": "how many days the prices must stay valid",
}
REQUIRED = ("items", "reference")  # without them the supplier would not know what to quote or which RFQ it is
MAX_LENGTH = 4000

DEFAULT_RFQ_TEMPLATE = (
    "Dear {contact},\n\n"
    "{company} invites you to quote for the items below.\n\n"
    "Reference: {reference}\n"
    "\n{items}\n\n"
    "An Excel form is attached. Quote each item's unit price, GST rate and estimated delivery date. "
    "Include payment days, warranty months, how long the offer is valid and whether freight is included. "
    "You can also attach your own quotation.\n\n"
    "Regards,\nProcurement, {company}\n"
)

REPLY = "Reply to this email with the filled quote sheet and keep the subject line, or submit through {link}."
VALIDITY = "Quote validity asked: at least {days} days from the date of your quotation."
STANDARD_TERMS = (
    "Prices: quote in INR excluding GST. Show GST separately. Mark freight, packing and insurance as included or extra.",
    "Packing: {packing}.",
    "Warranty: {warranty}.",
    "Inspection and rejection: goods will be checked against the order. Nonconforming goods may be rejected.",
    "Late delivery: any agreed delay damages will be stated in the purchase order.",
    "Governing law and jurisdiction: see the terms of the purchase order.",
)

# An explicit rule and named place take precedence over domestic delivery wording.
_INCOTERM = re.compile(
    r"^(?:Incoterms(?:®)?(?: 2020)?\s*[:\-]?\s*)?(EXW|FCA|CPT|CIP|DAP|DPU|DDP|FAS|FOB|CFR|CIF)\b", re.I
)
_FREIGHT_EXCLUDED = re.compile(
    r"\b(?:ex[\s_-]*works|freight[\s_-]+(?:is[\s_-]+)?(?:extra|excluded|separate|not[\s_-]+included|collect)"
    r"|exclud(?:e|es|ing)[\s_-]+freight|buyer[\s_-]+(?:collects|pays[\s_-]+freight))\b",
    re.I,
)
CLOSE_TIME = (
    "11:59 pm"  # quotes are taken until the end of the due date (`autopilot_buying.cutoff_of`), as the portal says
)


@dataclass(frozen=True)
class QuoteHeader:
    revision: int
    closing: str
    incoterms: str


def quote_header(rfq: Mapping[str, Any], *, place: str | None = None, city: str | None = None) -> QuoteHeader:
    terms = str(rfq.get("delivery_terms") or "").strip()
    destination = place or rfq.get("delivery_location") or "delivery location to be confirmed"
    origin = city or "supplier pickup location to be confirmed"
    if match := _INCOTERM.match(terms):
        code = match[1].upper()
        named = re.sub(r"^\s*\(?(?:Incoterms(?:®)?\s*)?2020\b\)?", "", terms[match.end() :]).strip(" ,:-–—()")
        if not named:
            if code in {"FAS", "FOB", "CFR", "CIF"}:
                named = "port to be confirmed"
            else:
                named = origin if code in {"EXW", "FCA"} else destination
    elif rfq.get("freight_included") is False or _FREIGHT_EXCLUDED.search(terms):
        code, named = "EXW", origin
    else:
        code, named = "DAP", destination
    return QuoteHeader(
        int(rfq.get("revision") or 1), f"{rfq['due_date']:%d %b %Y}, {CLOSE_TIME} IST", f"{code} {named}"
    )


# What a buyer is offered as a start when a supplier asks a question: the question, a promise of an answer, and the
# facts of the request that most questions are about. It is a draft; nobody sends it but the buyer.
QUESTION_REPLY = (
    "Dear {contact},\n\n"
    "Thank you for your question on {reference}:\n\n"
    "> {question}\n\n"
    "Our buyer will answer it shortly. Meanwhile, the request stands as follows.\n"
    "Please reply by: {due_date}\n"
    "Deliver to: {deliver_to}\n\n"
    "{items}\n\n"
    "Regards,\nProcurement, {company}\n"
)

_FIELD = re.compile(r"\{(\w*)\}")


def problems(template: str) -> list[str]:
    """What is wrong with a template, in words for the person editing it (empty when it is fine)."""
    found: list[str] = []
    if len(template) > MAX_LENGTH:
        found.append(f"the text is longer than {MAX_LENGTH} characters")
    names = _FIELD.findall(template)
    for name in sorted(set(names) - set(FIELDS)):
        found.append(f"{{{name}}} is not a field; the fields are " + ", ".join(f"{{{k}}}" for k in FIELDS))
    for name in REQUIRED:
        if name not in names:
            found.append(f"the text must contain {{{name}}} ({FIELDS[name]})")
    if "{" in _FIELD.sub("", template) or "}" in _FIELD.sub("", template):
        found.append("a curly brace is left over: write fields as {items}, with both braces")
    return found


def render(template: str, values: Mapping[str, str]) -> str:
    """The template with each field replaced by its value (a field with no value is left empty)."""
    return _FIELD.sub(lambda m: values.get(m.group(1), ""), template)


def request_subject(rfq_no: str, category: str | None = None) -> str:
    """The subject of the invitation mail: the RFQ number, and the category asked about when there is one."""
    return f"Request for quotation {rfq_no}" + (f": {category}" if category else "")


# ---- strategic sourcing: fixed words (D20, D45); nothing here is written by a model -------------------------------


def period_sentence(start: date, end: date) -> str:
    """Opens the item block of a period RFQ: prices are for orders in the period, the quantities only an estimate."""
    return (
        f"Prices are asked for the period {start:%d %b %Y} to {end:%d %b %Y}, for orders placed during it. "
        "The quantities are our estimate for the period, not a commitment to buy."
    )


AWARD_LETTER = (
    "Dear {contact},\n\n"
    "{company} has selected {supplier} for {reference}:\n"
    "{lines}\n"
    "for the period {period_from} to {period_to}, delivered to {location}.\n\n"
    "This is a notice of selection, not an order and not a commitment to buy. "
    "The rate contract {contract} is attached for your review: accept or decline it here: "
)
AWARD_LETTER_END = (
    "\n\nOrders will follow during the period as we need the goods.\n\nRegards,\nProcurement, {company}\n"
)

# a regret note never says a price, a quantity, a value or who was selected (D45)
REGRET_NOTE = (
    "Dear {contact},\n\n"
    "thank you for your quotation {quote} for {reference}. After comparing the offers we have not selected yours this "
    "time. We value your interest and hope to invite you again.\n\n"
    "Regards,\nProcurement, {company}\n"
)

# the note to a supplier that won nothing on an operational RFQ: no price, no winner, no reason
NOT_AWARDED = (
    "Dear {contact},\n\n"
    "Thank you for your quotation for {reference}; on this occasion we have placed the order elsewhere. "
    "We look forward to your quotes in future.\n\n"
    "Regards,\nProcurement, {company}\n"
)

# The closing date moved (block 6): fixed words to every invited supplier that has not declined; no model writes them.
EXTENSION = (
    "Dear {contact},\n\n"
    "The closing date of our request for quotation {reference} has changed. Please use the revised deadline below. "
    "A quote you have sent stands unless you revise it.\n\n"
    "Regards,\nProcurement, {company}\n"
)
