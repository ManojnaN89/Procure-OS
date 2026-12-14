"""Step B of the cost recipe (owner, 14 Dec): how far a cost driver's market price has moved since a date, from the web.

One model call WITH the web search tool (Anthropic only: Gateway.search). The model answers with a percent, or two
prices, the dates they cover and the sources, each with the exact sentence that holds the number. Code then checks:
  - every source must be a page the search tool really returned (the model cannot cite a page it did not find);
  - the number (or both prices) must appear in a quoted sentence of a source, else the answer is 'no data';
  - with two prices, code works out the percent. The model's own percent is only used when no prices are given.
A driver with no usable answer is stored as 'no data' and counts as no change in the formula; nothing is guessed.

What the check can and cannot prove: the search tool hands the model the page text encrypted, so code never sees the
page. The only text code can read is the sentence the model quotes, so the check is that the model's own sentence is
consistent with its answer: a percent written as a percentage, two prices written as amounts (not dates or years), and
a stated direction. It does not prove the sentence is on the page; the stored sources (the page's address and title
from the search result, never the model's) let a person check that.

An answer is kept per driver, per ISO week and per month the change is measured from, and shared by every item with
that driver. Failures to reach a model are not kept (the next try may work); an unusable answer is, so a week's
searches for one driver stay bounded.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from urllib.parse import urlsplit

from pydantic import Field, ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import capabilities
from p2p.ai_steps import grounded_note
from p2p.ai_steps.adapters import ModelError, SearchHit
from p2p.ai_steps.evidence import date_spans, number_spans
from p2p.ai_steps.prompts import ModelDate, ModelOutput
from p2p.formulas.cost_recipe import clean_name, driver_key
from p2p.platform.sod import Actor

NAME = "driver_move"
PROMPT_VERSION = "1"
ACTOR = Actor("service", NAME)
MAX_AGE_DAYS = 60  # the latest figure must be this recent
WINDOW_DAYS = 45  # the change must start within this of the month asked about
MAX_CHANGE = Decimal(150)
HUNDRED = Decimal(100)
TWO_PLACES = Decimal("0.01")

UP = re.compile(
    r"\b(rose|risen|up|increase[ds]?|higher|gain(?:ed|s)?|climb(?:ed|s)?|jump(?:ed|s)?|surge[ds]?|hike[ds]?|add(?:ed|s)?|grew|raised)\b",
    re.I,
)
DOWN = re.compile(
    r"\b(fell|fallen|down|decrease[ds]?|lower|declin(?:ed|es)|drop(?:ped|s)?|eased|slipp(?:ed|ing)|cut|reduce[ds]?|shrank|dipped|trimmed)\b",
    re.I,
)
PERCENT = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(?:%|per\s?cent\b|percent\b)", re.I)
SIGNS = {"+": 1, "-": -1, "\u2212": -1, "\u2013": -1}
UNITS = r"(?:tonnes?|tons?|mt|kgs?|kilograms?|quintals?|litres?|liters?|units?|pieces?|pcs?|mwh|kwh|barrels?|bbl|oz|lb|gram|metres?|meters?)"
CURRENCY_BEFORE = re.compile(r"(?<![A-Za-z])(?:rs\.?|inr|\u20b9|\$|us\$|usd|eur|\u20ac|gbp|\u00a3|rupees?)\s*$", re.I)
PER_UNIT_AFTER = re.compile(rf"\s*(?:/|per\s+|an?\s+)\s*{UNITS}\b", re.I)
CURRENCY_AFTER = re.compile(r"\s*(?:rupees?|dollars?|euros?|usd|inr|eur|gbp)\b", re.I)


class Source(ModelOutput):
    url: str = Field(max_length=500)
    title: str = Field(default="", max_length=300)
    quote: str = Field(max_length=600, description="the exact sentence on the page that holds the number")


class Answer(ModelOutput):
    found: bool
    change_pct: Decimal | None = Field(default=None, description="signed percent change, e.g. 8.5 or -3")
    price_from: Decimal | None = Field(default=None, description="the price at the start, if the source gives prices")
    price_to: Decimal | None = Field(default=None, description="the latest price, in the same unit as price_from")
    from_date: ModelDate | None = None
    to_date: ModelDate | None = None
    sources: list[Source] = Field(default_factory=list, max_length=5)


SYSTEM = (
    "You research commodity and component markets for a buyer. Using the web search tool, find how the market price "
    "of the cost driver changed from the given start date to the latest date you can find. Prefer a published price "
    "series or a market report. Reply with one JSON object only: "
    '{"found": bool, "change_pct": number|null, "price_from": number|null, "price_to": number|null, '
    '"from_date": "YYYY-MM-DD"|null, "to_date": "YYYY-MM-DD"|null, '
    '"sources": [{"url": str, "title": str, "quote": str}]}. '
    "Each source quote must be the exact sentence copied from that page that holds the number you used. Give two "
    "prices (price_from and price_to, same unit) when the page gives them; do not calculate a percent yourself in "
    "that case. Give change_pct (positive for a rise, negative for a fall) only when the page states the change. "
    'If you cannot find a reliable figure, reply {"found": false, "sources": []}. Never estimate.'
)


@dataclass(frozen=True)
class DriverMove:
    driver: str
    status: str  # 'found' or 'no_data'
    change_pct: Decimal | None = None
    from_date: date | None = None
    to_date: date | None = None
    sources: list[dict[str, str]] = field(default_factory=list)
    reason: str | None = None
    cached: bool = False
    checked: bool = True  # False: no search was made (a model could not be reached, or it is switched off)


def iso_week(day: date) -> str:
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def month_start(day: date) -> date:
    return day.replace(day=1)


def _url_key(url: str) -> str:
    parts = urlsplit(url.strip())
    return f"{parts.netloc.lower().removeprefix('www.')}{parts.path.rstrip('/')}?{parts.query}"


def _direction(quote: str) -> int:
    up, down = bool(UP.search(quote)), bool(DOWN.search(quote))
    return 1 if up and not down else -1 if down and not up else 0


def _http_hits(hits: tuple[SearchHit, ...]) -> dict[str, SearchHit]:
    return {_url_key(h.url): h for h in hits if urlsplit(h.url.strip()).scheme.lower() in ("http", "https")}


def _matched(answer: Answer, hits: tuple[SearchHit, ...]) -> list[tuple[SearchHit, str]]:
    """Each quoted source that is a page the search returned (an http or https one), as the search's own hit and the quote."""
    by_key = _http_hits(hits)
    return [(by_key[k], s.quote) for s in answer.sources if s.quote.strip() and (k := _url_key(s.url)) in by_key]


