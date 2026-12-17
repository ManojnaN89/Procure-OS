"""Identity: what the ERP calls a thing, and which of our rows it is.

Our own codes are the primary keys (`item.code`, `po.no`); a client's ERP has its own keys beside them. This table says
"the ERP's key K, in system S, is our row R of entity E", so a later sync resolves the same thing to the same row instead
of guessing from a code, and a key that turns up pointing at a second row is a conflict a person reads rather than a
duplicate row the platform made.

`system` names the connector a key came from (`erp:simulated`, `erp:sftp`, `erp:api`, or the connection's own
`external_system` config when a client's ERP has a name of its own).
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import audit
from p2p.platform.sod import Actor

ENTITIES = ("item", "supplier", "location", "customer", "po", "production_order")
DEFAULT_SYSTEM = "erp:simulated"


class ExternalRefError(ValueError):
    """A key that cannot be one row: it already points at another, or the row already has another key."""


@dataclass(frozen=True)
class Ref:
    entity: str
    internal_id: str
    system: str
    external_key: str
    external_label: str | None


def resolve(db: Session, entity: str, system: str, external_key: str) -> str | None:
    """Our row for the ERP's key, or None when the key is new to this system."""
    return db.execute(
        text("select internal_id from external_ref where entity = :e and system = :s and external_key = :k"),
        {"e": entity, "s": system, "k": external_key},
    ).scalar()


def po_line_key(number: str, line: int) -> str:
    """A native line number is only unique within its purchase order."""
    return f"{number}/{line}"


def sap_po_line_number(value: Any) -> int:
    native = str(value)
    if len(native) > 5 or not native.isascii() or not native.isdigit() or int(native) == 0:
        raise ExternalRefError("The SAP purchase order item number must be a positive number of at most five digits.")
    return int(native)


def sap_po_line_key(row: dict[str, Any]) -> str:
    return po_line_key(row["po_no"], sap_po_line_number(row.get("po_line_no")))


def resolve_po_line(db: Session, system: str, native_number: str, native_line: int, local_number: str) -> int:
    linked = resolve(db, "po_line", system, po_line_key(native_number, native_line))
    if linked is None:
        return native_line
    local, _, line = linked.rpartition("/")
    if local != local_number or not line.isascii() or not line.isdigit():
        raise ExternalRefError("The SAP purchase order item has a conflicting platform reference.")
    return int(line)


def remember(
    db: Session,
    actor: Actor,
    *,
    entity: str,
    system: str,
    external_key: str,
    internal_id: str,
    label: str | None = None,
) -> str:
    """Record that the ERP's key is this row, and say which row that is. Returns the internal id.

    A key names one row within a system: a key that already names another row is refused with both sides named, because
    that is a duplicate for a person to settle, not a silent overwrite. One row may hold several keys (the ERP's own
    number for an order, then the number it gave it when it posted it).
    """
    key = external_key.strip()
    if not key:
        raise ExternalRefError("an external key cannot be empty: the ERP's own key names the row")
    found = resolve(db, entity, system, key)
    if found is not None and found != internal_id:
        raise ExternalRefError(
            f"the ERP's {entity} key {key} is {found} here; this row calls it {internal_id}, so one of the two is a duplicate"
        )
    if found is not None:
        db.execute(
            text(
                "update external_ref set last_seen_at = now(), external_label = coalesce(:label, external_label) "
                "where entity = :e and system = :s and external_key = :k"
            ),
            {"e": entity, "s": system, "k": key, "label": label},
        )
        return internal_id
    db.execute(
        text(
            "insert into external_ref (entity, internal_id, system, external_key, external_label) "
            "values (:e, :i, :s, :k, :label)"
        ),
        {"e": entity, "i": internal_id, "s": system, "k": key, "label": label},
    )
    audit.record(
        db, actor, "erp.external_ref", entity, internal_id,
        after={"system": system, "external_key": key, "label": label},
        reason=f"the ERP calls this {entity} {key}",
    )  # fmt: skip
    return internal_id


def of(db: Session, entity: str, internal_id: str) -> list[Ref]:
    """Every external key this row is known by, in every system."""
    return [
        Ref(entity, str(r["internal_id"]), str(r["system"]), str(r["external_key"]), r["external_label"])
        for r in db.execute(
            text(
                "select internal_id, system, external_key, external_label from external_ref "
                "where entity = :e and internal_id = :i order by system"
            ),
            {"e": entity, "i": internal_id},
        ).mappings()
    ]


def listing(db: Session, entity: str | None = None, system: str | None = None) -> list[dict[str, Any]]:
    sql = "select entity, internal_id, system, external_key, external_label, last_seen_at from external_ref"
    where, params = [], {}
    if entity is not None:
        where.append("entity = :e")
        params["e"] = entity
    if system is not None:
        where.append("system = :s")
        params["s"] = system
    if where:
        sql += " where " + " and ".join(where)
    return [
        {
            "entity": r["entity"],
            "internal_id": r["internal_id"],
            "system": r["system"],
            "external_key": r["external_key"],
            "label": r["external_label"],
            "last_seen_at": r["last_seen_at"].isoformat() if r["last_seen_at"] else None,
        }
        for r in db.execute(text(sql + " order by entity, internal_id"), params).mappings()
    ]


def similar(db: Session, entity: str, name: str, *, exclude: str | None = None) -> list[str]:
    """Rows recorded under this name, other than `exclude`: a new key with an old name is a likely duplicate."""
    if not name.strip():
        return []
    sql = "select distinct internal_id from external_ref where entity = :e and lower(external_label) = lower(:n)"
    params: dict[str, Any] = {"e": entity, "n": name.strip()}
    if exclude is not None:
        sql += " and internal_id <> :x"
        params["x"] = exclude
    return [str(v) for v in db.execute(text(sql), params).scalars()]
