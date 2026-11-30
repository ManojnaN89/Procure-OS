"""Who owns a field: the ERP or the platform (WP12 12.2).

The matrix is data (`field_owner`), read by both writers: an ERP sync writes only the fields the ERP owns, and a masters
import (or a person on the master screen, through `refuse_edit`) writes only the platform's. What the ERP owns is read
only to everyone else, and what the platform owns is never overwritten by a sync, so a price an ERP keeps is not
replaced by a spreadsheet and a GST rate the administrator keeps is not replaced by the ERP.

A field with no row is the platform's: the safe direction, since a sync may only write what the matrix grants it.
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.masters.import_rules import key_columns, policy
from p2p.masters.schema import Table

# the fields the ERP wrote before this matrix existed, kept as the fallback for an item so a sync behaves the same
ERP_DEFAULT = {
    "item": (
        "code",
        "name",
        "description",
        "category_code",
        "kind",
        "base_uom",
        "purchase_uom",
        "moq",
        "standard_price",
        "default_lead_days",
        "make_or_buy",
        "lot_size_min",
        "low_level_code",
    )
}
OWNERS = ("erp", "platform")


class OwnershipError(Exception):
    """A field someone is not allowed to change, naming who is."""


@dataclass(frozen=True)
class Row:
    entity: str
    field: str
    owner: str


def matrix(db: Session, entity: str | None = None) -> list[Row]:
    sql = "select entity, field, owner from field_owner"
    params: dict[str, Any] = {}
    if entity is not None:
        sql += " where entity = :e"
        params["e"] = entity
    return [Row(str(r[0]), str(r[1]), str(r[2])) for r in db.execute(text(sql + " order by entity, field"), params)]


def owner_of(db: Session, entity: str, field: str) -> str:
    found = db.execute(
        text("select owner from field_owner where entity = :e and field = :f"), {"e": entity, "f": field}
    ).scalar()
    if found is not None:
        return str(found)
    return "erp" if field in (ERP_DEFAULT["item"] if entity == "item" else carried(entity)) else "platform"


def erp_owned(db: Session, entity: str, fields: tuple[str, ...] | list[str] | None = None) -> set[str]:
    """The fields of one entity a sync may write. With no rows at all, the code's own default list for an item."""
    rows = matrix(db, entity)
    if not rows:
        return set(ERP_DEFAULT.get(entity, ()))
    names = set(fields) if fields is not None else {r.field for r in rows}
    return {r.field for r in rows if r.owner == "erp" and r.field in names}


def platform_owned(db: Session, entity: str, fields: tuple[str, ...] | list[str] | None = None) -> set[str]:
    rows = matrix(db, entity)
    if not rows:
        return set()
    names = set(fields) if fields is not None else {r.field for r in rows}
    return {r.field for r in rows if r.owner == "platform" and r.field in names}


def locked(db: Session, entity: str) -> set[str]:
    """The fields a person may not change on a screen or in an import: the ERP's."""
    return erp_owned(db, entity)


def carried(entity: str) -> set[str]:
    """The fields an ERP sync can actually write: what its row reader knows of that entity.

    Giving the ERP a field it never sends would be a matrix row that does nothing, so a move to the ERP is refused for
    one of these; giving it back to the platform is always allowed."""
    if entity == "item":
        from p2p.erp.master_sync import OWNED  # noqa: PLC0415 - the item reader's own list

        return set(OWNED)
    from p2p.erp.entity_import import MASTERS

    return next((_connector_defaults(spec) for spec in MASTERS.values() if spec.name == entity), set())


def _connector_defaults(spec: Table) -> set[str]:
    held = set(policy(spec.name).protected)
    if spec.name == "supplier":
        held.update(("pan_status", "registered_by"))
    if spec.name == "contract":
        held.update(("status", "supplier_code"))
    return (
        {field for field, _ in spec.columns} - held
        | set(key_columns(spec))
        | ({"supplier_code"} if spec.name == "contract" else set())
    )


def connector_fields(db: Session, spec: Table) -> set[str]:
    defaults = _connector_defaults(spec)
    explicit = {row.field: row.owner for row in matrix(db, spec.name)}
    return {field for field in defaults if explicit.get(field) != "platform"} | set(key_columns(spec))


def record_settings(
    db: Session, actor: Any, *, tenant: str | None, area: str, key: str, old: Any, new: Any, reason: str
) -> None:
    """Join the settings transaction and let Step 3 send the director's notification when available."""
    from p2p.platform import audit, setting_changes

    hook = getattr(setting_changes, "record_applied", None)
    if hook is not None and tenant is not None:
        hook(db, actor, tenant=tenant, area=area, key=key, old=old, new=new, reason=reason)
    else:
        audit.record(db, actor, f"erp.{area}", area, key, before=old, after=new, reason=reason)


def refuse_edit(db: Session, entity: str, changes: dict[str, Any], *, who: str = "the ERP") -> None:
    """Raise when any of these fields is the ERP's, naming them: used before a person's change is written."""
    held = sorted(set(changes) & locked(db, entity))
    if held:
        raise OwnershipError(
            f"{', '.join(held)} {'is' if len(held) == 1 else 'are'} kept by {who}: change "
            f"{'it' if len(held) == 1 else 'them'} in the ERP, or give the field to the platform first"
        )


def set_owner(
    db: Session, actor: Any, entity: str, field: str, owner: str, *, reason: str, tenant: str | None = None
) -> None:
    """Move one field between the two, audited, so the matrix says who writes it and since when."""
    if owner not in OWNERS:
        raise OwnershipError(f"a field is owned by the erp or the platform, not by '{owner}'")
    if owner == "erp" and field not in carried(entity):
        raise OwnershipError(
            f"the ERP's own file does not carry {entity}.{field}, so giving it to the ERP would change nothing; it stays "
            "the platform's"
        )
    before = db.execute(
        text("select owner from field_owner where entity = :e and field = :f"), {"e": entity, "f": field}
    ).scalar()
    db.execute(
        text(
            "insert into field_owner (entity, field, owner, set_by, set_at) values (:e, :f, :o, :by, now()) "
            "on conflict (entity, field) do update set owner = :o, set_by = :by, set_at = now()"
        ),
        {"e": entity, "f": field, "o": owner, "by": int(actor.id) if actor.id.isdigit() else None},
    )
    record_settings(
        db,
        actor,
        tenant=tenant,
        area="field_owner",
        key=f"{entity}.{field}",
        old={"owner": before} if before is not None else None,
        new={"owner": owner},
        reason=reason,
    )
    db.commit()
