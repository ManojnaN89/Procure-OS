"""The values a company knows to be sensitive, read from its own database (for ai_steps/masking.py).

A pattern cannot find a person's name or a supplier's street. The company's records can: app users, supplier legal names,
contacts (name, email, phone), addresses, bank accounts and holders, and our own company's name, PAN, GSTIN and address.
Each known value is looked for in the outgoing text whatever its form (case, spacing, hyphens inside a phone or account
number). The dictionary is read fresh for every model call, so a supplier added a minute ago is covered.
"""

import re
from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.ai_steps.masking_patterns import Span

# (kind, table, column): every row's value is a known sensitive value of that kind
SOURCES: tuple[tuple[str, str, str], ...] = (
    ("PERSON", "user_profile", "display_name"),
    ("SUPPLIER", "supplier", "legal_name"),
    ("SUPPLIER", "supplier", "trade_name"),
    ("PAN", "supplier", "pan"),
    ("GSTIN", "supplier", "gstin"),
    ("UDYAM", "supplier", "udyam_no"),
    ("SUPPLIER", "supplier_invitation", "name"),
    ("EMAIL", "supplier_invitation", "email"),
    ("PERSON", "supplier_contact", "name"),
    ("EMAIL", "supplier_contact", "email"),
    ("PHONE", "supplier_contact", "phone"),
    ("EMAIL", "supplier_portal_user", "canonical_email"),
    ("ADDRESS", "supplier_address", "address"),
    ("PIN", "supplier_address", "pincode"),
    ("GSTIN", "supplier_address", "gstin"),
    ("ACCOUNT", "supplier_bank_account", "account_no"),
    ("IFSC", "supplier_bank_account", "ifsc"),
    ("PERSON", "supplier_bank_account", "holder_name"),
    ("ACCOUNT", "supplier_bank_candidate", "account_no"),
    ("IFSC", "supplier_bank_candidate", "ifsc"),
    ("DOCNO", "supplier_document", "number"),
    ("COMPANY", "company", "legal_name"),
    ("COMPANY", "company", "short_name"),
    ("PAN", "company", "pan"),
    ("CIN", "company", "cin"),
    ("TAN", "company", "tan"),
    ("ADDRESS", "company", "registered_address"),
    ("COMPANY", "legal_entity", "legal_name"),
    ("PAN", "legal_entity", "pan"),
    ("CIN", "legal_entity", "cin"),
    ("GSTIN", "legal_entity", "gstin"),
    ("ADDRESS", "legal_entity", "registered_address"),
    ("ADDRESS", "location", "address"),
    ("PIN", "location", "pincode"),
    ("GSTIN", "location", "gstin"),
)
_DIGIT_KINDS = frozenset({"PHONE", "ACCOUNT", "PIN"})
# a short stored value would also match a date, an HSN code or an amount, and these kinds are not restored: a bank account has
# 9 to 18 digits, a document number at least 8 characters with a digit in it
_MIN_LENGTH = {
    "PERSON": 4, "SUPPLIER": 4, "COMPANY": 4, "ADDRESS": 8, "PHONE": 8, "ACCOUNT": 9, "PIN": 6, "DOCNO": 8, "UDYAM": 8,
}  # fmt: skip
_SUFFIX = re.compile(
    r"(?i)[\s,]+(?:pvt\.?\s*ltd\.?|private\s+limited|limited|ltd\.?|llp|llc|inc\.?|corporation|corp\.?|co\.?)$"
)
# words that are also a first name or surname somewhere: a lone token of a person's name is not masked when it is one
_COMMON_WORDS = frozenset(
    "will mark rose grace bill hope joy faith king bell stone ford long young brown green white black wood hill "
    "john jack paul page price rich sharp small strong buyer buyers store stores finance accounts account manager "
    "approver requester supplier vendor admin director purchase purchasing sales procure procurement engineer "
    "operations stock".split()
)


def _compact(value: str) -> str:
    return re.sub(r"[\s\-]", "", value)


@dataclass(frozen=True)
class Entry:
    kind: str
    value: str
    needle: str  # what to look for in the text, in its comparable form
    pattern: re.Pattern[str]

    @classmethod
    def make(cls, kind: str, value: str) -> "Entry | None":
        value = " ".join(value.split())
        if len(value) < _MIN_LENGTH.get(kind, 4) or (kind == "DOCNO" and not any(c.isdigit() for c in value)):
            return None
        if kind in _DIGIT_KINDS:
            digits = re.sub(r"\D", "", value)
            if kind == "PHONE" and len(digits) > 10:
                digits = digits[-10:]
            if len(digits) < _MIN_LENGTH[kind]:
                return None
            body = r"[\s\-]?".join(digits)
            prefix = r"(?:(?:\+|00)?91[\s\-]*)?0?" if kind == "PHONE" else ""
            return cls(kind, value, digits, re.compile(rf"(?<!\d){prefix}{body}(?!\d)"))
        words = r"\s+".join(re.escape(w) for w in value.split())
        return cls(kind, value, value.casefold(), re.compile(rf"(?<!\w){words}(?!\w)", re.IGNORECASE))


def _variants(kind: str, value: str) -> list[str]:
    """The ways a value is written besides in full: a company without its 'Pvt Ltd', a person by one name."""
    out = [value]
    if kind == "PERSON" and all(t.lower() in _COMMON_WORDS or len(t) < 3 for t in re.findall(r"[A-Za-z]+", value)):
        return []  # a "name" made only of ordinary words ('A Buyer', 'Store Manager') would mask our own wording
    if kind in ("SUPPLIER", "COMPANY"):
        short = _SUFFIX.sub("", value).strip()
        if short != value and len(short) >= 5:
            out.append(short)
    elif kind == "PERSON":
        out += [t for t in re.findall(r"[A-Za-z]{4,}", value) if t.lower() not in _COMMON_WORDS]
    return out


@dataclass
class Dictionary:
    entries: list[Entry] = field(default_factory=list)

    @classmethod
    def from_values(cls, values: list[tuple[str, str]]) -> "Dictionary":
        seen: set[tuple[str, str]] = set()
        entries: list[Entry] = []
        for kind, raw in values:
            for variant in _variants(kind, raw):
                entry = Entry.make(kind, variant)
                if entry is not None and (entry.kind, entry.needle) not in seen:
                    seen.add((entry.kind, entry.needle))
                    entries.append(entry)
        entries.sort(key=lambda e: len(e.needle), reverse=True)  # the longest value wins where two overlap
        return cls(entries)

    @classmethod
    def load(cls, db: Session) -> "Dictionary":
        values: list[tuple[str, str]] = []
        with db.begin_nested():  # a failed read must not poison the caller's transaction
            for kind, table, column in SOURCES:
                rows = db.execute(text(f"select distinct {column} from {table} where {column} is not null")).scalars()  # noqa: S608 - constants above
                values += [(kind, str(v)) for v in rows if str(v).strip()]
        return cls.from_values(values)

    def _hits(self, text_: str) -> list[Entry]:
        folded = " ".join(text_.split()).casefold()
        compact = _compact(text_)
        return [e for e in self.entries if (e.needle in compact if e.kind in _DIGIT_KINDS else e.needle in folded)]

    def spans(self, text_: str) -> list[Span]:
        return [Span(m.start(), m.end(), e.kind) for e in self._hits(text_) for m in e.pattern.finditer(text_)]

    def present(self, text_: str) -> Counter[str]:
        """The kinds of known value still written in the text (for the check made after masking), each once per find."""
        return Counter(e.kind for e in self._hits(text_) for _ in e.pattern.finditer(text_))