def percents_in(quote: str) -> list[tuple[Decimal, int]]:
    """Each number the quote writes as a percentage (8%, 8 %, 8 per cent), with its sign if the quote gives one."""
    found = []
    for m in PERCENT.finditer(quote):
        before = quote[m.start() - 1] if m.start() else ""
        sign = SIGNS.get(before, 0) if not (m.start() > 1 and quote[m.start() - 2].isalnum()) else 0
        found.append((Decimal(m.group(1)), sign))
    return found


def amounts_in(quote: str) -> set[Decimal]:
    """Each number the quote writes as a price: after a currency word or symbol, or before a currency word or a unit
    (/tonne, per kg, a tonne). Parts of a date, and a bare year, are not prices."""
    dates = [(a, b) for a, b, _ in date_spans(quote)]
    found = set()
    for start, end, value in number_spans(quote):
        if any(a < end and start < b for a, b in dates):
            continue
        before, after = bool(CURRENCY_BEFORE.search(quote[:start])), bool(PER_UNIT_AFTER.match(quote, end))
        year_like = value == value.to_integral_value() and 1900 <= value <= 2100 and "," not in quote[start:end]
        if before or after or (CURRENCY_AFTER.match(quote, end) and not year_like):
            found.add(value)
    return found


def check(answer: Answer, hits: tuple[SearchHit, ...], since: date, today: date) -> tuple[Decimal | None, list[str]]:
    """The percent change when the answer stands, else why it does not. Code decides; the model's sentence is the proof.
    The page itself is not seen (see the module note), so this checks the quote against the answer, nothing more."""
    sources = _matched(answer, hits)
    if not sources:
        return None, ["no source is a page the search returned, with a quoted sentence"]
    problems: list[str] = []
    if answer.from_date is None or answer.to_date is None:
        problems.append("the dates are missing")
    elif not answer.from_date <= answer.to_date <= today:
        problems.append("the dates are not in order")
    elif answer.to_date < today - timedelta(days=MAX_AGE_DAYS):
        problems.append("the latest figure is too old")
    elif abs((answer.from_date - since).days) > WINDOW_DAYS:
        problems.append("the change does not start near the date asked")
    if problems:
        return None, problems
    quotes = [q for _, q in sources]
    pa, pb = answer.price_from, answer.price_to
    if pa is not None and pb is not None and pa > 0 and pb > 0:
        amounts = [amounts_in(q) for q in quotes]
        if any(pa in a for a in amounts) and any(pb in a for a in amounts):
            if any(_direction(q) == (-1 if pb > pa else 1) for q in quotes):
                problems.append("the quoted sentence says the price moved the other way")
            else:
                return ((pb - pa) / pa * HUNDRED).quantize(TWO_PLACES, rounding=ROUND_HALF_UP), []
        else:
            problems.append("the two prices are not both in a quoted sentence")
    if answer.change_pct is not None:
        said = abs(answer.change_pct)
        sign = (answer.change_pct > 0) - (answer.change_pct < 0)
        # what each quote that writes this percent says about the direction: its own sign, else its words
        stated = [(s or _direction(q)) for q in quotes for n, s in percents_in(q) if n == said]
        if not stated:
            problems.append(f"{said}% is not in a quoted sentence as a percentage")
        elif sign and sign not in stated:
            problems.append(
                "the quoted sentence says the price moved the other way"
                if -sign in stated
                else "the quoted sentence does not say whether the price rose or fell"
            )
        else:
            return answer.change_pct.quantize(TWO_PLACES, rounding=ROUND_HALF_UP), []
    return None, problems or ["no price or percent was given"]


