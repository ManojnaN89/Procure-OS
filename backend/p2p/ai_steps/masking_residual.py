"""The check made after masking: is anything sensitive still in what is about to be sent?

It is written apart from the masker's patterns on purpose (a bug in one is not a bug in the other) and a little wider:
a value shaped like a PAN, GSTIN, Aadhaar, IFSC, account, phone or email, any value the company's records know, and the
wording of an identity or bank document (a PAN card, a cancelled cheque, a GST certificate). A hit means the call is not
made. Only the kinds and counts are reported, never the values.
"""

import re
from collections import Counter

from p2p.ai_steps.adapters import ModelError
from p2p.ai_steps.masking import PLACEHOLDER
from p2p.ai_steps.masking_dictionary import Dictionary

_SHAPES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"[\w.+\-]+@[\w\-]+\.[\w.\-]+")),
    ("gstin", re.compile(r"(?<![A-Za-z0-9])\d{2}[A-Za-z]{5}\d{4}[A-Za-z][A-Za-z0-9][Zz][A-Za-z0-9]")),
    ("pan", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{5}\d{4}[A-Za-z](?![A-Za-z0-9])")),
    ("aadhaar", re.compile(r"(?<!\d)\d{4}[ \-]\d{4}[ \-]\d{4}(?!\d)")),
    ("aadhaar", re.compile(r"(?i)aadhaa?r[^\d\n]{0,30}\d{4}[ \-]?\d{4}[ \-]?\d{4}(?!\d)")),
    ("udyam", re.compile(r"(?i)(?<![a-z0-9])udyam[\W_]*[a-z]{2}[\W_]*\d{2}[\W_]*\d{7}(?!\d)")),
    ("ifsc", re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{4}0[A-Za-z0-9]{6}(?![A-Za-z0-9])")),
    ("account", re.compile(r"(?i)(?:account|a/c|acct|\bac\b|iban)[^\n]{0,40}?(?<!\d)\d(?:[ \-]?\d){8,17}(?!\d)")),
    ("phone", re.compile(r"(?<![\w/.,\[])(?<!\d-)(?:(?:\+|00)91[\s\-.]*)?\(?0?[6-9]\d{9}(?!\d)")),
    ("phone", re.compile(r"\+91[\s\-.]*\(?0?\)?[\s\-.]*\d{5}[\s\-.]?\d{5}")),
    ("phone", re.compile(r"(?<![\w/.,\[])(?<!\d-)[6-9]\d{4}[\s\-]\d{5}(?!\d)")),
    ("phone", re.compile(r"(?<![\w/.,\[])(?<!\d-)\(?0\d{2,4}\)?[\s\-]\d{3,4}[\s\-]\d{3,4}(?!\d)")),
    ("phone", re.compile(r"(?<![\w/.,\[])(?<!\d-)\(?0\d{2,4}\)?[\s\-]\d{6,8}(?!\d)")),
)
# What an identity or bank document says about itself. The first group is enough alone; the others come in pairs.
_DOCUMENT_ALONE = (
    "unique identification authority of india",
    "udyam registration certificate",
    "form gst reg-06",
    "gst reg-06",
    "⑆",  # the MICR band printed on a cheque
)
_DOCUMENT_PAIRS = (
    ("income tax department", "permanent account number"),
    ("income tax department", "permanent account no"),
    ("registration certificate", "goods and services tax"),
    ("pay", "or bearer"),
)
# Wording that also appears in an ordinary mail ("the cancelled cheque is attached"): enough to keep a whole attachment
# away from a model, not enough to refuse a mail.
_DOCUMENT_LOOSE = (("cancelled", "cheque"), ("canceled", "check"), ("to whom it may concern", "account number"))
_DOCUMENT_NAME = re.compile(
    r"(?i)(pan[\s_\-]?card|cancel+ed[\s_\-]?(?:che(?:que|ck)|cheque)|aadhaa?r|gst[\s_\-]?(?:cert|reg)|bank[\s_\-]?"
    r"(?:letter|details|proof|certificate)|udyam|passport|voter[\s_\-]?id|driving[\s_\-]?licen[cs]e)"
)


class UnsafePayload(ModelError):
    """The call was not made: the text to send still held something sensitive after masking."""


def document_kind(text: str, filename: str = "", *, loose: bool = False) -> str | None:
    """Whether this is an identity or bank document, from its words (and, when `loose`, its file name and softer
    wording), or None. Code only: a document that is one is read by code and never goes to a model."""
    folded = " ".join(text.split()).casefold()
    pairs = (*_DOCUMENT_PAIRS, *_DOCUMENT_LOOSE) if loose else _DOCUMENT_PAIRS
    if (
        any(marker in folded for marker in _DOCUMENT_ALONE)
        or any(a in folded and b in folded for a, b in pairs)
        or (loose and filename and _DOCUMENT_NAME.search(filename))
    ):
        return "identity_or_bank_document"
    return None


# a number after the country code, however it is grouped: nine or more digits behind "+91" is a phone number
_INTERNATIONAL = re.compile(r"(?:\+|(?<!\d)00)91[\s\-.()]*\d[\d\s\-.()]{6,17}\d")


def _international_phones(text: str) -> int:
    return sum(
        1
        for m in _INTERNATIONAL.finditer(text)
        if sum(c.isdigit() for c in m.group()) - (4 if m.group().startswith("00") else 2) >= 9
    )


def scan(text: str, dictionary: Dictionary | None = None) -> Counter[str]:
    """What is still in the text, as kinds and counts (never the values). Our own placeholders ([PERSON-1]) are not
    looked at: a person called "Person" must not make every masked payload unsafe."""
    text = PLACEHOLDER.sub(" ", text)
    found: Counter[str] = Counter()
    for kind, pattern in _SHAPES:
        found[kind] += sum(1 for _ in pattern.finditer(text))
    found["phone"] += _international_phones(text)
    if dictionary is not None:
        found.update({kind.lower(): n for kind, n in dictionary.present(text).items()})
    if document_kind(text):
        found["identity_document"] += 1
    return +found  # drops the zero counts


def check(texts: list[str], dictionary: Dictionary | None) -> None:
    """Raise UnsafePayload when any text still holds a sensitive value."""
    found: Counter[str] = Counter()
    for t in texts:
        found.update(scan(t, dictionary))
    if found:
        kinds = ", ".join(f"{kind} {n}" for kind, n in sorted(found.items()))
        raise UnsafePayload(f"Not sent to a model: the text still held sensitive data after masking ({kinds}).")
