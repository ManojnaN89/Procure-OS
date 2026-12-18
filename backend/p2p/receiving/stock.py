"""Stock: how much of every item is at every location, and the load of movement history from a dataset."""

import time
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import stock as rules
from p2p.formulas.calendar import business_today
from p2p.formulas.material import earmarked, free_stock
from p2p.formulas.money import format_inr, format_qty, round_money
from p2p.formulas.quantities import STORAGE_MAX
from p2p.masters import standard_prices
from p2p.masters.importer import ImportReport, Problem, read_table
from p2p.masters.schema import Table
from p2p.platform import audit, company_state, settings, tenants
from p2p.platform.sod import Actor, user
from p2p.receiving import batches

MOVEMENT = Table(
    "stock_movement",
    "stock_movement",
    (
        ("id", "text"),
        ("item_code", "text"),
        ("location_code", "text"),
        ("date", "date"),
        ("type", "text"),
        ("qty", "numeric(18,4)"),
        ("unit_cost", "numeric(18,4)"),
        ("cost_centre_code", "text"),
        ("ref_doc", "text"),
    ),
    ("id",),
    (("item_code", "item", "code"), ("location_code", "location", "code")),
)
TYPES = {"receipt", "issue", "return", "adjust", "transfer_in", "transfer_out"}
COUNT_AUTO_DEFAULT = "5000"


def count_auto_limit(db: Session) -> Decimal:
    return settings.number(db, "count_auto_value", COUNT_AUTO_DEFAULT)


_LEVELS = """
    select l.item_code, i.name as item_name, i.base_uom as uom, c.name as category,
           l.location_code, loc.name as location_name,
           l.on_hand, coalesce(o.qty, 0) as on_order, l.last_movement,
           p.reorder_policy as policy, p.reorder_point, p.safety_stock, p.min_qty, p.max_qty, p.order_qty
    from stock_level l
    join item i on i.code = l.item_code
    join item_category c on c.code = i.category_code
    join location loc on loc.code = l.location_code
    left join item_location p on p.item_code = l.item_code and p.location_code = l.location_code
    left join (
        select item_code, loc, sum(qty) as qty from (
            select rl.item_code, rl.delivery_location as loc, rl.base_qty as qty
            from request_line rl join request r on r.no = rl.request_no
            where rl.status in ('open', 'sourcing') and r.status in ('draft', 'submitted', 'approved', 'returned')
            union all
            select pl.item_code, po.ship_to_location, pl.base_qty * greatest(pl.qty - pl.received_qty, 0) / pl.qty
            from po_line pl join po on po.no = pl.po_no
            where pl.status in ('open', 'part_received')
              and po.status in ('draft', 'submitted', 'approved', 'sent', 'acknowledged', 'part_received')
        ) u group by item_code, loc
    ) o on o.item_code = l.item_code and o.loc = l.location_code
"""

# stock set aside for open material requests, per item-location
_RESERVED = (
    "select coalesce(sum(reserved_qty), 0) from material_request_line "
    "where status = 'open' and item_code = :i and location_code = :l"
)


# per open order line: what a store check's confirmation pegged on it for open material request lines that did not buy it
# (requests/supply_dates.py, B1), at most what the line still brings. Those goods are on order, but for the orders.
FREE_PEGGED = """
    select pl.po_no, pl.line_no, pl.item_code, po.ship_to_location as location_code,
           least(pg.qty, greatest(coalesce(pl.base_qty, pl.qty) * greatest(pl.qty - pl.received_qty, 0) / pl.qty, 0))
           as qty
    from (select sp.po_no, sp.po_line_no, sum(sp.qty) as qty from supply_peg sp
          join material_request_line m on m.id = sp.mr_line_id and m.status = 'open'
          where not exists (select 1 from po_line_source s join material_request_buy b
                            on b.request_no = s.request_no and b.request_line_no = s.request_line_no
                            where s.po_no = sp.po_no and s.po_line_no = sp.po_line_no and b.mr_line_id = sp.mr_line_id)
          group by sp.po_no, sp.po_line_no) pg
    join po_line pl on pl.po_no = pg.po_no and pl.line_no = pg.po_line_no
    join po on po.no = pl.po_no
    where pl.status in ('open', 'part_received') and pl.qty > 0
      and po.status in ('draft', 'submitted', 'approved', 'sent', 'acknowledged', 'part_received')
"""


