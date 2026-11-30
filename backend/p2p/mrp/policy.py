"""Business-date versions of MRP policy and supplier shares."""

import json
from datetime import date
from decimal import Decimal, DecimalException
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import mrp
from p2p.mrp import setting_changes_stub
from p2p.platform import setting_changes
from p2p.platform.sod import Actor

FIELDS = (
    "lot_mode",
    "fixed_lot",
    "pack_qty",
    "fence_workdays",
    "date_tolerance_workdays",
    "qty_tolerance",
    "qty_quantum",
    "receiving_buffer_workdays",
    "rounding_policy",
)


class PolicyError(ValueError):
    def __init__(self, detail: str, *, code: str = "invalid_policy", status: int = 422):
        super().__init__(detail)
        self.code = code
        self.status = status


def decimal(value: Any, *, positive: bool = False) -> Decimal:
    try:
        if isinstance(value, (bool, float)):
            raise ValueError
        amount = Decimal(value)
        if not amount.is_finite() or not 0 <= amount < Decimal("100000000000000") or (positive and not amount):
            raise ValueError
        if amount != amount.quantize(mrp.QTY):
            raise ValueError
        return amount.quantize(mrp.QTY)
    except (DecimalException, TypeError, ValueError):
        raise PolicyError("Use a finite quantity with up to four decimal places") from None


def _days(value: Any) -> int:
    if type(value) is not int or not 0 <= value <= 2_147_483_647:
        raise PolicyError("Working days must be a non-negative integer")
    return value


