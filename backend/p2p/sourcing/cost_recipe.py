"""The cost recipe of an item, or the default of an item category (owner, 14 Dec): what its price is made of.

Versioned rows of `cost_recipe` like the other rules: a new version starts on a date (today or later) and closes the
one in force. Only a confirmed recipe is used. The model's proposal (ai_steps/cost_recipe.py) is stored as 'proposed'
and a person confirms it as it is, or edits it (a new confirmed version by that person). An item uses its own recipe
in force, else the one of its category. Every change writes an audit row; the caller commits.
"""

import json
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.ai_steps import cost_recipe as step
from p2p.formulas import cost_recipe as formula
from p2p.platform import audit
from p2p.platform.sod import Actor

SCOPES = ("item", "category")


class RecipeError(Exception):
    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Recipe:
    id: int
    scope: str
    code: str
    version: int
    status: str
    source: str
    drivers: list[dict[str, Any]]  # name, share, reason
    fixed_share: Decimal
    effective_from: date | None
    effective_to: date | None
    reason: str | None = None
    decided_by: str | None = None  # who confirmed it (empty for a proposal)

    @property
    def parts(self) -> list[formula.Driver]:
        return [formula.Driver(d["name"], Decimal(str(d["share"]))) for d in self.drivers]

    def words(self) -> dict[str, Any]:
        return {
            "id": self.id, "scope": self.scope, "code": self.code, "version": self.version, "status": self.status,
            "source": self.source,
            "drivers": [{**d, "share": str(Decimal(str(d["share"])))} for d in self.drivers],
            "fixed_share": str(self.fixed_share),
            "effective_from": self.effective_from.isoformat() if self.effective_from else None,
            "effective_to": self.effective_to.isoformat() if self.effective_to else None,
            "reason": self.reason, "decided_by": self.decided_by,
        }  # fmt: skip


def _recipe(row: Any) -> Recipe:
    m = row._mapping
    scope = "item" if m["item_code"] else "category"
    return Recipe(
        m["id"], scope, m["item_code"] or m["category_code"], m["version"], m["status"], m["source"], list(m["drivers"]),
        m["fixed_share"], m["effective_from"], m["effective_to"], m["reason"], m["decided_by"],
    )  # fmt: skip


def _column(scope: str) -> str:
    if scope not in SCOPES:
        raise RecipeError("A recipe is for an item or an item category.", 404)
    return "item_code" if scope == "item" else "category_code"


def _check_exists(db: Session, scope: str, code: str) -> dict[str, Any]:
    if scope == "item":
        row = db.execute(
            text(
                "select i.code, i.name, i.description, i.attributes, coalesce(i.purchase_uom, i.base_uom) as uom, "
                "c.name as category from item i left join item_category c on c.code = i.category_code where i.code = :c"
            ),
            {"c": code},
        ).mappings().first()  # fmt: skip
    else:
        row = db.execute(text("select code, name from item_category where code = :c"), {"c": code}).mappings().first()
    if row is None:
        raise RecipeError(f"No such {scope}: {code}.", 404)
    return dict(row)


def _select(where: str) -> str:
    return f"select * from cost_recipe where {where}"  # noqa: S608 - the clauses below are fixed text


def _in_force_row(db: Session, column: str, code: str, on: date) -> Recipe | None:
    row = db.execute(
        text(
            _select(f"{column} = :c and status = 'confirmed' and effective_from <= :d")
            + " and (effective_to is null or effective_to >= :d) order by version desc limit 1"
        ),
        {"c": code, "d": on},
    ).first()
    return _recipe(row) if row else None


def in_force(db: Session, item_code: str, on: date) -> Recipe | None:
    """The confirmed recipe the item uses on a day: its own, else its category's."""
    got = _in_force_row(db, "item_code", item_code, on)
    if got is not None:
        return got
    category = db.execute(text("select category_code from item where code = :c"), {"c": item_code}).scalar()
    return _in_force_row(db, "category_code", category, on) if category else None


def has_proposal(db: Session, item_code: str) -> bool:
    return bool(
        db.execute(
            text(
                "select 1 from cost_recipe where status = 'proposed' and (item_code = :c or category_code = "
                "(select category_code from item where code = :c)) limit 1"
            ),
            {"c": item_code},
        ).first()
    )


def view(db: Session, scope: str, code: str, today: date) -> dict[str, Any]:
    """What a screen shows: the recipe in force, the open proposal, the history, and (for an item) the category's."""
    column = _column(scope)
    _check_exists(db, scope, code)
    rows = [_recipe(r) for r in db.execute(text(_select(f"{column} = :c") + " order by version desc"), {"c": code})]
    in_use = in_force(db, code, today) if scope == "item" else _in_force_row(db, column, code, today)
    return {
        "scope": scope,
        "code": code,
        "in_force": in_use.words() if in_use else None,
        "proposed": next((r.words() for r in rows if r.status == "proposed"), None),
        "history": [r.words() for r in rows if r.status == "confirmed"],
    }


def _next_version(db: Session, column: str, code: str) -> int:
    return int(
        db.execute(
            text(f"select coalesce(max(version), 0) + 1 from cost_recipe where {column} = :c"),  # noqa: S608
            {"c": code},
        ).scalar_one()
    )