def _pegged_on_order(db: Session) -> dict[tuple[str, str], Decimal]:
    """Per item-location, what is on order but pegged for material requests by a confirmed store check."""
    found: dict[tuple[str, str], Decimal] = {}
    sql = f"select item_code, location_code, sum(qty) from ({FREE_PEGGED}) p group by 1, 2"  # noqa: S608 - fixed SQL
    for item, place, qty in db.execute(text(sql)):
        found[(item, place)] = Decimal(qty)
    return found


@dataclass
class StockLine:
    item_code: str
    item_name: str
    uom: str | None
    category: str
    location_code: str
    location_name: str
    on_hand: Decimal
    on_order: Decimal
    policy: str | None
    reorder_point: Decimal | None
    safety_stock: Decimal | None
    min_qty: Decimal | None
    max_qty: Decimal | None
    order_qty: Decimal | None
    last_movement: str | None
    status: str  # judged on the free stock: what is set aside for material requests is not there for anything else
    reserved: Decimal = Decimal(0)  # set aside for open material requests
    for_requests: Decimal = Decimal(0)  # of on_order, what is bought (or pegged) for material requests
    quarantine: Decimal = Decimal(0)  # held, waiting for a quality decision (not in on_hand)
    blocked: Decimal = Decimal(0)  # held, judged bad (not in on_hand)
    holds: int = 0  # open holds

    @property
    def free(self) -> Decimal:
        return self.on_hand - self.reserved

    @property
    def available(self) -> Decimal:
        """What may be issued or set aside: usable less set aside less the safety stock (negative when below it)."""
        return free_stock(self.on_hand, self.reserved, self.safety_stock)

    @property
    def free_on_order(self) -> Decimal:
        return self.on_order - self.for_requests


def _material_held(db: Session) -> dict[tuple[str, str], tuple[Decimal, Decimal]]:
    """Per item-location: stock set aside for open material requests, and what is still on order for them."""
    held: dict[tuple[str, str], tuple[Decimal, Decimal]] = {}
    for r in db.execute(
        text(
            "select item_code, location_code, need_qty, issued_qty, reserved_qty, requested_qty "
            "from material_request_cover where status = 'open'"
        )
    ).mappings():
        key = (r["item_code"], r["location_code"])
        res, ear = held.get(key, (Decimal(0), Decimal(0)))
        coming = earmarked(r["need_qty"], r["issued_qty"], r["reserved_qty"], r["requested_qty"])
        held[key] = (res + r["reserved_qty"], ear + coming)
    return held


def _held_quality(db: Session) -> dict[tuple[str, str, str], Decimal]:
    """Per item-location: quarantine and blocked stock, and the number of open holds."""
    out: dict[tuple[str, str, str], Decimal] = {}
    for r in db.execute(
        text("select item_code, location_code, quality, qty from stock_quality_level where quality <> 'usable'")
    ):
        out[(r[0], r[1], r[2])] = Decimal(r[3])
    for r in db.execute(
        text("select item_code, location_code, count(*) from stock_hold where closed_at is null group by 1, 2")
    ):
        out[(r[0], r[1], "holds")] = Decimal(r[2])
    return out


def stock_levels(db: Session, *, location: str | None = None, item: str | None = None) -> list[StockLine]:
    """Every item-location with its status. On order is what open requests still ask for and orders still bring. Stock
    set aside for material requests, and what is on order for them, are shown apart and do not count as free."""
    sql = _LEVELS
    params: dict[str, Any] = {}
    clauses = []
    if location:
        clauses.append("l.location_code = :loc")
        params["loc"] = location
    if item:
        clauses.append("l.item_code = :item")
        params["item"] = item
    if clauses:
        sql += " where " + " and ".join(clauses)
    out = []
    held = _material_held(db)
    quality = _held_quality(db)
    pegged = _pegged_on_order(db)
    for r in db.execute(text(sql + " order by l.location_code, l.item_code"), params).mappings():
        on_order = r["on_order"]
        key = (r["item_code"], r["location_code"])
        reserved, coming = held.get(key, (Decimal(0), Decimal(0)))
        # what was requested for them, or a confirmed check pegged for them, and has not arrived is still on order
        for_requests = min(coming + pegged.get(key, Decimal(0)), on_order)
        out.append(
            StockLine(
                item_code=r["item_code"],
                item_name=r["item_name"],
                uom=r["uom"],
                category=r["category"],
                location_code=r["location_code"],
                location_name=r["location_name"],
                on_hand=r["on_hand"],
                on_order=on_order,
                policy=r["policy"],
                reorder_point=r["reorder_point"],
                safety_stock=r["safety_stock"],
                min_qty=r["min_qty"],
                max_qty=r["max_qty"],
                order_qty=r["order_qty"],
                last_movement=r["last_movement"].isoformat() if r["last_movement"] else None,
                reserved=reserved,
                for_requests=for_requests,
                quarantine=quality.get((r["item_code"], r["location_code"], "quarantine"), Decimal(0)),
                blocked=quality.get((r["item_code"], r["location_code"], "blocked"), Decimal(0)),
                holds=int(quality.get((r["item_code"], r["location_code"], "holds"), 0)),
                status=rules.stock_status(
                    r["on_hand"],
                    on_order - for_requests,
                    policy=r["policy"],
                    reorder_point=r["reorder_point"],
                    safety_stock=r["safety_stock"],
                    max_qty=r["max_qty"],
                    reserved=reserved,
                ),
            )
        )
    return out


