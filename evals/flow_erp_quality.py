"""Shared setup for the ERP data-quality evals (E226-E229): a company, a tiny ERP folder of the eval's own making, and the
checks the four evals share.

The company is the dataset's own (its masters, its stock history and a login per role). Each eval writes the five files
the simulated ERP reads and states its own expected answer from what it wrote and from the dataset's CSVs — no expected
number comes from the platform's code.
"""

import csv
import itertools
import os
import shutil
from pathlib import Path
from typing import Any

import lib

# the five files the simulated ERP sends, with the columns each eval may add to
COLUMNS = {
    "items.csv": (
        "code,name,description,category_code,kind,base_uom,purchase_uom,moq,standard_price,default_lead_days,"
        "make_or_buy,lot_size_min,low_level_code"
    ),
    "bom.csv": "parent_item_code,version,effective_from,status,line_no,component_item_code,qty_per,uom,scrap_pct",
    "stock_on_hand.csv": "item_code,location_code,qty",
    "open_pos.csv": "po_no,supplier_code,location_code,item_code,qty,uom,price,promised_date,status",
    "production_plan.csv": "order_no,product_code,qty,need_by,location_code,reason",
}


_STAMPS = itertools.count(1)


def _stamp(path: Path) -> None:
    """An export is dated by its file: put it a little before the pinned business day's 09:00 (the clock the sync
    reads), later than the file written before it, so the machine's own date never makes an export "in the future"."""
    from datetime import timedelta

    from p2p.formulas.calendar import business_now

    when = (business_now() - timedelta(hours=2) + timedelta(seconds=next(_STAMPS))).timestamp()
    os.utime(path, (when, when))


def check(out: lib.Outcome, ok: bool, message: str, severity: str = "high") -> bool:
    if not ok:
        out.find(severity, message)
    return bool(ok)


def skip(out: lib.Outcome, why: str) -> lib.Outcome:
    out.notes.append(why)
    out.metrics["skipped"] = why
    out.skipped = True  # type: ignore[attr-defined]
    return out


def company(prefix: str) -> lib.World:
    """The dataset's company: its masters, its stock history and a login per role (no demand, no orders)."""
    return lib.build_world(prefix, with_stock=True)


def write(
    where: Path,
    *,
    items: list[dict[str, Any]] | None = None,
    stock: list[dict[str, Any]] | None = None,
    pos: list[dict[str, Any]] | None = None,
    plan: list[dict[str, Any]] | None = None,
    bom: list[dict[str, Any]] | None = None,
) -> Path:
    """Write the five files under `<where>/erp`, adding any column a row carries that the file does not already have."""
    erp = Path(where) / "erp"
    erp.mkdir(parents=True, exist_ok=True)
    files = {
        "items.csv": items or [],
        "bom.csv": bom or [],
        "stock_on_hand.csv": stock or [],
        "open_pos.csv": pos or [],
        "production_plan.csv": plan or [],
    }
    for name, rows in files.items():
        fields = COLUMNS[name].split(",")
        fields += sorted({k for row in rows for k in row} - set(fields))
        with (erp / name).open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
        _stamp(erp / name)
    return Path(where)


def connected(world: lib.World, where: Path) -> int:
    """Make the company's ERP connection point at this folder, as the administrator's screen does."""
    from p2p.erp import sync
    from p2p.platform.sod import user

    return sync.ensure_connection(
        world.db, user(world.logins["Admin"]), dataset=Path(where), name="Eval ERP"
    )


def sync(
    world: lib.World, connection: int, entities: list[str] | None = None
) -> dict[str, Any]:
    from p2p.erp import sync as syncing
    from p2p.platform.sod import user

    return syncing.sync(
        world.db,
        user(world.logins["Admin"]),
        connection_id=connection,
        entities=entities,
    )


def item_row(world: lib.World, code: str) -> dict[str, Any]:
    from sqlalchemy import text

    found = (
        world.db.execute(text("select * from item where code = :c"), {"c": code})
        .mappings()
        .first()
    )
    if found is None:
        raise AssertionError(f"the company has no item {code}")
    return dict(found)


def dataset_item(code: str) -> dict[str, str]:
    return next(r for r in lib.rows("master", "item") if r["code"] == code)


def erp_item(code: str, **changes: Any) -> dict[str, Any]:
    """One of the dataset's items as the ERP's own `items.csv` row would carry it."""
    master = dataset_item(code)
    row: dict[str, Any] = {
        "code": master["code"],
        "name": master["name"],
        "description": master["description"],
        "category_code": master["category_code"],
        "kind": master["kind"],
        "base_uom": master["base_uom"],
        "purchase_uom": master["purchase_uom"],
        "moq": master["moq"],
        "standard_price": master["standard_price"],
        "default_lead_days": master["default_lead_days"],
        "make_or_buy": "buy",
        "lot_size_min": "",
        "low_level_code": "",
    }
    row.update(changes)
    return row


def copy_dataset_masters(destination: Path) -> Path:
    """A copy of the dataset's `master/` folder, for an import an eval means to change."""
    shutil.copytree(lib.DATASET / "master", destination / "master")
    return destination


def rewrite(
    master: Path, table: str, code_column: str, code: str, changes: dict[str, str]
) -> None:
    """Change one cell of one row of a copied master file, the way a client's spreadsheet would."""
    path = master / "master" / f"{table}.csv"
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields = list(reader.fieldnames or [])
        found = list(reader)
    for row in found:
        if row[code_column] == code:
            row.update(changes)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(found)
