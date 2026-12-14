"""Step B of the cost recipe (owner, 14 Dec): how far a cost driver's market price has moved since a date, from the web.

One model call WITH the web search tool (Anthropic only: Gateway.search). The model answers with a percent, or two
prices, the dates they cover and the sources, each with the exact sentence that holds the number. Code then checks:
  - every source must be a page the search tool really returned (the model cannot cite a page it did not find);
  - the number (or both prices) must appear in a quoted sentence of a source, else the answer is 'no data';
  - with two prices, code works out the percent. The model's own percent is only used when no prices are given.
A driver with no usable answer is stored as 'no data' and counts as no change in the formula; nothing is guessed.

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
from p2p.ai_steps.evidence import numbers_in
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
    r"\b(rose|risen|up|increase[ds]?|higher|gain(?:ed|s)?|climb(?:ed|s)?|jump(?:ed|s)?|surge[ds]?|hike[ds]?)\b", re.I
)
DOWN = re.compile(
    r"\b(fell|fallen|down|decrease[ds]?|lower|declin(?:ed|es)|drop(?:ped|s)?|eased|slipp(?:ed|ing)|cut)\b", re.I
)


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


def check(answer: Answer, hits: tuple[SearchHit, ...], since: date, today: date) -> tuple[Decimal | None, list[str]]:
    """The percent change when the answer stands, else why it does not. Code decides; the model's sentence is the proof."""
    returned = {_url_key(h.url) for h in hits}
    sources = [s for s in answer.sources if s.quote.strip() and _url_key(s.url) in returned]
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
    quoted = [numbers_in(s.quote) for s in sources]
    pa, pb = answer.price_from, answer.price_to
    if pa is not None and pb is not None and pa > 0 and pb > 0:
        if any(pa in n for n in quoted) and any(pb in n for n in quoted):
            return ((pb - pa) / pa * HUNDRED).quantize(TWO_PLACES, rounding=ROUND_HALF_UP), []
        problems.append("the two prices are not both in a quoted sentence")
    if answer.change_pct is not None:
        said, sign = abs(answer.change_pct), 1 if answer.change_pct > 0 else -1
        holders = [s for s, n in zip(sources, quoted, strict=True) if said in n]
        if not holders:
            problems.append(f"{said}% is not in a quoted sentence")
        elif all(_direction(s.quote) == -sign for s in holders):
            problems.append("the quoted sentence says the price moved the other way")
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
    returned = {_url_key(h.url) for h in got.hits}
    sources = [s.model_dump() for s in answer.sources if s.quote.strip() and _url_key(s.url) in returned]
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