def import_movements(db: Session, dataset: Path, *, actor: Actor = audit.SYSTEM, dry_run: bool = False) -> ImportReport:
    """Replace the loaded stock history with history/stock_movement.csv. Movements the platform recorded stay. Only
    before go-live (D-02): after it, stock is corrected with a count. Imported evidence already used stays too."""
    company_state.require_state(db, "stock")
    started = time.monotonic()
    report = ImportReport(dry_run=dry_run)
    items = {r[0] for r in db.execute(text("select code from item"))}
    locations = {r[0] for r in db.execute(text("select code from location"))}
    if not dry_run:
        # Use the same lock as issues and transfers before deciding which history has been used.
        imported_places = db.execute(
            text("select distinct item_code, location_code from stock_movement where source = 'import'")
        )
        for item, location in sorted((row[0], row[1]) for row in imported_places):
            lock_place(db, item, location)
    kept = _used_import_ids(db)
    seen: dict[str, int] = {}
    rows: list[dict[str, Any]] = []
    for line, row in read_table(dataset / "history" / "stock_movement.csv", MOVEMENT, report):
        reason = None
        if row["id"] is None:
            reason = "id must not be empty"
        elif row["id"] in seen:
            reason = f"duplicate of line {seen[row['id']]} (same id)"
        elif row["type"] not in TYPES:
            reason = f"type '{row['type']}' is not one of {', '.join(sorted(TYPES))}"
        elif row["date"] is None or row["qty"] is None:
            reason = "date and qty are required"
        elif row["qty"] < 0 and row["type"] != "adjust":
            reason = f"qty {row['qty']} must not be negative for a {row['type']}"
        elif row["item_code"] not in items:
            reason = f"item_code '{row['item_code']}' not found in item"
        elif row["location_code"] not in locations:
            reason = f"location_code '{row['location_code']}' not found in location"
        if reason:
            report.rejected.append(Problem("stock_movement", line, reason))
            continue
        seen[row["id"]] = line
        if _kept_history("stock_movement", line, row["id"], kept, report):
            continue
        rows.append(row)
    report.loaded["stock_movement"] = len(rows)

    if not dry_run:
        db.execute(
            text("delete from stock_movement where source = 'import' and id <> all(cast(:kept as text[]))"),
            {"kept": sorted(kept)},
        )
        if rows:
            cols = [c for c, _ in MOVEMENT.columns]
            db.execute(
                text(f"insert into stock_movement ({', '.join(cols)}) values ({', '.join(':' + c for c in cols)})"),  # noqa: S608
                rows,
            )
        linked_holds = _import_held(db, dataset, items, locations, report, kept)
        lots = _import_lots(db, dataset, items, locations, report, kept, linked_holds)
        audit.record(
            db,
            actor,
            "stock.import",
            "dataset",
            dataset.name,
            after={
                "rows_loaded": len(rows),
                "held_lots": report.loaded.get("stock_held", 0),
                "batches": lots,
                "rejected": len(report.rejected),
            },
        )
        db.commit()
    report.seconds = round(time.monotonic() - started, 2)
    return report


def _used_import_ids(db: Session) -> set[str]:
    """Imported origins with downstream platform records are not replaceable history."""
    rows = db.execute(
        text(
            "select m.id from stock_movement m left join stock_lot l on l.id = m.lot_id "
            "left join stock_opening o on o.item_code = m.item_code and o.location_code = m.location_code "
            "where m.source = 'import' and ("
            "  l.certificate_document_id is not null or "
            "  exists (select 1 from stock_lot child where child.source_lot_id = l.id) or "
            "  exists (select 1 from stock_movement p where p.lot_id = l.id and p.source = 'platform') or "
            # With no batch allocations, any usable history since the opening may have supplied the transfer.
            "  (m.lot_id is null and m.quality = 'usable' and (o.as_of is null or m.date >= o.as_of) and exists "
            "    (select 1 from stock_movement p where p.item_code = m.item_code and p.location_code = m.location_code "
            "     and p.source = 'platform' and p.type = 'transfer_out' and p.lot_id is null)) or "
            "  exists (select 1 from stock_hold h where h.source = 'import' "
            "    and m.id = case when m.lot_id is null then h.import_id else h.import_id || '-R' end "
            "    and (h.closed_at is not null or h.left_qty < h.qty or "
            "      exists (select 1 from stock_hold child where child.parent_id = h.id))))"
        )
    )
    return {str(row[0]) for row in rows}


