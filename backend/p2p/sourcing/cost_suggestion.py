"""A suggested target and walk-away for an RFQ item from its cost recipe (owner, 14 Dec).

`suggest` is the one call the Negotiation tab makes: it reads the item's confirmed recipe, each driver's market move
since the last price was paid (this week's kept answer; with a gateway it asks for the ones missing: ai_steps/
driver_move.py), and hands the arithmetic to formulas/cost_recipe.py. It returns the suggestion, or 'no market check'
with the reason. Nothing is ever applied by itself: `apply` records the target a buyer takes, with its sources.
"""

import json
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.ai_steps import driver_move
from p2p.formulas import cost_recipe as formula
from p2p.formulas import negotiation as negotiation_figures
from p2p.formulas.words import count
from p2p.platform import audit, permissions, settings
from p2p.platform.sod import Actor
from p2p.sourcing import cost_recipe, price_history

AGED_DAYS_DEFAULT = "90"
REASONS = {
    "no_recipe": "This item has no cost recipe.",
    "recipe_not_confirmed": "The cost recipe of this item is proposed but not confirmed yet.",
    "no_last_paid": "No last price paid is known for this item here.",
    "no_data": "No market data was found for any cost driver.",
}


class SuggestionError(Exception):
    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


def aged_days(db: Session) -> int:
    return int(settings.number(db, "cost_recipe_aged_days", AGED_DAYS_DEFAULT))


def is_aged(db: Session, last_paid_date: date, today: date) -> bool:
    return (today - last_paid_date).days > aged_days(db)


def _none(reason: str, **more: Any) -> dict[str, Any]:
    return {
        "status": "no_market_check", "reason": reason, "suggested_target": None, "suggested_walk_away": None,
        "working_line": None, "sources": [], **more,
    }  # fmt: skip


def _percents(db: Session) -> tuple[Decimal, Decimal]:
    tolerance = negotiation_figures.tolerance(settings.value(db, "negotiation_tolerance_pct", ""))
    walk_away = negotiation_figures.walk_away_pct(settings.value(db, "negotiation_walk_away_pct", ""))
    return tolerance, walk_away


def suggest(
    db: Session,
    item_code: str,
    last_paid: Decimal | None,
    last_paid_date: date | None,
    today: date,
    *,
    gateway: Any = None,
) -> dict[str, Any]:
    """{status, suggested_target, suggested_walk_away, working_line, sources, ...}. Without a gateway only what is
    already kept this week is read and no model is asked; with one, the drivers still missing are searched for (and
    kept for the next item). A recipe that is not confirmed gives 'no market check'."""
    recipe = cost_recipe.in_force(db, item_code, today)
    if recipe is None:
        return _none("recipe_not_confirmed" if cost_recipe.has_proposal(db, item_code) else "no_recipe")
    if last_paid is None or last_paid_date is None or last_paid <= 0:
        return _none("no_last_paid", recipe_id=recipe.id)
    moves: dict[str, driver_move.DriverMove] = {}
    for d in recipe.parts:
        got = (
            driver_move.find(db, gateway, d.name, last_paid_date, today)
            if gateway is not None
            else driver_move.lookup(db, d.name, last_paid_date, today)
        )
        if got is not None:
            moves[formula.driver_key(d.name)] = got
    changes = {k: m.change_pct for k, m in moves.items() if m.status == "found"}
    tolerance, walk_away = _percents(db)
    got_suggestion = formula.suggest(last_paid, recipe.parts, recipe.fixed_share, changes, tolerance, walk_away)
    if len(got_suggestion.no_data) == len(recipe.parts):
        return _none("no_data", recipe_id=recipe.id, no_data_drivers=list(got_suggestion.no_data), checked=bool(moves))
    return {
        "status": "ready",
        "reason": None,
        "suggested_target": str(got_suggestion.target),
        "suggested_walk_away": str(got_suggestion.walk_away),
        "working_line": got_suggestion.working,
        "sources": [
            {
                "driver": m.driver,
                "change_pct": str(m.change_pct),
                "from_date": m.from_date.isoformat() if m.from_date else None,
                "to_date": m.to_date.isoformat() if m.to_date else None,
                **s,
            }
            for m in moves.values()
            if m.status == "found"
            for s in m.sources
        ],  # fmt: skip
        "adjusted_last_paid": str(got_suggestion.adjusted_shown),
        "move_pct": str(got_suggestion.move_pct),
        "no_data_drivers": list(got_suggestion.no_data),
        "last_paid": str(last_paid),
        "last_paid_date": last_paid_date.isoformat(),
        "aged": is_aged(db, last_paid_date, today),
        "recipe_id": recipe.id,
        "recipe_version": recipe.version,
        "tolerance_pct": str(tolerance),
        "walk_away_pct": str(walk_away),
    }


