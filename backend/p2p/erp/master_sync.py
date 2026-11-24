"""The item master the ERP sends, written into `item`.

`masters/importer.py` loads a whole dataset (twenty CSVs, the first import replacing every table); the ERP hands over one
flat `items.csv` with thirteen columns and expects an upsert. So this is one small audited upsert of those columns, by
item code: it adds an item, changes the fields the ERP owns, and leaves the rest (GST, HSN, ABC class, prices the buyer
keeps) to the administrator's master screen.
"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.money import to_decimal
from p2p.platform import audit
from p2p.platform.sod import Actor

KINDS = ("goods", "service")
MAKE_OR_BUY = ("make", "buy")
QTY = Decimal("0.0001")
# the columns the ERP owns; the platform's own (GST, HSN, ABC class) stay as the administrator leaves them
OWNED = (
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


@dataclass
class MasterCounts:
    rows: list[tuple[str, str, str | None]] = field(default_factory=list)

    @property
    def loaded(self) -> int:
        return sum(1 for _, outcome, _ in self.rows if outcome == "loaded")

    @property
    def updated(self) -> int:
        return sum(1 for _, outcome, _ in self.rows if outcome == "updated")

    @property
    def rejected(self) -> list[tuple[str, str]]:
        return [(key, reason or "") for key, outcome, reason in self.rows if outcome == "rejected"]

    @property
    def counts(self) -> dict[str, int]:
        return {"loaded": self.loaded, "updated": self.updated, "rejected": len(self.rejected)}


def _text(row: dict[str, Any], name: str) -> str:
    return str(row.get(name) or "").strip()


def _whole(value: str, name: str, *, least: int = 0) -> int | None:
    if not value:
        return None
    try:
        number = int(value)
    except ValueError:
        raise ValueError(f"{name} '{value}' is not a whole number") from None
    if number < least:
        raise ValueError(f"{name} must be {least} or more")
    return number


def _quantity(value: str, name: str) -> Decimal | None:
    if not value:
        return None
    try:
        number = to_decimal(value).quantize(QTY)
    except (InvalidOperation, ValueError):
        raise ValueError(f"{name} '{value}' is not a number") from None
    if number < 0:
        raise ValueError(f"{name} must not be negative")
    return number


def _values(row: dict[str, Any], categories: set[str]) -> dict[str, Any]:
    code = _text(row, "code")
    if not code:
        raise ValueError("code is missing")
    name = _text(row, "name")
    if not name:
        raise ValueError("name is missing")
    category = _text(row, "category_code")
    if not category:
        raise ValueError("category_code is missing")
    if category not in categories:
        raise ValueError(f"category {category} is not an item category")
    kind = _text(row, "kind") or "goods"
    if kind not in KINDS:
        raise ValueError(f"kind '{kind}' must be goods or service")
    make_or_buy = _text(row, "make_or_buy") or "buy"
    if make_or_buy not in MAKE_OR_BUY:
        raise ValueError(f"make_or_buy '{make_or_buy}' must be make or buy")
    return {
        "code": code,
        "name": name,
        "description": _text(row, "description") or None,
        "category_code": category,
        "kind": kind,
        "base_uom": _text(row, "base_uom") or None,
        "purchase_uom": _text(row, "purchase_uom") or None,
        "moq": _whole(_text(row, "moq"), "moq"),
        "standard_price": _quantity(_text(row, "standard_price"), "standard_price"),
        "default_lead_days": _whole(_text(row, "default_lead_days"), "default_lead_days"),
        "make_or_buy": make_or_buy,
        "lot_size_min": _quantity(_text(row, "lot_size_min"), "lot_size_min"),
        "low_level_code": _whole(_text(row, "low_level_code"), "low_level_code"),
    }


def sync_items(db: Session, actor: Actor, rows: list[dict[str, Any]]) -> MasterCounts:
    """Upsert these items by code. Commits; returns what it did and every row it refused, with the reason."""
    counts = MasterCounts()
    categories = set(db.execute(text("select code from item_category")).scalars())
    for row in rows:
        try:
            item = _values(row, categories)
        except ValueError as exc:
            counts.rows.append((_text(row, "code") or "an item without a code", "rejected", str(exc)))
            continue
        counts.rows.append((item["code"], "loaded" if _upsert(db, actor, item) else "updated", None))
    db.commit()
    return counts


def _upsert(db: Session, actor: Actor, item: dict[str, Any]) -> bool:
    """Write one item; True when it was made now. Only the fields that differ are audited."""
    have = (
        db.execute(
            text(f"select {', '.join(OWNED)} from item where code = :code"),  # noqa: S608 - OWNED is a constant
            {"code": item["code"]},
        )
        .mappings()
        .first()
    )
    if have is None:
        columns = ", ".join(("code", *OWNED, "active"))
        marks = ", ".join(f":{c}" for c in ("code", *OWNED))
        db.execute(
            text(f"insert into item ({columns}) values ({marks}, true)"),  # noqa: S608 - OWNED is a constant
            item,
        )
        audit.record(
            db, actor, "erp.item", "item", item["code"],
            after={c: str(item[c]) for c in OWNED if item[c] is not None}, reason="the ERP sent this item",
        )  # fmt: skip
        return True
    changed = {c: str(item[c]) for c in OWNED if _shown(have[c]) != _shown(item[c])}
    if changed:
        assignments = ", ".join(f"{c} = :{c}" for c in OWNED)
        db.execute(text(f"update item set {assignments} where code = :code"), item)  # noqa: S608
        audit.record(
            db, actor, "erp.item", "item", item["code"],
            before={c: _shown(have[c]) for c in changed}, after=changed, reason="the ERP changed this item",
        )  # fmt: skip
    return False


def _shown(value: Any) -> str:
    """A stored value and a row's value compared as the same text (Decimal 20.0000 and '20.00' are one quantity)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, Decimal)):
        return f"{Decimal(value).normalize():f}"
    return str(value)