def _kept_history(table: str, line: int, movement: str, kept: set[str], report: ImportReport) -> bool:
    if movement not in kept:
        return False
    report.warnings.append(Problem(table, line, f"{movement}: kept the original history used by the platform"))
    return True


HELD = Table(
    "stock_held",
    "stock_held",
    (
        ("id", "text"),
        ("item_code", "text"),
        ("location_code", "text"),
        ("date", "date"),
        ("quality", "text"),
        ("qty", "numeric(18,4)"),
        ("reason", "text"),
        ("reference", "text"),
        ("lot_id", "text"),
    ),
    ("id",),
    (("item_code", "item", "code"), ("location_code", "location", "code")),
)

LOTS = Table(
    "stock_lots",
    "stock_lots",
    (
        ("id", "text"),
        ("item_code", "text"),
        ("location_code", "text"),
        ("batch_no", "text"),
        ("mfg_date", "date"),
        ("expiry_date", "date"),
        ("qty", "numeric(18,4)"),
        ("state", "text"),
    ),
    ("id",),
    (("item_code", "item", "code"), ("location_code", "location", "code")),
)


def _insert_import_hold(db: Session, row: dict[str, Any]) -> None:
    db.execute(
        text(
            "insert into stock_hold (item_code, location_code, quality, qty, left_qty, reason, reference, "
            "source, import_id, held_by, held_at) values (:item_code, :location_code, :quality, :qty, :qty, "
            ":reason, :reference, 'import', :id, 'import', cast(:date as date))"
        ),
        row,
    )


def _import_held(
    db: Session, dataset: Path, items: set[str], locations: set[str], report: ImportReport, kept_movements: set[str]
) -> dict[str, tuple[int, dict[str, Any]]]:
    """Import standalone holds and pass the holds that describe an existing lot to the lot importer."""
    path = dataset / "history" / "stock_held.csv"
    if not path.exists():
        return {}
    db.execute(
        text(
            "delete from stock_hold h where h.source = 'import' and h.closed_at is null and h.left_qty = h.qty "
            "and not exists (select 1 from stock_hold c where c.parent_id = h.id) "
            "and h.import_id <> all(cast(:kept as text[])) "
            "and (h.import_id || '-R') <> all(cast(:kept as text[]))"
        ),
        {"kept": sorted(kept_movements)},
    )
    kept = {r[0] for r in db.execute(text("select import_id from stock_hold where source = 'import'"))}
    loaded = 0
    linked: dict[str, tuple[int, dict[str, Any]]] = {}
    for line, row in read_table(path, HELD, report, optional=frozenset({"lot_id"})):
        reason = None
        if not row["id"] or row["quality"] not in ("quarantine", "blocked"):
            reason = "id is needed and quality must be quarantine or blocked"
        elif row["qty"] is None or row["qty"] <= 0 or not row["reason"]:
            reason = "qty must be more than zero and a reason is needed"
        elif row["item_code"] not in items or row["location_code"] not in locations:
            reason = f"{row['item_code']} at {row['location_code']} is not a known item and place"
        elif row.get("lot_id") in linked:
            reason = f"{row['lot_id']} already has a held row"
        if reason:
            report.rejected.append(Problem("stock_held", line, reason))
            continue
        if _kept_history("stock_held", line, row["id"], kept_movements, report):
            continue
        if lot_id := row.get("lot_id"):
            linked[lot_id] = (line, row)
            continue
        db.execute(
            text(
                "insert into stock_movement (id, item_code, location_code, date, type, qty, ref_doc, source, quality) "
                "values (:id, :i, :l, :d, 'receipt', :q, :r, 'import', :k)"
            ),
            {"id": row["id"], "i": row["item_code"], "l": row["location_code"], "d": row["date"], "q": row["qty"],
             "r": row["reference"], "k": row["quality"]},
        )  # fmt: skip
        if row["id"] not in kept:
            _insert_import_hold(db, row)
        loaded += 1
    report.loaded["stock_held"] = loaded
    return linked