def _line(db: Session, rfq_no: str, line_no: int) -> dict[str, Any]:
    row = (
        db.execute(
            text(
                "select l.rfq_no, l.line_no, l.item_code, l.uom, r.status, r.delivery_location from rfq_line l "
                "join rfq r on r.no = l.rfq_no where l.rfq_no = :r and l.line_no = :l"
            ),
            {"r": rfq_no, "l": line_no},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise SuggestionError("No such RFQ line.", 404)
    return dict(row)


def for_line(db: Session, rfq_no: str, line_no: int, today: date, *, gateway: Any = None) -> dict[str, Any]:
    """The suggestion for one RFQ item: its last price paid at the delivery location, then `suggest`."""
    line = _line(db, rfq_no, line_no)
    if not line["item_code"]:
        return _none("no_recipe")
    paid = price_history.last_paid_at(db, line["item_code"], line["delivery_location"], line["uom"], today)
    return suggest(
        db, line["item_code"], paid.price if paid else None, paid.on if paid else None, today, gateway=gateway
    )


def apply(db: Session, rfq_no: str, line_no: int, actor: Actor, today: date) -> dict[str, Any]:
    """The buyer takes the suggestion for the item. It is worked out again here from what is kept (never from figures a
    screen sends) and recorded with its sources and an audit row. It sets no price by itself: the Negotiation tab reads
    `latest` when it is wired to. The caller commits."""
    line = _line(db, rfq_no, line_no)
    if actor.kind != "user" or not permissions.can(db, int(actor.id), "rfq.create", location=line["delivery_location"]):
        raise SuggestionError("Only a buyer who prepares quotation requests at this location may take it.", 403)
    if line["status"] in ("awarded", "cancelled", "closed"):
        raise SuggestionError("This quotation request is no longer open.", 409)
    got = for_line(db, rfq_no, line_no, today)
    if got["status"] != "ready":
        raise SuggestionError(REASONS.get(got["reason"], "There is no suggestion to take."), 409)
    row = db.execute(
        text(
            "insert into rfq_cost_target (rfq_no, rfq_line_no, recipe_id, last_paid, last_paid_date, move_pct, adjusted, "
            "target, walk_away, working, sources, applied_by) values (:r, :l, :rid, :lp, :lpd, :mv, :adj, :t, :w, :wk, "
            "cast(:src as jsonb), :by) returning id"
        ),
        {
            "r": rfq_no, "l": line_no, "rid": got["recipe_id"], "lp": got["last_paid"], "lpd": got["last_paid_date"],
            "mv": got["move_pct"], "adj": _exact_adjusted(got), "t": got["suggested_target"],
            "w": got["suggested_walk_away"], "wk": got["working_line"], "src": json.dumps(got["sources"]), "by": actor.identity,
        },
    ).scalar_one()  # fmt: skip
    note = {
        k: got[k] for k in ("suggested_target", "suggested_walk_away", "working_line", "sources", "no_data_drivers")
    }
    audit.record(
        db, actor, "rfq.cost_recipe.applied", "rfq", rfq_no,
        after={"line": line_no, "recipe_id": got["recipe_id"], "target_id": row, **note},
        reason=f"Target from the cost recipe; {count(len(got['no_data_drivers']), 'driver')} with no data",
        rule_version=f"cost_recipe:{got['recipe_version']}",
    )  # fmt: skip
    return {**note, "id": row, "line": line_no}


def _exact_adjusted(got: dict[str, Any]) -> Decimal:
    last = Decimal(got["last_paid"])
    return last * (1 + Decimal(got["move_pct"]) / 100)


def latest(db: Session, rfq_no: str, line_no: int) -> dict[str, Any] | None:
    """The target a buyer last took from a recipe for the item (for the Negotiation tab to read later)."""
    row = (
        db.execute(
            text(
                "select id, target, walk_away, working, sources, applied_by, applied_at from rfq_cost_target "
                "where rfq_no = :r and rfq_line_no = :l order by id desc limit 1"
            ),
            {"r": rfq_no, "l": line_no},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def refresh_open_rfqs(db: Session, gateway: Any, today: date) -> int:
    """The daily job: for an open RFQ with quotes in, every item whose last price paid is older than the setting and
    that has a confirmed recipe has its drivers' moves looked up (kept for the week, so the buyer finds them ready).
    Returns the number of items looked at."""
    rows = db.execute(
        text(
            "select l.rfq_no, l.line_no from rfq_line l join rfq r on r.no = l.rfq_no where r.status = 'sent' "
            "and l.item_code is not null and exists (select 1 from quote q where q.rfq_no = r.no) "
            "order by l.rfq_no, l.line_no"
        )
    ).all()
    looked = 0
    for rfq_no, line_no in rows:
        line = _line(db, rfq_no, line_no)
        paid = price_history.last_paid_at(db, line["item_code"], line["delivery_location"], line["uom"], today)
        if paid is None or not is_aged(db, paid.on, today):
            continue
        if cost_recipe.in_force(db, line["item_code"], today) is None:
            continue
        suggest(db, line["item_code"], paid.price, paid.on, today, gateway=gateway)
        looked += 1
    return looked
