"""Who owns a master row, and the ERP's key beside ours (WP1; the ownership matrix and its enforcement are WP12).

`source_owner` says who decides a row: `erp` (the client's system sends it, a sync may overwrite it) or `platform` (it is
made and changed here). WP1 writes the column and reads it; nothing enforces the matrix yet (G10).

`external_ref` keeps the client's own key for a row: one row per entity, system and key, so a code that changes does not
break the link and a second system is added without a column per system.
"""

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import audit
from p2p.platform.sod import Actor

# the masters whose owner is declared (migration 0224, and 0221-0222 for the organisation's own tables)
OWNED = (
    "company",
    "org_unit",
    "location",
    "department",
    "cost_centre",
    "store",
    "region",
    "item",
    "item_category",
    "supplier",
    "payment_terms",
    "gl_account",
)
OWNERS = ("erp", "platform")


def owner_of(db: Session, entity: str, internal_id: str) -> str:
    """Who decides this master row. A row that is not there, or a table that declares no owner, reads as the platform's."""
    if entity not in OWNED:
        raise ValueError(f"{entity} does not declare a source owner")
    found = db.execute(
        text(f"select source_owner from {entity} where code = :id"),  # noqa: S608 - a fixed list of tables
        {"id": internal_id},
    ).scalar()
    return str(found or "platform")


def refs(db: Session, entity: str, internal_id: str) -> list[dict[str, Any]]:
    """Every external key the company holds for one of its rows."""
    rows = db.execute(
        text(
            "select system, external_key, source_owner, first_seen_at, last_seen_at from external_ref "
            "where entity = :e and internal_id = :i order by system"
        ),
        {"e": entity, "i": internal_id},
    ).mappings()
    return [dict(r) for r in rows]


def internal_id_of(db: Session, entity: str, system: str, external_key: str) -> str | None:
    """Our code for the client's key, or None when this system never sent it."""
    found = db.execute(
        text("select internal_id from external_ref where entity = :e and system = :s and external_key = :k"),
        {"e": entity, "s": system, "k": external_key},
    ).scalar()
    return str(found) if found is not None else None


def link(
    db: Session,
    entity: str,
    internal_id: str,
    *,
    system: str,
    external_key: str,
    owner: str = "erp",
    actor: Actor,
) -> None:
    """Record the client system's key for one of our rows, and that the system owns it. Audited."""
    if entity not in OWNED:
        raise ValueError(f"{entity} does not declare a source owner")
    if owner not in OWNERS:
        raise ValueError(f"owner must be one of {', '.join(OWNERS)}")
    found = internal_id_of(db, entity, system, external_key)
    if found is not None and found != internal_id:
        raise ValueError(
            f"{entity} {system} key {external_key} is {found} here; it cannot be re-pointed to {internal_id}"
        )
    db.execute(
        text(
            "insert into external_ref (entity, internal_id, system, external_key, source_owner, last_seen_at) "
            "values (:e, :i, :s, :k, :o, now()) "
            "on conflict (entity, system, external_key) do update set"
            " source_owner = excluded.source_owner, last_seen_at = now()"
        ),
        {"e": entity, "i": internal_id, "s": system, "k": external_key, "o": owner},
    )
    db.execute(
        text(f"update {entity} set source_owner = :o where code = :i"),  # noqa: S608 - a fixed list of tables
        {"o": owner, "i": internal_id},
    )
    audit.record(db, actor, "external_ref.link", entity, internal_id,
                 after={"system": system, "external_key": external_key, "source_owner": owner})  # fmt: skip
    db.commit()