LOT_STATE = {"released": "usable", "quarantine": "quarantine", "blocked": "blocked"}
# the lot's own status: a blocked lot was never released, so it stays received and its stock is held as blocked
LOT_STATUS = {"released": "released", "quarantine": "quarantine", "blocked": "received"}


def _import_lots(
    db: Session,
    dataset: Path,
    items: set[str],
    locations: set[str],
    report: ImportReport,
    kept_movements: set[str],
    linked_holds: dict[str, tuple[int, dict[str, Any]]],
) -> int:
    """Import one receipt movement per batch. A linked held row supplies the details of the batch's quality hold.
    A batch the platform has already used is left alone: only the import's own batches are loaded again."""
    db.execute(
        text(
            "delete from stock_lot l where l.gr_no is null and l.source_lot_id is null "
            "and l.certificate_document_id is null "
            "and not exists (select 1 from stock_lot child where child.source_lot_id = l.id) "
            "and not exists (select 1 from stock_movement m where m.lot_id = l.id)"
        )
    )
    path = dataset / "history" / "stock_lots.csv"
    rows = read_table(path, LOTS, report) if path.exists() else []
    kept = {r[0] for r in db.execute(text("select import_id from stock_hold where source = 'import'"))}
    loaded = 0
    for line, row in rows:
        reason = None
        if not row["id"] or not row["batch_no"]:
            reason = "id and batch_no are needed"
        elif row["state"] not in LOT_STATE:
            reason = "state must be released, quarantine or blocked"
        elif row["qty"] is None or row["qty"] <= 0:
            reason = "qty must be more than zero"
        elif row["mfg_date"] and row["expiry_date"] and row["expiry_date"] < row["mfg_date"]:
            reason = "the expiry date is before the manufacturing date"
        elif row["item_code"] not in items or row["location_code"] not in locations:
            reason = f"{row['item_code']} at {row['location_code']} is not a known item and place"
        if reason:
            report.rejected.append(Problem("stock_lots", line, reason))
            continue
        linked = linked_holds.pop(row["id"], None)
        hold = None
        if linked:
            held_line, hold = linked
            if (
                any(hold[key] != row[key] for key in ("item_code", "location_code", "qty"))
                or hold["quality"] != LOT_STATE[row["state"]]
            ):
                report.rejected.append(
                    Problem("stock_held", held_line, f"{row['id']}: item, place, quantity or quality differs")
                )
                hold = None
        hold_id = hold["id"] if hold else row["id"]
        # Re-imports use the hold's import ID to keep the original movement after a quality decision.
        movement_id = f"{hold_id}-R"
        if _kept_history("stock_lots", line, movement_id, kept_movements, report) or (
            hold and _kept_history("stock_lots", line, f"{row['id']}-R", kept_movements, report)
        ):
            continue
        lot_id = db.execute(
            text(
                "insert into stock_lot (item_code, location_code, batch_no, mfg_date, expiry_date, status, released_by, "
                "released_at) values (:i, :l, :b, :m, :e, :s, :by, case when :s = 'released' then now() end) returning id"
            ),
            {
                "i": row["item_code"],
                "l": row["location_code"],
                "b": row["batch_no"],
                "m": row["mfg_date"],
                "e": row["expiry_date"],
                "s": LOT_STATUS[row["state"]],
                "by": "import" if row["state"] == "released" else None,
            },
        ).scalar_one()
        db.execute(
            text(
                "insert into stock_movement (id, item_code, location_code, date, type, qty, ref_doc, source, quality, "
                "lot_id) values (:id, :i, :l, cast(:d as date), 'receipt', :q, :r, 'import', :k, :lot)"
            ),
            {
                "id": movement_id,
                "i": row["item_code"],
                "l": row["location_code"],
                "d": hold["date"] if hold else row["expiry_date"] or row["mfg_date"] or "2026-10-31",
                "q": row["qty"],
                "r": row["batch_no"],
                "k": LOT_STATE[row["state"]],
                "lot": lot_id,
            },
        )
        if row["state"] != "released" and hold_id not in kept:
            _insert_import_hold(
                db,
                hold
                or {
                    **row,
                    "quality": LOT_STATE[row["state"]],
                    "reason": f"Batch {row['batch_no']} waiting for the quality decision",
                    "reference": row["batch_no"],
                    "date": row["mfg_date"] or "2026-10-31",
                },
            )
        if hold:
            report.loaded["stock_held"] += 1
        loaded += 1
    for lot, (line, _) in linked_holds.items():
        report.rejected.append(Problem("stock_held", line, f"{lot}: no valid lot in stock_lots"))
    if path.exists():
        report.loaded["stock_lots"] = loaded
    return loaded