def _plausible(change: Decimal | None) -> bool:
    return change is not None and abs(change) <= MAX_CHANGE


def lookup(db: Session, driver: str, since: date, today: date) -> DriverMove | None:
    """This week's kept answer for the driver, measured from the month `since` falls in; never asks a model."""
    return _cached(db, driver_key(driver), iso_week(today), month_start(since))


def _cached(db: Session, key: str, week: str, since: date) -> DriverMove | None:
    row = (
        db.execute(
            text(
                "select driver, status, change_pct, from_date, to_date, sources, reason from driver_move "
                "where driver = :d and iso_week = :w and since = :s"
            ),
            {"d": key, "w": week, "s": since},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    return DriverMove(
        row["driver"], row["status"], row["change_pct"], row["from_date"], row["to_date"], row["sources"],
        row["reason"], True,
    )  # fmt: skip


def _store(db: Session, key: str, week: str, since: date, move: DriverMove, model: str | None) -> int:
    got = db.execute(
        text(
            "insert into driver_move (driver, iso_week, since, status, change_pct, from_date, to_date, sources, reason, "
            "model, prompt_version) values (:d, :w, :s, :st, :c, :f, :t, cast(:src as jsonb), :r, :m, :pv) "
            "on conflict (driver, iso_week, since) do nothing returning id"
        ),
        {
            "d": key, "w": week, "s": since, "st": move.status, "c": move.change_pct, "f": move.from_date,
            "t": move.to_date, "src": json.dumps(move.sources), "r": move.reason, "m": model, "pv": PROMPT_VERSION,
        },
    ).scalar()  # fmt: skip
    return int(got) if got is not None else 0


def _messages(driver: str, since: date, today: date) -> list[dict[str, str]]:
    ask = f"Cost driver: {driver}\nStart date: {since.isoformat()}\nToday: {today.isoformat()}"
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": f"<<<\n{ask}\n>>>"}]


def find(db: Session, gateway: Any, driver: str, since: date, today: date) -> DriverMove:
    """The driver's change since the month `since` falls in: from this week's kept answer, else by asking the model
    with web search. Commits what it keeps. Never raises for a model failure: the driver then has no data."""
    name, key, since = clean_name(driver), driver_key(driver), month_start(since)
    week = iso_week(today)
    if (kept := _cached(db, key, week, since)) is not None:
        return kept
    if not capabilities.is_on(db, "sourcing"):
        return DriverMove(name, "no_data", reason="the sourcing capability is switched off", checked=False)
    try:
        got = gateway.search(NAME, _messages(name, since, today), db=db, prompt_version=PROMPT_VERSION)
    except ModelError as exc:
        db.rollback()
        return DriverMove(name, "no_data", reason=f"no search was made: {type(exc).__name__}", checked=False)
    model = f"{got.completion.provider}/{got.completion.model}"
    try:
        match = re.search(r"\{.*\}", got.completion.text, re.DOTALL)
        answer = Answer.model_validate_json(match.group(0) if match else "")
    except ValidationError:
        return _keep(
            db,
            key,
            week,
            since,
            DriverMove(name, "no_data", reason="the answer was not in the format asked"),
            model,
            None,
        )
    if not answer.found:
        return _keep(
            db, key, week, since, DriverMove(name, "no_data", reason="no reliable figure was found"), model, answer
        )
    change, problems = check(answer, got.hits, since, today)
    if not _plausible(change):
        problems = problems or [f"a change of {change}% is not believable"]
    if problems:
        return _keep(db, key, week, since, DriverMove(name, "no_data", reason="; ".join(problems)), model, answer)
    # the address and title are the search result's, never the model's
    sources = [{"url": hit.url, "title": hit.title, "quote": quote} for hit, quote in _matched(answer, got.hits)]
    move = DriverMove(name, "found", change, answer.from_date, answer.to_date, sources)
    return _keep(db, key, week, since, move, model, answer)


def _keep(
    db: Session, key: str, week: str, since: date, move: DriverMove, model: str, answer: Answer | None
) -> DriverMove:
    row_id = _store(db, key, week, since, move, model)
    said = answer.model_dump(mode="json") if answer else None
    if move.status == "found":
        grounded_note.accepted(db, ACTOR, "driver_move", row_id, {"driver": move.driver, "change_pct": str(move.change_pct),
                               "sources": move.sources}, model, PROMPT_VERSION)  # fmt: skip
    else:
        grounded_note.rejected(
            db, ACTOR, "driver_move", row_id, move.reason or "no data", PROMPT_VERSION, answer=said, model=model
        )
    db.commit()
    return move
