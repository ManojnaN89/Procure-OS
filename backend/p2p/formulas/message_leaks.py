"""What a negotiation message to a supplier must not hold (owner, 12 Dec): the buyer's target and walk-away, any other
supplier's price, and any other supplier's name.

The message is free text the buyer edits, so every number in it is read the way a person would read it: with or
without the rupee sign, commas or paise ("₹1,75,032.00", "175032", "1 75 032"), in lakh, crore or thousands ("1.75 L",
"1.75 lakh", "175k"), in words ("one lakh seventy five thousand"), as rupees and paise ("875 rupees and 16 paise") and as
a percentage ("2%", "two per cent"). Dates and document numbers are left out first, so a day or a year is not a price.

A number gives a secret away when it equals it, or when it is the secret rounded to the way the number is written
(within one step of its last digit: "875" or "876" for 875.16, "1.75 L" for 1,75,032) and the number is precise
enough to tell (three significant digits, or marked as money). A figure the message may hold (the ask, the quantity)
is never a leak when the number equals it. Derived figures (differences such as "₹56 apart") count only when marked
as money. Names: the full name, the name without "Pvt Ltd" and the like, its first two words and its first word (the
short name the screen shows), with "&" read as "and"; a word the message may hold (the item, the place, the
recipient's own name) is not a name on its own.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

PAISE = Decimal("0.01")
MAX_DIGITS = 15  # a longer run of digits is not an amount anyone writes; it is never read as one

# ---- reading numbers ------------------------------------------------------------------------------------------------

_MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_DAY = r"(?:3[01]|[12]\d|0?[1-9])(?:st|nd|rd|th)?"
_YEAR = r"(?:19|20)\d\d"
_DATES = [
    re.compile(rf"\b{_DAY}\s*(?:of\s+)?{_MONTHS}(?:\s*,?\s*'?(?:{_YEAR}|\d\d))?(?![\w])", re.IGNORECASE),
    re.compile(rf"\b{_MONTHS}\s*{_DAY}(?:\s*,?\s*{_YEAR})?(?![\w])", re.IGNORECASE),
    re.compile(rf"\b{_YEAR}-\d\d-\d\d\b"),
    re.compile(rf"\b{_DAY}[/.-](?:1[0-2]|0?[1-9])[/.-](?:{_YEAR}|\d\d)\b"),
    re.compile(rf"\b{_MONTHS}\s+{_YEAR}\b", re.IGNORECASE),
]
# document numbers: RFQ-2627-00067, PR-CKN-2627-00083, Q-2627-00012-R2 (letters, a year pair, a serial)
_DOCUMENT_NO = re.compile(r"\b[A-Z]{1,6}(?:-[A-Z]{2,6})*-\d{4}-\d{3,}(?:-R?\d{1,3})?\b")

_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fourty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}  # fmt: skip
_SCALES = {
    "hundred": 100, "thousand": 1000, "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000,
    "million": 1_000_000, "crore": 10_000_000, "crores": 10_000_000,
}  # fmt: skip
_NUMBER_WORD = "|".join(sorted([*_UNITS, *_SCALES], key=len, reverse=True))
_UNIT_WORD = "|".join(sorted(_UNITS, key=len, reverse=True))
_WORD_RUN = re.compile(rf"\b(?:{_UNIT_WORD})\b(?:[\s-]+(?:and[\s-]+)?(?:{_NUMBER_WORD})\b)*", re.IGNORECASE)

_MULTIPLIERS = {
    "l": 100_000, "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000, "lk": 100_000,
    "cr": 10_000_000, "crore": 10_000_000, "crores": 10_000_000, "k": 1000, "thousand": 1000,
    "mn": 1_000_000, "million": 1_000_000,
}  # fmt: skip
_MONEY_BEFORE = r"(?:₹|rs\.?|inr|rupees?)"
_MONEY_AFTER = r"(?:/-|rupees?|rs\b|inr\b)"


def _pattern(spaced: bool) -> re.Pattern[str]:
    """A number, with its money mark, multiplier and percent sign. `spaced` also reads digit groups split by spaces
    ("1 75 032"); both readings are used, so "100 875" is still 100 and 875."""
    group = r"(?:[\d,]|(?<=\d)[ \u00a0'](?=\d{2,3}(?!\d)))" if spaced else r"[\d,]"
    return re.compile(
        rf"(?:(?<![a-z])(?P<cur>{_MONEY_BEFORE})\s*)?"
        rf"(?<![\d.])(?P<num>\d{group}*(?:\.\d+)?)"
        r"(?:\s*(?P<mult>lakhs?|lacs?|lk|l|crores?|cr|k|thousand|million|mn)(?![a-z]))?"
        rf"(?P<after>\s*{_MONEY_AFTER})?"
        r"(?P<pct>\s*(?:%|per\s*cent\b|percent\b))?",
        re.IGNORECASE,
    )


_NUMBERS = (_pattern(spaced=False), _pattern(spaced=True))
_PAISE = re.compile(r"(\d+)\s*(?:rupees?|rs\.?)?\s*(?:and\s+)?(\d{1,2})\s*paise", re.IGNORECASE)
_GST_AFTER = re.compile(r"^\s*(?:i|c|s)?gst\b|^\s*tax\b", re.IGNORECASE)


@dataclass(frozen=True)
class Number:
    """A number as the message writes it."""

    value: Decimal
    step: Decimal  # one in the last digit written (875 -> 1; 1.75 L -> 1000; 875.16 -> 0.01)
    digits: int  # significant digits written
    money: bool  # marked as money: ₹, Rs, INR, rupees, /-
    percent: bool


def _words_value(run: str) -> int | None:
    """'one lakh seventy five thousand' -> 175000; None when the words are not one number."""
    total, current, seen = 0, 0, False
    for word in re.split(r"[\s-]+", run.lower()):
        if word in ("and", ""):
            continue
        if word in _UNITS:
            current += _UNITS[word]
            seen = True
        elif word == "hundred":
            current = (current or 1) * 100
            seen = True
        elif word in _SCALES:
            total += (current or 1) * _SCALES[word]
            current = 0
            seen = True
    return total + current if seen else None


def _digits(match: re.Match[str]) -> str:
    """Number words as digits, keeping how precise they are: 'one lakh seventy five thousand' -> '175 thousand'."""
    value = _words_value(match.group(0))
    if value is None:
        return " "
    last = re.split(r"[\s-]+", match.group(0).strip().lower())[-1]
    scale = {"thousand": "thousand", "lakh": "lakh", "lakhs": "lakh", "lac": "lakh", "lacs": "lakh",
             "crore": "crore", "crores": "crore", "million": "million"}.get(last)  # fmt: skip
    if scale and value % _SCALES[scale] == 0:
        return f" {value // _SCALES[scale]} {scale} "
    return f" {value} "


def _plain(message: str) -> str:
    """The message with dates and document numbers left out, words and rupees-and-paise written as digits."""
    out = _DOCUMENT_NO.sub(" ", message)
    for pattern in _DATES:
        out = pattern.sub(" ", out)
    out = _WORD_RUN.sub(_digits, out)
    return _PAISE.sub(lambda m: f"₹{m.group(1)}.{m.group(2).rjust(2, '0')}", out)


def _number(match: re.Match[str]) -> Number | None:
    raw = re.sub(r"[,\s ']", "", match.group("num"))
    if len(raw.replace(".", "")) > MAX_DIGITS:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    places = len(raw.partition(".")[2])
    step = Decimal(1).scaleb(-places)
    digits = len(raw.replace(".", "").lstrip("0")) or 1
    mult = (match.group("mult") or "").lower()
    if mult:
        factor = Decimal(_MULTIPLIERS[mult])
        value, step = value * factor, step * factor
    money = bool(
        match.group("cur") or match.group("after") or mult in ("l", "lakh", "lakhs", "lac", "lacs", "lk", "cr")
    )
    percent = bool(match.group("pct"))
    if percent and _GST_AFTER.match(match.string[match.end() :]):
        return None  # "18% GST" is a tax rate, not a figure of the negotiation
    return Number(value, step, digits, money, percent)


def numbers_in(message: str) -> list[Number]:
    """Every number in a message, read as a person would (see the module's note)."""
    plain = _plain(message)
    found: list[Number] = []
    for pattern in _NUMBERS:
        for match in pattern.finditer(plain):
            got = _number(match)
            if got is not None and got not in found:
                found.append(got)
    return found


def amounts_in(message: str) -> set[Decimal]:
    """Every number that is not a percentage, as a value: 1,75,032.00 and 1 75 032 are 175032."""
    return {n.value for n in numbers_in(message) if not n.percent}


# ---- what gives a figure away ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Secrets:
    """What the message must not say, and what it may."""

    amounts: set[Decimal] = field(default_factory=set)  # prices and totals: any number that matches is a leak
    derived: set[Decimal] = field(default_factory=set)  # differences and savings: a leak only when marked as money
    percents: set[Decimal] = field(default_factory=set)
    names: list[str] = field(default_factory=list)
    allowed_amounts: set[Decimal] = field(default_factory=set)  # the ask, the quantity
    allowed_percents: set[Decimal] = field(default_factory=set)  # the ask as a share off the supplier's own quote
    allowed_text: list[str] = field(default_factory=list)  # the item, the place, the recipient: their words are no name


def _near(n: Number, secret: Decimal) -> bool:
    if n.value == secret:
        return True
    precise = n.digits >= 3 or n.money
    return precise and abs(n.value - secret) < n.step


def _gives_amount(n: Number, s: Secrets) -> bool:
    if n.value in s.allowed_amounts:
        return False
    if any(_near(n, x) for x in s.amounts):
        return True
    return n.money and any(_near(n, x) for x in s.derived if x > 0)


def _gives_percent(n: Number, s: Secrets) -> bool:
    if n.value in (0, 100) or any(abs(n.value - a) < n.step for a in s.allowed_percents):
        return False
    return any(n.value == x or abs(n.value - x) < n.step for x in s.percents)


_WORDS = re.compile(r"walk[\s-]?away|\b(?:our|the|my)\s+(?:target|budget\s+limit|limit|ceiling)\b", re.IGNORECASE)
_LEGAL = {
    "pvt", "private", "ltd", "limited", "llp", "co", "company", "inc", "corp", "corporation", "and", "the", "m", "s",
    "ms", "opc",
}  # fmt: skip


def _norm(value: str) -> str:
    value = value.lower().replace("&", " and ")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value).split())