# ---- posting from the store: issues and counts ---------------------------------------------------


class StockError(Exception):
    """The posting makes no sense (unknown item, more than is on the shelf, nothing to change)."""


def on_hand(db: Session, item: str, location: str) -> Decimal:
    """Usable stock on the ledger, before applying reservations or safety stock."""
    value = db.execute(
        text("select on_hand from stock_level where item_code = :i and location_code = :l"), {"i": item, "l": location}
    ).scalar()
    return Decimal(value) if value is not None else Decimal(0)


def _expired(db: Session, item: str, location: str, on: date) -> Decimal:
    """Usable stock of an item kept by batch whose batch has expired by `on`: it is on the shelf but no need may take
    it. None for an item not kept by batch (and no second query for those)."""
    if not batches.kept_by_batch(db, item):
        return Decimal(0)
    by_reason = rules.excluded(batches.lots_at(db, item, location), need_by=on, today=on)
    return by_reason.get(rules.EXPIRED, Decimal(0))


def last_cost(db: Session, item: str, location: str) -> Decimal | None:
    """Latest known stock unit cost at the source."""
    value = db.execute(
        text(
            "select unit_cost from stock_movement where item_code = :i and location_code = :l and unit_cost is not null "
            "order by date desc, id desc limit 1"
        ),
        {"i": item, "l": location},
    ).scalar()
    return Decimal(value) if value is not None else None


def check_place(db: Session, item: str, location: str) -> None:
    """Check a stock place exists and lock it for a movement."""
    if db.execute(text("select 1 from item where code = :c"), {"c": item}).first() is None:
        raise StockError(f"there is no item {item}")
    if (
        db.execute(text("select 1 from location where code = :c and is_stock_location"), {"c": location}).first()
        is None
    ):
        raise StockError(f"{location} is not a stock location")
    lock_place(db, item, location)


def lock_place(db: Session, item: str, location: str) -> None:
    """Serialize changes that draw on the same item and location."""
    db.execute(text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"stock:{item}:{location}"})


def post_movement(
    db: Session,
    kind: str,
    item: str,
    location: str,
    qty: Decimal,
    on: date,
    ref: str | None,
    *,
    unit_cost: Decimal | None,
    lot_id: int | None = None,
) -> str:
    """Write a single ledger movement; the calling service writes the audit event and commits."""
    movement = f"SM-{kind[:3].upper()}-{on:%Y%m%d}-{uuid.uuid4().hex}"
    db.execute(
        text(
            "insert into stock_movement (id, item_code, location_code, date, type, qty, unit_cost, ref_doc, source, "
            "lot_id) values (:id, :i, :l, :d, :t, :q, :c, :r, 'platform', :lot)"
        ),
        {
            "id": movement,
            "i": item,
            "l": location,
            "d": on,
            "t": kind,
            "q": qty,
            "c": unit_cost,
            "r": ref,
            "lot": lot_id,
        },
    )
    return movement


def reserved(db: Session, item: str, location: str) -> Decimal:
    """Stock of an item-location set aside for open material requests."""
    return Decimal(db.execute(text(_RESERVED), {"i": item, "l": location}).scalar_one())


def safety(db: Session, item: str, location: str) -> Decimal:
    """The safety stock of an item-location (none recorded is none)."""
    value = db.execute(
        text("select safety_stock from item_location where item_code = :i and location_code = :l"),
        {"i": item, "l": location},
    ).scalar()
    return Decimal(value) if value is not None else Decimal(0)


class SafetyStockError(StockError):
    """The issue would reach into the safety stock: only with the manager's override (C4)."""

    def __init__(self, message: str, available: Decimal, safety_stock: Decimal) -> None:
        super().__init__(message)
        self.available, self.safety_stock = available, safety_stock


