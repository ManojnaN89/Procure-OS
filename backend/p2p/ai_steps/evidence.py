"""FR38: evidence check. Every value a model extracted must appear in the source text.

Values are compared after normalising: text ignores case, punctuation and spacing; numbers ignore thousands separators
(including Indian grouping) and read 'lakh', 'crore' and 'k'; dates are read in the common Indian formats. A value that
is not found is a failure: the model may have made it up, so a person must look at it.
"""

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

_UNITS = {
    "lakh": Decimal(100_000),
    "lac": Decimal(100_000),
    "crore": Decimal(10_000_000),
    "cr": Decimal(10_000_000),
    "thousand": Decimal(1000),
    "k": Decimal(1000),
}
_NUMBER = re.compile(
    r"(?:(?<![\w.])|(?<=[Rr]s\.))(\d{1,3}(?:,\d{2,3})+|\d+)(?:\.(\d+))?(?:\s*(lakhs?|lacs?|crores?|cr|thousand|k)\b)?",
    re.IGNORECASE,
)
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DMY = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b")
_NAMED = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?[\s./-]*([A-Za-z]{3,9})\.?,?[\s./-]*(\d{4})\b")
_MONTH_FIRST = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b")
_MONTH_NAMES = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)
_MONTHS = {form: i for i, name in enumerate(_MONTH_NAMES, 1) for form in (name, name[:3])}
_MONTHS["sept"] = 9


@dataclass(frozen=True)
class EvidenceFailure:
    path: str
    value: Any
    reason: str


def normalise_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(re.sub(r"[^\w\s]", " ", value).split())


def number_spans(source: str) -> Iterator[tuple[int, int, Decimal]]:
    for m in _NUMBER.finditer(source):
        digits = m.group(1).replace(",", "") + (f".{m.group(2)}" if m.group(2) else "")
        value = Decimal(digits)
        unit = (m.group(3) or "").lower().rstrip("s")
        yield m.start(), m.end(), value * _UNITS[unit] if unit in _UNITS else value


def numbers_in(source: str) -> set[Decimal]:
    return {value for _, _, value in number_spans(source)}


def date_spans(source: str) -> Iterator[tuple[int, int, date]]:
    for pattern in (_ISO, _DMY, _NAMED, _MONTH_FIRST):
        for m in pattern.finditer(source):
            if pattern is _ISO:
                y, mo, d = map(int, m.groups())
            elif pattern is _DMY:
                d, mo, y = map(int, m.groups())
            else:
                d_text, name, y_text = m.groups() if pattern is _NAMED else (m[2], m[1], m[3])
                d, mo, y = int(d_text), _MONTHS.get(name.lower(), 0), int(y_text)
            try:
                value = date(y, mo, d)
            except ValueError:
                continue
            yield m.start(), m.end(), value


def dates_in(source: str) -> set[date]:
    return {value for _, _, value in date_spans(source)}


def literal_numbers(source: str) -> Iterator[tuple[int, int, Decimal]]:
    """Numbers outside dates and identifiers, with their source positions and signs."""
    dates = [(start, end) for start, end, _ in date_spans(source)]
    for start, end, value in number_spans(source):
        if any(start < last and end > first for first, last in dates):
            continue
        before, after = source[:start], source[end:]
        if re.search(r"(?:\w[-/]|\d[.,])$", before) or re.match(r"(?:[-/]\d|[.,]\d)", after):
            continue
        if before.endswith(("-", "−")):
            start -= 1
            value = -value
        elif re.search(r"[-−]\s*(?:₹|\b(?:INR|Rs\.?))\s*$", before, re.I):
            value = -value
        yield start, end, value


def contains_text(source: str, value: str) -> bool:
    needle = normalise_text(value)
    return bool(needle) and f" {needle} " in f" {normalise_text(source)} "


_UNIT_NAMES = {
    "ea": "each", "nos": "each", "no": "each", "pcs": "each", "pc": "each", "piece": "each", "pieces": "each",
    "unit": "each", "units": "each", "number": "each", "numbers": "each", "kgs": "kg", "kilogram": "kg",
    "kilograms": "kg", "mtr": "metre", "mtrs": "metre", "meter": "metre", "meters": "metre", "metres": "metre",
    "ltr": "litre", "ltrs": "litre", "litres": "litre", "mt": "tonne", "tonnes": "tonne",
    "boxes": "box", "sets": "set", "packs": "pack", "pairs": "pair",
}  # fmt: skip


def canonical_unit(value: str) -> str:
    """Combine aliases for one unit. Unit conversion belongs to the item master."""
    word = normalise_text(value)
    return _UNIT_NAMES.get(word, word)


def read_unit(text: str) -> str | None:
    word = re.match(r"\s*([A-Za-z]+)\b", text)
    if word:
        unit = canonical_unit(word[1])
        if unit in _UNIT_NAMES.values():
            return unit
    return None


def _values(obj: Any, path: str) -> list[tuple[str, Any]]:
    """Values at a path such as 'supplier' or 'lines[].qty'. A missing field gives nothing."""
    head, _, rest = path.partition(".")
    many = head.endswith("[]")
    key = head[:-2] if many else head
    value = obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)
    if value is None:
        return []
    if many:
        out: list[tuple[str, Any]] = []
        for i, item in enumerate(value):
            out.extend(
                (f"{key}[{i}]" + (f".{p}" if p else ""), v) for p, v in (_values(item, rest) if rest else [("", item)])
            )
        return out
    if rest:
        return [(f"{key}.{p}", v) for p, v in _values(value, rest)]
    return [(key, value)]


def check_evidence(extracted: Any, source: str, paths: list[str]) -> list[EvidenceFailure]:
    """Return the values at the given paths that cannot be found in the source text."""
    norm_source = normalise_text(source)
    nums, dts = numbers_in(source), dates_in(source)
    nums.update(value for _, _, value in literal_numbers(source) if value < 0)
    failures: list[EvidenceFailure] = []
    for path in paths:
        for where, value in _values(extracted, path):
            if value is None or isinstance(value, bool):
                continue
            if isinstance(value, datetime):
                value = value.date()
            if isinstance(value, date):
                ok, kind = value in dts, "date"
            elif isinstance(value, int | float | Decimal):
                ok, kind = Decimal(str(value)) in nums, "number"
            else:
                text_value = normalise_text(str(value))
                ok, kind = bool(text_value) and f" {text_value} " in f" {norm_source} ", "text"
            if not ok:
                failures.append(EvidenceFailure(where, value, f"{kind} not found in the source"))
    return failures
