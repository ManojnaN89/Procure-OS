"""Stock lookups for both assistant endpoints."""

import re
from typing import Any

from pydantic import Field
from sqlalchemy.orm import Session

from p2p.ai_steps.prompts import ModelOutput
from p2p.formulas.money import format_qty
from p2p.platform.rows import rows
from p2p.receiving.stock import stock_levels


class StockQuery(ModelOutput):
    query: str | None = Field(default=None, description="item name or code, or omit to list stock at a location")
    location: str | None = Field(default=None, description="stock location name, city or code, if asked")
    below_reorder: bool = Field(default=False, description="only items strictly below their reorder point")


_PLACE = re.compile(r"\s+(?:at|in(?!\s+stock\b))\s+(.+?)(?:\s+(?:and by how much|today|right now))?$", re.I)
_REORDER = re.compile(r"\b(?:below|under)\s+(?:(?:the|its|their)\s+)?reorder\s+(?:points?|levels?)\b", re.I)
_ITEM = re.compile(
    r"^(?:how much\s+(?P<qty>.+?)\s+(?:(?:is|do we have)\s+)?(?:usable|available|on hand|in stock)"
    r"|(?:what is the stock of|stock of|stock for|stock on hand for)\s+(?P<stock>.+))$",
    re.I,
)


def question_params(question: str) -> StockQuery | None:
    """Recognise common stock questions and keep the place in the person's own words."""
    phrase = " ".join(question.split("\n\n(Current record:", 1)[0].split()).rstrip("?.! ")
    if (reorder := _REORDER.search(phrase)) and re.match(r"^(?:which|what|list|show)\b", phrase, re.I):
        prefix = re.sub(r"\s+(?:are|is)\s*$", "", phrase[: reorder.start()], flags=re.I)
        place = _PLACE.search(phrase[reorder.end() :]) or _PLACE.search(prefix)
        return StockQuery(location=place[1] if place else None, below_reorder=True)
    place = _PLACE.search(phrase)
    subject = phrase[: place.start()] if place else phrase
    if item := _ITEM.fullmatch(subject):
        return StockQuery(query=item["qty"] or item["stock"], location=place[1] if place else None)
    if item := _ITEM.fullmatch(phrase):
        query = item["qty"] or item["stock"]
        if place := _PLACE.search(query):
            return StockQuery(query=query[: place.start()], location=place[1])
    return None


def item_matches(db: Session, query: str, limit: int) -> list[dict[str, Any]]:
    phrase = " ".join(query.lower().split())
    if not phrase:
        return []
    matches = rows(
        db,
        """
        select code, name, coalesce(purchase_uom, base_uom) as uom, match_rank
        from (
            select *, case
                when lower(code) = :q then 1
                when lower(name) = :q then 2
                when length(code) > 1 and lower(code) = any(regexp_split_to_array(:q, '[^[:alnum:]_-]+')) then 3
                when strpos(' ' || trim(:q, ' ?.!') || ' ', ' ' || lower(name) || ' ') > 0 then 4
                when strpos(lower(name), :q) > 0 or strpos(lower(code), :q) > 0 then 5
            end as match_rank from item
        ) ranked where match_rank is not null order by match_rank, code limit :n
        """,
        q=phrase,
        n=limit,
    )
    return [item for item in matches if item["match_rank"] == matches[0]["match_rank"]]


def _words(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def _stock_places(db: Session, query: str) -> list[dict[str, Any]]:
    phrase = _words(query)
    if not phrase:
        return []
    places = rows(
        db,
        "select code, coalesce(name, code) as name, city, loc_short from location where is_stock_location order by code",
    )
    exact = [p for p in places if phrase in {_words(p[k]) for k in ("code", "name") if p[k]}]
    if exact:
        return exact
    return [
        p
        for p in places
        if phrase in {_words(p[k]) for k in ("city", "loc_short") if p[k]} or f" {phrase} " in f" {_words(p['name'])} "
    ]


def stock_facts(db: Session, query: StockQuery, limit: int) -> dict[str, Any]:
    place = None
    if query.location:
        matches = _stock_places(db, query.location)
        if not matches:
            return {"error": f"I could not find a stock location called {query.location}. Check the name or code."}
        if len(matches) > 1:
            choices = ", ".join(str(p["code"]) for p in matches)
            return {"error": f"Several stock locations match {query.location}. Use code {choices}."}
        place = matches[0]
    codes: list[str | None] = [None]
    if query.query:
        codes = [item["code"] for item in item_matches(db, query.query, limit)]
    found = []
    for code in codes:
        for line in stock_levels(db, item=code, location=place["code"] if place else None):
            point = line.reorder_point
            below = point - line.free if point is not None and line.free < point else None
            if query.below_reorder and below is None:
                continue
            found.append(
                {
                    "item": line.item_name,
                    "code": line.item_code,
                    "location": line.location_code,
                    "place": line.location_name,
                    "on_hand": format_qty(line.on_hand),
                    "unreserved": format_qty(line.free),
                    "available": format_qty(line.available),
                    "on_order": format_qty(line.on_order),
                    "reorder_point": format_qty(point) if point is not None else None,
                    "below_by": format_qty(below) if below is not None else None,
                    "status": line.status,
                    "uom": line.uom,
                }
            )
    if not found and query.query and not query.below_reorder:
        where = f" at {place['name']}" if place else ""
        return {"error": f"I found no stock for {query.query}{where}. Check the item name or code."}
    return {
        "count": len(found),
        "stock": found[:limit],
        "place": place["name"] if place else None,
        "below_reorder": query.below_reorder,
    }