def issue_movement(
    db: Session,
    actor: Actor,
    item: str,
    location: str,
    qty: Decimal,
    *,
    reference: str | None,
    today: date,
    keep_safety: bool = True,
    override_proposal: int | None = None,
) -> str:
    """Write an issue and its audit row in the caller's transaction (the caller commits or rolls back).

    It may not take more than is free: usable on hand less what is set aside for material requests, and (for an issue by
    hand, `keep_safety`) less the safety stock unless a manager approved using it (`override_proposal`). An issue for a
    material request releases its own reservation first, so its stock counts as free here; safety stock is not in its
    way. Held stock (quarantine, blocked) is never on hand, so never issued, and stock whose batch has expired is out too.
    An item kept by batch is taken batch by batch, earliest expiry first (FEFO), so a batch is never mixed and a need
    never gets a batch that is closer to its end than another on the shelf.
    """
    qty = Decimal(qty).quantize(rules.QTY)
    if qty <= 0:
        raise StockError("the quantity must be more than zero")
    check_place(db, item, location)
    have = on_hand(db, item, location)
    held = reserved(db, item, location)
    expired = _expired(db, item, location, today)
    if qty > have - held - expired:
        if expired and qty <= have - held:
            raise StockError(
                f"only {max(have - held - expired, Decimal(0)).normalize():f} of the "
                f"{max(have - held, Decimal(0)).normalize():f} free is good: {expired.normalize():f} expired, so "
                f"{qty.normalize():f} cannot be issued"
            )
        if held:
            raise StockError(
                f"only {max(have - held, Decimal(0)).normalize():f} is free ({held.normalize():f} of "
                f"{have.normalize():f} is set aside for material requests), so {qty.normalize():f} cannot be issued"
            )
        raise StockError(f"only {have.normalize():f} is on the shelf, so {qty.normalize():f} cannot be issued")
    keep = safety(db, item, location) if keep_safety and override_proposal is None else Decimal(0)
    if keep and qty > have - held - keep:
        free = max(have - held - keep, Decimal(0))
        raise SafetyStockError(
            f"only {free.normalize():f} is free; {keep.normalize():f} is safety stock, which needs the manager's "
            f"override, so {qty.normalize():f} cannot be issued",
            free,
            keep,
        )
    ref = (reference or "").strip() or None
    picks, short = batches.fefo_picks(db, item, location, qty, need_by=today, today=today)
    if short:
        raise StockError(
            f"{short.normalize():f} of {qty.normalize():f} has no batch that is still good at {location}: "
            f"{expired.normalize():f} expired"
        )
    movement = ""
    for pick in picks:
        movement = post_movement(
            db, "issue", item, location, pick.qty, today, ref,
            unit_cost=last_cost(db, item, location), lot_id=pick.lot_id,
        )  # fmt: skip
    from_safety = max(qty - max(have - held - safety(db, item, location), Decimal(0)), Decimal(0))
    audit.record(
        db, actor, "stock.issue", "stock", f"{item}@{location}",
        after={
            "movement": movement, "qty": str(qty), "on_hand": str(have - qty), "reference": ref,
            **({"batches": [f"{p.lot_id}:{p.qty}" for p in picks if p.lot_id] } if len(picks) > 1 else {}),
            **({"from_safety": str(from_safety), "proposal": override_proposal} if override_proposal else {}),
        },
    )  # fmt: skip
    return movement


def post_issue(
    db: Session,
    user_id: int,
    item: str,
    location: str,
    qty: Decimal,
    *,
    reference: str | None = None,
    today: date | None = None,
) -> str:
    """Take stock out for use (to a department, a machine, a job). It may not take more than is on the shelf and not set
    aside for a material request."""
    try:
        movement = issue_movement(
            db, user(user_id), item, location, qty, reference=reference, today=today or business_today()
        )
    except StockError:
        db.rollback()
        raise
    db.commit()
    from p2p.requests import autoflow  # noqa: PLC0415 - the requests build on the stock services

    autoflow.after_stock_fell(
        db, tenants.slug_of(str(db.get_bind().engine.url.database or "")), item, location, movement
    )
    return movement


def _counted(db: Session, item: str, location: str, counted: Decimal, reason: str) -> tuple[Decimal, Decimal]:
    counted = Decimal(counted)
    if not counted.is_finite():
        raise StockError("enter the counted quantity as a number")
    if counted < 0:
        raise StockError("a count cannot be below zero")
    if counted > STORAGE_MAX:
        raise StockError(f"enter a count of at most {format_qty(STORAGE_MAX)}")
    counted = counted.quantize(rules.QTY)
    if not reason or not reason.strip():
        raise StockError("say why the books are being corrected")
    check_place(db, item, location)
    return counted, on_hand(db, item, location)


def _count_movement(
    db: Session, actor: Actor, item: str, location: str, counted: Decimal, books: Decimal, today: date, reason: str,
    *, valuation: dict[str, str] | None = None,
) -> str:  # fmt: skip
    delta = rules.count_difference(counted, books)
    movement = post_movement(
        db, "adjust", item, location, delta, today, "stock count", unit_cost=last_cost(db, item, location)
    )
    audit.record(
        db, actor, "stock.adjust", "stock", f"{item}@{location}",
        before={"on_hand": str(books)},
        after={"movement": movement, "counted": str(counted), "difference": str(delta), **(valuation or {})},
        reason=reason,
    )  # fmt: skip
    return movement


