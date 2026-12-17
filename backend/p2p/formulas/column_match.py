"""Deterministic suggestions for mapping an upload's headers onto a schema."""

import csv
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from functools import cache
from pathlib import Path

ALIAS_VERSION = 1
_ALIAS_PATH = Path(__file__).resolve().parents[3] / "data" / "reference" / f"column_aliases_v{ALIAS_VERSION}.csv"
_FUZZY_MINIMUM = 0.72


@dataclass(frozen=True)
class Column:
    name: str
    label: str
    sql_type: str
    required: bool


@dataclass(frozen=True)
class Match:
    column: Column
    header: str | None
    confidence: str  # High, Check or Missing
    method: str
    score: float | None = None


def normalise(label: str) -> str:
    label = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", label)
    words = re.findall(r"[^\W_]+", label.casefold())
    return "".join(_singular(word) for word in words)


def _singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        word = word[:-3] + "y"
    elif word.endswith(("ches", "shes", "xes", "sses")):
        word = word[:-2]
    elif len(word) > 3 and word.endswith("s") and not word.endswith(("is", "ss", "us")):
        word = word[:-1]
    return "code" if word in {"no", "number", "num"} else word


@cache
def aliases(kind: str) -> dict[str, tuple[str, ...]]:
    """The reference version shipped with the app, with global and file-specific aliases."""
    names: dict[str, list[str]] = {}
    with _ALIAS_PATH.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            if row["kind"] in ("*", kind):
                names.setdefault(row["column"], []).append(row["alias"])
    return {column: tuple(labels) for column, labels in names.items()}


def _sample_type(values: Sequence[str]) -> str:
    types = set()
    for value in values:
        if not value or not value.strip():
            continue
        try:
            date.fromisoformat(value)
        except ValueError:
            try:
                types.add("number" if Decimal(value).is_finite() else "text")
            except InvalidOperation:
                try:
                    datetime.fromisoformat(value)
                except ValueError:
                    types.add("text")
                else:
                    types.add("date")
        else:
            types.add("date")
    return next(iter(types)) if len(types) == 1 else ""


@dataclass(frozen=True)
class _Candidate:
    column: Column
    header: str
    method: str
    score: float
    type_fit: int = 0


def propose(
    columns: Sequence[Column],
    headers: Sequence[str],
    samples: Mapping[str, Sequence[str]],
    synonyms: Mapping[str, Sequence[str]],
) -> list[Match]:
    """Match exact headers first, then unique strong matches, then suggestions that a person checks."""
    headers = list(dict.fromkeys(h for h in headers if h.strip()))
    remaining = {h: normalise(h) for h in headers}
    matched: dict[str, Match] = {}
    for column in columns:
        if column.name in remaining:
            matched[column.name] = Match(column, column.name, "High", "exact")
            del remaining[column.name]

    types = {h: _sample_type(samples.get(h, ())) for h in remaining}
    candidates = [
        candidate
        for column in columns
        if column.name not in matched
        for candidate in _candidates(column, remaining, types, synonyms.get(column.name, ()))
    ]
    for method in ("normalised", "synonym", "fuzzy"):
        available = [
            c for c in candidates if c.method == method and c.header in remaining and c.column.name not in matched
        ]
        columns_count = Counter(c.column.name for c in available)
        headers_count = Counter(c.header for c in available)
        for c in sorted(available, key=lambda c: (-c.score, -c.type_fit, not c.column.required)):
            if c.column.name in matched or c.header not in remaining:
                continue
            clear = method != "fuzzy" and columns_count[c.column.name] == headers_count[c.header] == 1
            matched[c.column.name] = Match(c.column, c.header, "High" if clear else "Check", method, round(c.score, 3))
            del remaining[c.header]
    return [matched.get(c.name, Match(c, None, "Missing", "missing")) for c in columns]


def _candidates(
    column: Column, headers: Mapping[str, str], types: Mapping[str, str], synonyms: Sequence[str]
) -> list[_Candidate]:
    canonical = {normalise(column.name), normalise(column.label)}
    aliases = {normalise(s) for s in synonyms}
    labels = canonical | aliases
    base = column.sql_type.split("(")[0]
    expected = {
        "numeric": "number",
        "integer": "number",
        "bigint": "number",
        "date": "date",
        "timestamptz": "date",
    }.get(base, "text")
    candidates = []
    for header, name in headers.items():
        if not name:
            continue
        sample_type = types[header]
        type_fit = 1 if expected == sample_type else 0
        if name in canonical:
            candidates.append(_Candidate(column, header, "normalised", 1, type_fit))
        elif name in aliases:
            candidates.append(_Candidate(column, header, "synonym", 1, type_fit))
        elif len(name) >= 4:
            score = max(SequenceMatcher(None, label, name, autojunk=False).ratio() for label in labels)
            if score >= _FUZZY_MINIMUM:
                candidates.append(_Candidate(column, header, "fuzzy", score, type_fit))
    return candidates