def _values(raw: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    if raw.keys() - set(FIELDS):
        raise PolicyError("Unknown planning policy field")
    values = {**previous, **raw}
    mode = values["lot_mode"]
    if mode not in ("lot_for_lot", "fixed", "pack", "fixed_pack"):
        raise PolicyError("Use lot_for_lot, fixed, pack or fixed_pack")
    for key in ("fixed_lot", "pack_qty"):
        if values[key] is not None:
            values[key] = decimal(values[key], positive=True)
    fixed, pack = values["fixed_lot"], values["pack_qty"]
    if (fixed is not None) != (mode in ("fixed", "fixed_pack")) or (mode in ("pack", "fixed_pack") and pack is None):
        raise PolicyError("Set the increments required by the lot mode")
    values["qty_quantum"] = decimal(values["qty_quantum"], positive=True)
    values["qty_tolerance"] = decimal(values["qty_tolerance"])
    mrp.lot_qty(Decimal(0), Decimal(0), fixed, pack, None, values["qty_quantum"])
    for key in ("date_tolerance_workdays", "receiving_buffer_workdays", "fence_workdays"):
        if key != "fence_workdays" or values[key] is not None:
            values[key] = _days(values[key])
    if values["rounding_policy"] != "largest_remainder":
        raise PolicyError("The supported rounding policy is largest_remainder")
    return values


def resolved(db: Session, location: str | None, on: date) -> dict[str | None, dict[str, Any]]:
    rows = db.execute(
        text("""
        select distinct on (item_code) * from mrp_policy_version
        where effective_from <= :day and (location is null or location = :loc)
        order by item_code, location is not null desc, effective_from desc, revision desc
        """),
        {"day": on, "loc": location},
    ).mappings()
    return {row["item_code"]: dict(row) for row in rows}


def get(db: Session, item: str | None, location: str | None, on: date) -> dict[str, Any]:
    versions = resolved(db, location, on)
    row = versions.get(item) or versions[None]
    return {
        "policy": {key: row[key] for key in FIELDS},
        "effective_from": row["effective_from"],
        "revision": row["revision"],
    }


def get_shares(db: Session, item: str, location: str | None, on: date) -> dict[str, Any]:
    row = (
        db.execute(
            text("""
        select shares, effective_from, revision from mrp_supplier_share_version
        where item_code = :item and (location is null or location = :loc) and effective_from <= :day
        order by location is not null desc, effective_from desc, revision desc limit 1
        """),
            {"item": item, "loc": location, "day": on},
        )
        .mappings()
        .first()
    )
    return {
        "item_code": item,
        "location": location,
        "shares": row["shares"] if row else [],
        "effective_from": row["effective_from"] if row else None,
        "revision": row["revision"] if row else None,
    }


def _scope(db: Session, item: str | None, location: str | None) -> None:
    if (
        item is not None
        and not db.execute(
            text("select 1 from item where code = :item and nullif(btrim(base_uom), '') is not null"), {"item": item}
        ).scalar()
    ):
        raise PolicyError("Use an existing item with a configured base unit")
    if location is not None and (
        item is None or not db.execute(text("select 1 from location where code = :loc"), {"loc": location}).scalar()
    ):
        raise PolicyError("Use an existing location with an item scope")


def _shares(db: Session, shares: list[dict[str, Any]]) -> list[dict[str, str]]:
    if not shares:
        return []
    clean = [
        {"supplier_code": str(row["supplier_code"]).strip(), "pct": str(decimal(row["pct"], positive=True))}
        for row in shares
    ]
    mrp.split_qty(Decimal(1), clean, Decimal(1))
    codes = {row["supplier_code"] for row in clean}
    suppliers = set(
        db.execute(text("select code from supplier where code = any(:codes)"), {"codes": sorted(codes)}).scalars()
    )
    if codes != suppliers:
        raise PolicyError(f"Unknown suppliers: {', '.join(sorted(codes - suppliers))}")
    return sorted(clean, key=lambda row: row["supplier_code"])


def publish(
    db: Session,
    actor: Actor,
    *,
    tenant: str,
    item: str | None,
    location: str | None,
    on: date,
    today: date,
    expected: int | None,
    reason: str,
    values: dict[str, Any] | None = None,
    shares: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Serialize edits against release and record a complete effective version."""
    reason = reason.strip()
    if not reason or on < today:
        raise PolicyError("Give a reason and use a current or future effective date")
    lock(db)
    _scope(db, item, location)
    params: dict[str, Any] = {"item": item, "loc": location, "on": on, "actor": actor.identity, "reason": reason}
    payload: dict[str, Any]
    if shares is not None:
        if item is None:
            raise PolicyError("A supplier rule requires an item")
        previous = get_shares(db, item, location, on)
        latest = db.execute(
            text("""
            select max(revision) from mrp_supplier_share_version
            where item_code = :item and location is not distinct from :loc
            """),
            params,
        ).scalar()
        payload = {"shares": _shares(db, shares)}
        statement = text("""
            insert into mrp_supplier_share_version (item_code, location, effective_from, shares, created_by, reason)
            values (:item, :loc, :on, cast(:shares as jsonb), :actor, :reason) returning revision
            """)
        params["shares"] = json.dumps(payload["shares"])
        area = "mrp_supplier_shares"
    else:
        previous = get(db, item, location, on)
        latest = db.execute(
            text("""
            select max(revision) from mrp_policy_version
            where item_code is not distinct from :item and location is not distinct from :loc
            """),
            params,
        ).scalar()
        payload = _values(values or {}, previous["policy"])
        statement = text("""
            insert into mrp_policy_version (
                item_code, location, effective_from, lot_mode, fixed_lot, pack_qty, fence_workdays,
                date_tolerance_workdays, qty_tolerance, qty_quantum, receiving_buffer_workdays,
                rounding_policy, created_by, reason
            ) values (
                :item, :loc, :on, :lot_mode, :fixed_lot, :pack_qty, :fence_workdays,
                :date_tolerance_workdays, :qty_tolerance, :qty_quantum, :receiving_buffer_workdays,
                :rounding_policy, :actor, :reason
            ) returning revision
            """)
        params.update(payload)
        area = "mrp_policy"
    permitted = {latest} if latest is not None else {None, previous["revision"]}
    if expected not in permitted:
        raise PolicyError("Reload the current revision before editing", code="stale_revision", status=409)
    revision = int(db.execute(statement, params).scalar_one())
    result = {"revision": revision, "effective_from": on}
    record = getattr(setting_changes, "record_applied", setting_changes_stub.record_applied)
    record(
        db,
        actor,
        tenant=tenant,
        area=area,
        key=f"{item or '*'}/{location or '*'}",
        old=previous,
        new={**payload, **result},
        reason=reason,
    )
    db.commit()
    return result


def lock(db: Session) -> None:
    db.execute(text("select pg_advisory_xact_lock(hashtext('mrp_run'))"))
