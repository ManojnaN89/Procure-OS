"""Organisation: the legal entity, the unit tree and the stores (WP1).

Three different things, kept apart: a *place* (`location`: a plant, an office or a store), a *set of people*
(`department`) and a *place x people budget holder* (`cost_centre`). `org_unit` is the tree they hang on: one kind, an
optional parent, and at most one link to the master row it stands for (`org_unit_one_link` in migration 0221), so a
reporting line never has to pretend a department is a place.

The rows are kept in step with the masters by database triggers, so the ERP import, the setup screens and the tests get
their unit and their store without knowing about this module. What lives here is reading them, moving a unit in the
tree (audited), and the few questions the rest of the platform asks: what is the company's legal entity, which store
belongs to a place.

Labels are deliberately absent: a kind is `plant`/`office`/`store` here, and the company's word for it comes from
`platform/labels.py` where it is shown (`docs/data-dictionary.md`, B1).
"""

from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import audit, routing
from p2p.platform.permissions import require
from p2p.platform.sod import Actor

router = APIRouter(prefix="/api/org", tags=["organisation"])
Db = Annotated[Session, Depends(routing.tenant_session)]
MasterView = Annotated[routing.TenantContext, Depends(require("master.view"))]
SettingsAdmin = Annotated[routing.TenantContext, Depends(require("admin.settings"))]

DOCUMENTS = ("request", "rfq", "po", "invoice", "payment")
UNIT_KINDS = ("company", "division", "plant", "office", "store", "location", "department", "cost_centre", "team")


@dataclass(frozen=True)
class OrgPerson:
    code: str
    designation: str | None
    location: str | None


def person_by_email(db: Session, email: str | None) -> OrgPerson | None:
    """Read the active organisation record linked to a login."""
    if not email:
        return None
    row = db.execute(
        text("select code, designation, location_code from org_user where lower(email) = :e and active order by code"),
        {"e": email.lower()},
    ).first()
    return OrgPerson(*row) if row else None


def locations_headed_by(db: Session, person: str) -> list[str]:
    return [
        str(code)
        for code in db.execute(
            text("select code from location where head_user = :p order by code"), {"p": person}
        ).scalars()
    ]


def legal_entity(db: Session) -> dict[str, Any] | None:
    """The company's legal entity (one in Phase 1: the row `company` is kept in step with, migration 0220)."""
    row = (
        db.execute(
            text(
                "select code, legal_name, pan, cin, gstin, state_code, registered_address, currency, fy_start_month, "
                "active from legal_entity order by code limit 1"
            )
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def entity_of(db: Session, table: str, no: str) -> str | None:
    """Which entity a document belongs to. The column is filled by the database when a writer did not name one."""
    if table not in DOCUMENTS:
        raise ValueError(f"{table} is not a document that names a legal entity")
    found = db.execute(
        text(f"select legal_entity_code from {table} where no = :no"),  # noqa: S608 - a fixed list of tables
        {"no": no},
    ).scalar()
    return str(found) if found is not None else None


def units(db: Session, *, active_only: bool = False) -> list[dict[str, Any]]:
    """Every unit of the tree, parents before children."""
    where = "where active" if active_only else ""
    sql = (
        "select code, name, type, parent_code, location_code, department_code, cost_centre_code, active, "  # noqa: S608
        f"source_owner from org_unit {where} order by coalesce(parent_code, ''), code"
    )
    rows = db.execute(text(sql)).mappings()
    return [dict(r) for r in rows]


def tree(db: Session) -> list[dict[str, Any]]:
    """The tree as the screen draws it: each unit with what hangs under it."""
    every = units(db)
    by_parent: dict[str | None, list[dict[str, Any]]] = {}
    for unit in every:
        by_parent.setdefault(unit["parent_code"], []).append(unit)
    for unit in every:
        unit["children"] = by_parent.get(unit["code"], [])
    roots = by_parent.get(None, [])
    # a unit whose parent is missing (never expected) is shown at the top rather than lost
    known = {u["code"] for u in every}
    roots += [u for u in every if u["parent_code"] is not None and u["parent_code"] not in known]
    return roots


def stores(db: Session, *, location: str | None = None) -> list[dict[str, Any]]:
    """The stores of the company, or of one place."""
    params: dict[str, Any] = {}
    where = ""
    if location is not None:
        where, params["loc"] = "where s.location_code = :loc", location
    sql = (
        "select s.code, s.name, s.location_code, s.kind, s.is_default, s.active, s.source_owner, l.name as place "  # noqa: S608
        f"from store s join location l on l.code = s.location_code {where} "
        "order by s.location_code, s.is_default desc, s.code"
    )
    rows = db.execute(text(sql), params).mappings()
    return [dict(r) for r in rows]


def default_store(db: Session, location: str) -> dict[str, Any] | None:
    """The store a receipt at this place goes to when nothing names one. Phase 2 adds bins under it."""
    found = stores(db, location=location)
    return next((s for s in found if s["is_default"]), found[0] if found else None)


class ParentChange(BaseModel):
    parent_code: str | None = None
    reason: str | None = None


def move(db: Session, code: str, parent_code: str | None, actor: Actor, reason: str | None = None) -> dict[str, Any]:
    """Put a unit under another one. A unit cannot become its own ancestor, and the root stays a root."""
    unit = (
        db.execute(text("select code, type, parent_code from org_unit where code = :c"), {"c": code}).mappings().first()
    )
    if unit is None:
        raise ValueError(f"there is no organisation unit {code}")
    if unit["type"] == "company":
        raise ValueError("the company is the root of the tree and has no parent")
    if parent_code is not None:
        if db.execute(text("select 1 from org_unit where code = :c"), {"c": parent_code}).first() is None:
            raise ValueError(f"{parent_code} is not an organisation unit")
        cursor: str | None = parent_code
        while cursor is not None:
            if cursor == code:
                raise ValueError(f"{code} cannot go under {parent_code}: it is already above it")
            cursor = db.execute(text("select parent_code from org_unit where code = :c"), {"c": cursor}).scalar()
    before = {"parent_code": unit["parent_code"]}
    db.execute(text("update org_unit set parent_code = :p where code = :c"), {"p": parent_code, "c": code})
    audit.record(db, actor, "org_unit.move", "org_unit", code, before=before, after={"parent_code": parent_code},
                 reason=reason)  # fmt: skip
    db.commit()
    return {"code": code, "parent_code": parent_code}


@router.get("/entity")
def read_entity(db: Db, ctx: MasterView) -> dict[str, Any]:
    """The company's legal entity: the name, PAN, CIN and address its documents carry."""
    found = legal_entity(db)
    if found is None:
        raise HTTPException(404, "This company has no legal entity yet.")
    return found


@router.get("/units")
def read_units(db: Db, ctx: MasterView) -> dict[str, Any]:
    """The unit tree and the flat list, for the organisation screen."""
    return {"units": units(db), "tree": tree(db), "kinds": list(UNIT_KINDS)}


@router.get("/stores")
def read_stores(db: Db, ctx: MasterView, location: str | None = None) -> list[dict[str, Any]]:
    """The stores, each under its place (bins are Phase 2)."""
    return stores(db, location=location)


@router.put("/units/{code}/parent")
def change_parent(code: str, body: ParentChange, db: Db, ctx: SettingsAdmin) -> dict[str, Any]:
    """Move a unit in the tree. Audited; the root cannot be moved."""
    try:
        return move(db, code, body.parent_code, Actor("user", str(ctx.user_id)), body.reason)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
