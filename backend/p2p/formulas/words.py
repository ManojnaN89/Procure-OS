"""Small helpers for the words people read: a count with its noun in the right number."""

import re


def count(n: int, noun: str, plural: str | None = None) -> str:
    """'1 line', '3 lines'; give the plural when adding an s is wrong ('1 person', '2 people')."""
    return f"{n} {noun if n == 1 else plural or noun + 's'}"


def place_words(name: str) -> str:
    """Read a place named 'Plant, Chakan (Pune)' as 'Chakan plant' in a sentence."""
    plant = re.fullmatch(r"Plant, (.+?)(?: \([^()]+\))?", name, flags=re.IGNORECASE)
    return f"{plant[1]} plant" if plant else name


_UNIT_WORDS = {
    "NOS": "pcs",
    "PCS": "pcs",
    "OTH": "other",
    "OTHER": "other",
    "KGS": "kg",
    "KG": "kg",
    "LTR": "litre",
    "LITRE": "litre",
    "MTR": "m",
    "M": "m",
}


def unit_words(code: str | None) -> str:
    """A unit's display label, preserving units specific to the company."""
    raw = (code or "").strip()
    return _UNIT_WORDS.get(raw.upper(), raw)


_BASELINE = {
    "invoice_date": "invoice",
    "receipt_date": "goods receipt",
    "acceptance_date": "acceptance",
    "R": "goods receipt",
    "A": "acceptance",
}
_DELIVERY = {
    "for_destination": "Delivered to our location",
    "ex_works": "Collected from your works",
    "door_delivery": "Delivered to the door",
}


def payment_terms_words(
    code: str | None, name: str | None = None, days: int | None = None, baseline: str | None = None
) -> str:
    """A stored payment-terms code in words ('30 days from invoice', never 'NET30'). From the terms table's days and
    baseline when given, else the code when it has the NET form, else the table's name."""
    raw = (code or "").strip()
    if days is not None:
        start = _BASELINE.get(baseline or "invoice_date", "invoice")
        if days == 0:
            return "Immediate on receipt of invoice" if start == "invoice" else f"Payment on {start}"
        return f"{days} days from {start}"
    upper = raw.upper()
    if upper.startswith("NET") and upper[3:].rstrip("RA").isdigit():
        number = upper[3:].rstrip("RA")
        if not number.strip("0"):
            return payment_terms_words(None, days=0, baseline=upper[-1])
        return f"{number} days from {_BASELINE.get(upper[-1], 'invoice')}"
    if name and name.strip():
        said = name.strip()
        said = said[4:] if said.lower().startswith("net ") else said
        return said[:1].upper() + said[1:]
    if not raw:
        return "As agreed"
    return "Immediate on receipt of invoice" if upper == "IMM" else raw.replace("_", " ")


def delivery_terms_words(code: str | None) -> str:
    """A stored delivery-terms code in words ('Delivered to our location', never 'for_destination')."""
    raw = (code or "").strip()
    if not raw:
        return "As agreed"
    return _DELIVERY.get(raw.lower()) or raw.replace("_", " ").capitalize()