def aliases(name: str, allowed_text: Iterable[str] = ()) -> list[str]:
    """The ways a person may write a supplier's name: full, without its legal ending, its first two words, its first
    word. A single word the message may hold for another reason (the place, the item) is left out."""
    full = _norm(name)
    if any(ch.isdigit() for ch in full):
        return [full] if len(full) >= 4 else []  # a supplier code (SUP-003) only as written
    words = full.split()
    while words and words[-1] in _LEGAL:
        words.pop()
    while words and words[0] in ("m", "s", "ms", "the"):
        words.pop(0)
    found = [full, " ".join(words)]
    if len(words) > 1 and words[1] not in _LEGAL and len(words[0]) > 1:
        found.append(" ".join(words[:2]))
    allowed_words = {w for text in allowed_text for w in _norm(text).split()}
    if words and len(words[0]) >= 3 and words[0] not in allowed_words:
        found.append(words[0])
    return [a for a in dict.fromkeys(found) if a and (" " in a or (a not in allowed_words and len(a) >= 3))]


def _names_in(message: str, s: Secrets) -> list[str]:
    said = f" {_norm(message)} "
    squashed = said.replace(" ", "")
    hits = []
    for name in s.names:
        for alias in aliases(name, s.allowed_text):
            if f" {alias} " in said or (" " in alias and len(alias) >= 8 and alias.replace(" ", "") in squashed):
                hits.append(name)
                break
    return list(dict.fromkeys(hits))


def leaks(message: str, s: Secrets) -> list[str]:
    """What the message gives away; empty when it may go."""
    problems: list[str] = []
    found = numbers_in(message)
    if any(_gives_amount(n, s) for n in found if not n.percent):
        problems.append("a price the buyer keeps back")
    if any(_gives_percent(n, s) for n in found if n.percent):
        problems.append("a percentage that gives away the target or another quote")
    if _WORDS.search(message):
        problems.append("the words walk-away or target")
    problems += [f"the name of {name}" for name in _names_in(message, s)]
    return problems


def percent_of(part: Decimal, whole: Decimal) -> Decimal | None:
    """`part` as a percent of `whole`, two places half up (a message may write a share to one or two places)."""
    if whole <= 0:
        return None
    return (part / whole * 100).quantize(PAISE, rounding=ROUND_HALF_UP)