def apply_count(
    db: Session, actor: Actor, item: str, location: str, counted: Decimal, reason: str,
    *, today: date | None = None, expected_books: Decimal | None = None,
) -> str | None:  # fmt: skip
    """Post an already authorised count in the caller's transaction."""
    counted, books = _counted(db, item, location, counted, reason)
    if expected_books is not None and books != expected_books:
        raise StockError("Stock moved since this count was proposed. Count the shelf again.")
    if counted == books:
        return None
    return _count_movement(db, actor, item, location, counted, books, today or business_today(), reason.strip())


@dataclass(frozen=True)
class CountDecision:
    reason: str
    movement: str | None = None
    proposal_id: int | None = None


def assess_count(
    db: Session, actor: Actor, item: str, location: str, counted: Decimal, reason: str,
    *, today: date, check_id: int | None = None, mr_no: str | None = None, mr_line_id: int | None = None,
) -> CountDecision:  # fmt: skip
    """Value the difference under the stock lock and record the decision with its reason."""
    counted, books = _counted(db, item, location, counted, reason)
    delta = rules.count_difference(counted, books)
    if not delta:
        return CountDecision("The books already match the count.")
    limit = count_auto_limit(db)
    cost = standard_prices.in_force(db, item, today)
    value = round_money(abs(delta) * cost) if cost is not None and cost > 0 else None
    valuation = {"count_auto_value": str(limit), "unit_cost": str(cost), "difference_value": str(value)}
    if value is not None and limit.is_finite() and value <= limit:
        decision = (
            f"Count difference of {format_qty(abs(delta))} at {format_inr(cost)} is {format_inr(value)}, "
            f"within the {format_inr(limit)} automatic limit."
        )
        movement = _count_movement(
            db, actor, item, location, counted, books, today,
            f"{decision} Posted automatically. {reason.strip()}", valuation=valuation,
        )  # fmt: skip
        return CountDecision(decision, movement=movement)

    proposal_id = db.execute(
        text(
            "insert into stock_count_proposal (check_id, mr_no, mr_line_id, item_code, location_code, uom, books_qty, "
            "counted_qty, difference, reason, proposed_by) values (:check, :mr, :line, :item, :place, "
            "(select base_uom from item where code = :item), :books, :counted, :delta, :reason, :actor) "
            "on conflict (item_code, location_code) where status = 'proposed' do update set check_id = excluded.check_id, "
            "mr_no = excluded.mr_no, mr_line_id = excluded.mr_line_id, books_qty = excluded.books_qty, "
            "counted_qty = excluded.counted_qty, difference = excluded.difference, reason = excluded.reason, "
            "proposed_by = excluded.proposed_by, proposed_at = now() returning id"
        ),
        {
            "check": check_id, "mr": mr_no, "line": mr_line_id, "item": item, "place": location,
            "books": books, "counted": counted, "delta": delta, "reason": reason.strip(), "actor": actor.identity,
        },
    ).scalar_one()  # fmt: skip
    difference = (
        f"The count difference is {format_inr(value)}, above the {format_inr(limit)} limit."
        if value is not None and limit.is_finite()
        else "A standard cost and a valid automatic limit are needed to value the count."
    )
    audit.record(
        db, actor, "stock.count_proposed", "stock", f"{item}@{location}",
        before={"books": str(books)},
        after={"counted": str(counted), "difference": str(delta), "proposal": proposal_id, **valuation},
        reason=f"{difference} A second person decides. {reason.strip()}",
    )  # fmt: skip
    return CountDecision(difference, proposal_id=int(proposal_id))


def request_count(
    db: Session, user_id: int, item: str, location: str, counted: Decimal, reason: str, *, today: date | None = None
) -> CountDecision:
    """Record a store count and commit its movement or second-person proposal."""
    result = assess_count(db, user(user_id), item, location, counted, reason, today=today or business_today())
    db.commit()
    return result


def post_count(
    db: Session, user_id: int, item: str, location: str, counted: Decimal, reason: str, *, today: date | None = None
) -> str | None:
    """Post an authorised count and commit its movement."""
    movement = apply_count(db, user(user_id), item, location, counted, reason, today=today)
    if movement is None:
        db.rollback()
    else:
        db.commit()
    return movement
