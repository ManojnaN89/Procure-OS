"""Units of measure: the ERP's unit converted to the one the item is kept in (WP12 12.4).

An item is kept in one unit (`item.base_uom`). A client's ERP may send another: litres where we keep millilitres, a box of
twenty where we keep pieces. The factor is data (`item_uom_conversion`), one row per item and direction, so a conversion
is reproducible and a missing one is a refusal with a reason — never a guessed quantity.

A conflict is reported the same way: the row is kept with its reason in the run log, saying which two units met and which
conversion is missing, so a person adds it once and the next sync takes the row.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import audit
from p2p.platform.sod import Actor

QTY = Decimal("0.0001")


class UomError(ValueError):
    """A quantity in a unit that cannot be turned into the item's own."""


def _factor_row(db: Session, item: str, from_uom: str, to_uom: str) -> Decimal | None:
    found = db.execute(
        text("select factor from item_uom_conversion where item_code = :i and from_uom = :f and to_uom = :t"),
        {"i": item, "f": from_uom, "t": to_uom},
    ).scalar()
    return Decimal(found) if found is not None else None


def factor(db: Session, item: str, from_uom: str, to_uom: str) -> Decimal | None:
    """How many `to_uom` one `from_uom` makes: the row, else its inverse, else None when the pair is not known."""
    if from_uom == to_uom:
        return Decimal(1)
    direct = _factor_row(db, item, from_uom, to_uom)
    if direct is not None:
        return direct
    back = _factor_row(db, item, to_uom, from_uom)
    return (Decimal(1) / back) if back else None


def conflict(item: str, from_uom: str, to_uom: str) -> str:
    return (
        f"{item} is kept in {to_uom} and the ERP sends {from_uom}: give the conversion "
        f"(how many {to_uom} one {from_uom} is) and the row is taken"
    )


def convert(db: Session, item: str, qty: Decimal, from_uom: str, to_uom: str) -> Decimal:
    """The quantity in the item's own unit, to four places; a pair with no factor is a `UomError` naming it."""
    if not from_uom or not to_uom:
        raise UomError(f"{item}: a quantity needs a unit on both sides")
    one = factor(db, item, from_uom, to_uom)
    if one is None:
        raise UomError(conflict(item, from_uom, to_uom))
    return (qty * one).quantize(QTY, rounding=ROUND_HALF_UP)


def add(
    db: Session, actor: Actor, item: str, from_uom: str, to_uom: str, factor_value: Any, *, note: str | None = None
) -> int:
    """Record how many `to_uom` one `from_uom` is, audited; the inverse works from the same row."""
    if not item.strip() or not from_uom.strip() or not to_uom.strip():
        raise UomError("a conversion names the item, the unit the ERP sends and the unit we keep")
    if from_uom == to_uom:
        raise UomError("one unit is itself: a conversion is only needed between two different units")
    try:
        value = Decimal(str(factor_value)).quantize(Decimal("0.000001"))
    except (InvalidOperation, ValueError, TypeError):
        raise UomError(f"the factor '{factor_value}' is not a number") from None
    if value <= 0:
        raise UomError("the factor must be above zero")
    if db.execute(text("select 1 from item where code = :c"), {"c": item}).first() is None:
        raise UomError(f"there is no item {item}")
    made = db.execute(
        text(
            "insert into item_uom_conversion (item_code, from_uom, to_uom, factor, note) "
            "values (:i, :f, :t, :v, :n) "
            "on conflict (item_code, from_uom, to_uom) do update set factor = :v, note = :n returning id"
        ),
        {"i": item, "f": from_uom, "t": to_uom, "v": value, "n": note},
    ).scalar_one()
    audit.record(
        db, actor, "erp.uom", "item", item,
        after={"from_uom": from_uom, "to_uom": to_uom, "factor": str(value)}, reason=note or "a unit conversion",
    )  # fmt: skip
    db.commit()
    return int(made)


def conversions(db: Session, item: str | None = None) -> list[dict[str, Any]]:
    sql = "select item_code, from_uom, to_uom, factor, note from item_uom_conversion"
    params: dict[str, Any] = {}
    if item is not None:
        sql += " where item_code = :i"
        params["i"] = item
    return [
        {
            "item_code": r["item_code"],
            "from_uom": r["from_uom"],
            "to_uom": r["to_uom"],
            "factor": str(r["factor"]),
            "note": r["note"],
        }
        for r in db.execute(text(sql + " order by item_code, from_uom"), params).mappings()
    ]
