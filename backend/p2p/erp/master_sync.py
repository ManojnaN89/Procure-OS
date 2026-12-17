"""The item master the ERP sends, written into `item`.

`masters/importer.py` loads a whole dataset (twenty CSVs, the first import replacing every table); the ERP hands over one
flat `items.csv` and expects an upsert. So this is one small audited upsert of those columns, by item code: it adds an
item, changes the fields the ERP owns, and leaves the rest (GST, HSN, ABC class, prices the buyer keeps) to the
administrator's master screen.

Two things decide who writes what (WP12):

* the ownership matrix (`erp/ownership.py`): only the fields the ERP owns are written, and the row says which fields it
  left to the platform when the ERP sent a different value for one;
* identity (`erp/external_ref.py`): the ERP's own key names the row. A key already known resolves to it, so a client's
  key that is not our code still lands on the same item, and a key that points at a second row is a refusal, not a
  duplicate. A new key whose name is an item we already have is taken in and the row says so, for a person to settle.
"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.erp import external_ref, ownership
from p2p.formulas.money import round_money, to_decimal
from p2p.platform import audit
from p2p.platform.sod import Actor

KINDS = ("goods", "service")
MAKE_OR_BUY = ("make", "buy")
QTY = Decimal("0.0001")
# the columns this sync knows; which of them it may write is the ownership matrix, and this is the seed of it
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
    if not number.is_finite():
        raise ValueError(f"{name} '{value}' is not a number")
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
    standard_price = _quantity(_text(row, "standard_price"), "standard_price")
    return {
        "code": code,
        "name": name,
        "description": _text(row, "description") or None,
        "category_code": category,
        "kind": kind,
        "base_uom": _text(row, "base_uom") or None,
        "purchase_uom": _text(row, "purchase_uom") or None,
        "moq": _whole(_text(row, "moq"), "moq"),
        "standard_price": round_money(standard_price) if standard_price is not None else None,
        "default_lead_days": _whole(_text(row, "default_lead_days"), "default_lead_days"),
        "make_or_buy": make_or_buy,
        "lot_size_min": _quantity(_text(row, "lot_size_min"), "lot_size_min"),
        "low_level_code": _whole(_text(row, "low_level_code"), "low_level_code"),
    }


def sync_items(
    db: Session, actor: Actor, rows: list[dict[str, Any]], *, system: str = external_ref.DEFAULT_SYSTEM
) -> MasterCounts:
    """Upsert these items by their key. Commits; returns what it did and every row it refused, with the reason."""
    counts = MasterCounts()
    categories = set(db.execute(text("select code from item_category")).scalars())
    owned = [c for c in OWNED if c in ownership.erp_owned(db, "item", OWNED)]
    held = [c for c in OWNED if c not in owned]  # given to the platform: the ERP's value is not written
    for row in rows:
        key = _text(row, "external_key") or _text(row, "code")
        try:
            item = _values(row, categories)
            item["code"], note = _identity(db, item, key, system)
        except (ValueError, external_ref.ExternalRefError) as exc:
            counts.rows.append((key or "an item without a code", "rejected", str(exc)))
            continue
        try:
            outcome, kept = _upsert(db, actor, item, owned, held)
        except ValueError as exc:  # one item's identity is one row: a clash of codes is the row's refusal
            counts.rows.append((item["code"], "rejected", str(exc)))
            continue
        notes = [n for n in (note, *(f"kept the platform's own {c}" for c in kept)) if n]
        counts.rows.append((item["code"], outcome, "; ".join(notes) or None))
        if external_ref.resolve(db, "item", system, key) is not None:
            continue
        external_ref.remember(
            db, actor, entity="item", system=system, external_key=key, internal_id=item["code"], label=item["name"]
        )
    db.commit()
    return counts


def _identity(db: Session, item: dict[str, Any], key: str, system: str) -> tuple[str, str | None]:
    """Our row for the ERP's key: the one it already names, else this row's code; with a note when a new key looks like
    an item we already have."""
    if not key:
        raise ValueError("code is missing")
    found = external_ref.resolve(db, "item", system, key)
    if found is not None:
        if (
            found != item["code"]
            and db.execute(text("select 1 from item where code = :c"), {"c": item["code"]}).first()
        ):
            raise external_ref.ExternalRefError(
                f"the ERP's item key {key} is {found} here; this row calls it {item['code']}, so one of the two is a "
                "duplicate"
            )
        return found, None
    similar = set(external_ref.similar(db, "item", item["name"], exclude=item["code"]))
    similar.update(  # an item the ERP renamed is known by its name now, not only by the one its key first came with
        str(code)
        for code in db.execute(
            text("select code from item where lower(name) = lower(:n) and code <> :c"),
            {"n": item["name"].strip(), "c": item["code"]},
        ).scalars()
    )
    if similar:
        return item["code"], f"the name matches {', '.join(sorted(similar))}: check they are not the same item"
    return item["code"], None


def _upsert(
    db: Session, actor: Actor, item: dict[str, Any], owned: list[str], held: list[str]
) -> tuple[str, list[str]]:
    """Write one item and audit the values that change."""
    columns = ["code", *owned, *held]
    have = (
        db.execute(
            text(f"select {', '.join(columns)} from item where code = :code"),  # noqa: S608 - the columns are constants
            {"code": item["code"]},
        )
        .mappings()
        .first()
    )
    if have is None:
        all_columns = ", ".join(("code", *owned, *held, "active"))
        marks = ", ".join(f":{c}" for c in ("code", *owned, *held))
        db.execute(
            text(f"insert into item ({all_columns}) values ({marks}, true)"),  # noqa: S608 - the columns are constants
            item,
        )
        audit.record(
            db, actor, "erp.item", "item", item["code"],
            after={c: str(item[c]) for c in (*owned, *held) if item[c] is not None}, reason="the ERP sent this item",
        )  # fmt: skip
        return "loaded", []
    changed = {c: str(item[c]) for c in owned if _shown(have[c]) != _shown(item[c])}
    kept = [c for c in held if _shown(have[c]) != _shown(item[c])]
    if changed:
        assignments = ", ".join(f"{c} = :{c}" for c in owned)
        db.execute(text(f"update item set {assignments} where code = :code"), item)  # noqa: S608
        audit.record(
            db, actor, "erp.item", "item", item["code"],
            before={c: _shown(have[c]) for c in changed}, after=changed, reason="the ERP changed this item",
        )  # fmt: skip
    return ("updated" if changed else "unchanged"), kept


def _shown(value: Any) -> str:
    """A stored value and a row's value compared as the same text (Decimal 20.0000 and '20.00' are one quantity)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, Decimal)):
        return f"{Decimal(value).normalize():f}"
    return str(value)