def propose(db: Session, tenant: str, gateway: Any, scope: str, code: str, actor: Actor, today: date) -> dict[str, Any]:
    """Ask the model for a recipe and keep it as 'proposed' (replacing an earlier open proposal). Commits."""
    column = _column(scope)
    facts = _check_exists(db, scope, code)
    got = step.propose(db, tenant, gateway, facts, entity="cost_recipe", entity_id=f"{scope}:{code}")
    if got.status != "ok" or got.value is None:
        raise RecipeError("No usable recipe could be drafted: " + "; ".join(got.failures)[:300] + ".", 422)
    value = got.value
    assert isinstance(value, step.Recipe)
    db.execute(
        text(f"update cost_recipe set status = 'dismissed' where {column} = :c and status = 'proposed'"),  # noqa: S608
        {"c": code},
    )
    drivers = [{"name": formula.clean_name(d.name), "share": str(d.share), "reason": d.reason} for d in value.drivers]
    new_id = db.execute(
        text(
            f"insert into cost_recipe ({column}, version, status, source, drivers, fixed_share, model, prompt_version, "  # noqa: S608
            "created_by) values (:c, :v, 'proposed', 'ai', cast(:d as jsonb), :f, :m, :pv, :by) returning id"
        ),
        {
            "c": code, "v": _next_version(db, column, code), "d": json.dumps(drivers), "f": value.fixed_share,
            "m": f"{got.completion.provider}/{got.completion.model}" if got.completion else None,
            "pv": step.PROMPT_VERSION, "by": actor.identity,
        },
    ).scalar_one()  # fmt: skip
    audit.record(
        db, actor, "cost_recipe.proposed", "cost_recipe", new_id,
        after={"scope": scope, "code": code, "drivers": drivers, "fixed_share": str(value.fixed_share)},
        model=f"{got.completion.provider}/{got.completion.model}" if got.completion else None,
        prompt_version=step.PROMPT_VERSION,
    )  # fmt: skip
    db.commit()
    return view(db, scope, code, today)


def confirm(
    db: Session,
    scope: str,
    code: str,
    actor: Actor,
    today: date,
    *,
    drivers: list[formula.Driver] | None = None,
    fixed_share: Decimal | None = None,
    reasons: dict[str, str] | None = None,
    effective_from: date | None = None,
    reason: str = "",
) -> dict[str, Any]:
    """Confirm the open proposal as it stands (no `drivers`), or confirm what a person wrote (`drivers` and
    `fixed_share`: a new version by that person; an open proposal is dismissed). Starts on `effective_from` (today or
    later) and closes the version in force. The caller commits."""
    column = _column(scope)
    _check_exists(db, scope, code)
    start = effective_from or today
    if start < today:
        raise RecipeError("A recipe starts today or later; an earlier one is never edited.")
    proposal = db.execute(
        text(_select(f"{column} = :c and status = 'proposed'") + " order by version desc limit 1 for update"),
        {"c": code},
    ).first()
    if drivers is None:
        if proposal is None:
            raise RecipeError("There is no proposed recipe to confirm; give the drivers.", 409)
        recipe = _recipe(proposal)
        drivers, fixed_share = recipe.parts, recipe.fixed_share
    elif fixed_share is None:
        raise RecipeError("Give the fixed share as well as the drivers.")
    assert fixed_share is not None
    if bad := formula.problems(drivers, fixed_share):
        raise RecipeError("; ".join(bad) + ".")
    if db.execute(
        text(_select(f"{column} = :c and status = 'confirmed' and effective_from >= :d") + " limit 1"),
        {"c": code, "d": start},
    ).first():
        raise RecipeError("A version already starts on or after that date.", 409)
    before = _in_force_row(db, column, code, start)
    db.execute(
        text(f"update cost_recipe set status = 'dismissed' where {column} = :c and status = 'proposed'"),  # noqa: S608
        {"c": code},
    )
    db.execute(
        text(
            f"update cost_recipe set effective_to = :e where {column} = :c and status = 'confirmed' "  # noqa: S608
            "and effective_to is null"
        ),
        {"c": code, "e": start - timedelta(days=1)},
    )
    kept = {formula.driver_key(d["name"]): d.get("reason", "") for d in (_recipe(proposal).drivers if proposal else [])}
    named = [
        {
            "name": formula.clean_name(d.name), "share": str(d.share),
            "reason": (reasons or {}).get(d.name) or kept.get(formula.driver_key(d.name), ""),
        }
        for d in drivers
    ]  # fmt: skip
    source = "ai" if proposal is not None and _same(_recipe(proposal), drivers, fixed_share) else "person"
    new_id = db.execute(
        text(
            f"insert into cost_recipe ({column}, version, status, source, drivers, fixed_share, effective_from, reason, "  # noqa: S608
            "model, prompt_version, created_by, decided_by, decided_at) values (:c, :v, 'confirmed', :s, "
            "cast(:d as jsonb), :f, :from, :r, :m, :pv, :by, :by, now()) returning id"
        ),
        {
            "c": code, "v": _next_version(db, column, code), "s": source, "d": json.dumps(named), "f": fixed_share,
            "from": start, "r": reason.strip() or None, "by": actor.identity,
            "m": _row_text(proposal, "model") if source == "ai" else None,
            "pv": _row_text(proposal, "prompt_version") if source == "ai" else None,
        },
    ).scalar_one()  # fmt: skip
    audit.record(
        db, actor, "cost_recipe.confirmed", "cost_recipe", new_id,
        before=before.words() if before else None,
        after={"scope": scope, "code": code, "drivers": named, "fixed_share": str(fixed_share),
               "effective_from": start.isoformat(), "source": source},
        reason=reason.strip() or None,
    )  # fmt: skip
    return view(db, scope, code, today)


def _same(recipe: Recipe, drivers: list[formula.Driver], fixed_share: Decimal) -> bool:
    return recipe.fixed_share == fixed_share and [(formula.driver_key(d.name), d.share) for d in recipe.parts] == [
        (formula.driver_key(d.name), d.share) for d in drivers
    ]


def _row_text(row: Any, column: str) -> str | None:
    return row._mapping[column] if row is not None else None
