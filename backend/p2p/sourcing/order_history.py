"""The purchase orders of the old system, kept as history (block 5): what was ordered of each item for each place, and
when, at what unit price. A period RFQ's suggested quantity counts the orders of the 12 months before the month it is made (spec 5.2); a
company that starts on the platform has made none of them here, so the old system's are loaded with its stock history
(`history/po.csv` and `history/po_line.csv` of a dataset). Only orders that count are kept: not draft, submitted or
cancelled, lines not cancelled. Besides the period quantities and the negotiation brief's last price paid
(sourcing/price_history.py), the buying route reads them as a purchase of the item: the last supplier, the days since,
the price and the delivery record (sourcing/route.py), so a company with history gets safe reorders from day one. No
budget, estimate or contract use comes from this table.
"""

import csv
from datetime import date
from decimal import Decimal
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import audit
from p2p.platform.sod import Actor

NOT_COUNTED = ("draft", "submitted", "cancelled")

# The history fills a gap only: it counts for an item the platform has never bought itself. `h` is the history row; the
# parameters are `:tz` and `:d` (the platform's order lines on or before that day).
NO_OWN_PURCHASE = (
    "not exists (select 1 from po_line l2 join po p2 on p2.no = l2.po_no where l2.item_code = h.item_code "
    "and p2.status not in ('draft', 'submitted', 'cancelled') and l2.status <> 'cancelled' "
    "and (p2.created_at at time zone :tz)::date <= :d)"
)


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _first_receipts(folder: Path) -> dict[tuple[str, int], date]:
    """The day each order line's goods first came in, from the old system's receipts (none when it kept none)."""
    heads, lines = folder / "goods_receipt.csv", folder / "gr_line.csv"
    if not heads.is_file() or not lines.is_file():
        return {}
    came = {r["no"]: date.fromisoformat(r["gate_entry_at"][:10]) for r in _rows(heads) if r["gate_entry_at"]}
    found: dict[tuple[str, int], date] = {}
    for r in _rows(lines):
        on = came.get(r["gr_no"])
        key = (r["po_no"], int(r["po_line_no"]))
        if on is not None and (key not in found or on < found[key]):
            found[key] = on
    return found


def import_orders(db: Session, dataset: Path, *, actor: Actor = audit.SYSTEM) -> int:
    """Replace the loaded order history with the dataset's. Returns how many order lines were kept. Does not commit."""
    folder = dataset / "history"
    if not (folder / "po.csv").is_file() or not (folder / "po_line.csv").is_file():
        return 0
    orders = {r["no"]: r for r in _rows(folder / "po.csv") if r["status"] not in NOT_COUNTED}
    items = {str(r[0]) for r in db.execute(text("select code from item"))}
    first_receipt = _first_receipts(folder)
    kept = []
    for r in _rows(folder / "po_line.csv"):
        po = orders.get(r["po_no"])
        if po is None or r["status"] == "cancelled" or r["item_code"] not in items:
            continue
        kept.append(
            {
                "po": r["po_no"], "line": int(r["line_no"]), "item": r["item_code"], "loc": po["ship_to_location"],
                "on": date.fromisoformat(po["created_at"][:10]), "qty": Decimal(r["qty"]), "uom": r["uom"] or None,
                "price": Decimal(r["unit_price"]) if r.get("unit_price") else None,
                "sup": po.get("supplier_code") or None,
                "promised": date.fromisoformat(r["promised_date"]) if r.get("promised_date") else None,
                "came": first_receipt.get((r["po_no"], int(r["line_no"]))),
            }
        )  # fmt: skip
    db.execute(text("delete from order_history"))
    if kept:
        db.execute(
            text(
                "insert into order_history (po_no, line_no, item_code, location_code, ordered_on, qty, uom, unit_price, "
                "supplier_code, promised_date, received_on) "
                "values (:po, :line, :item, :loc, :on, :qty, :uom, :price, :sup, :promised, :came)"
            ),
            kept,
        )
    audit.record(db, actor, "order_history.import", "order_history", str(dataset.name), after={"lines": len(kept)})
    return len(kept)


def deliveries(db: Session, start: date, end: date, tz: str) -> dict[str, tuple[int, int]]:
    """Each supplier's judged deliveries and those on time among the old orders whose goods came in from `start` to
    `end` (a line is judged when it has both a promised date and a day it came), for the items the platform has not
    bought itself."""
    return {
        str(code): (int(judged), int(on_time))
        for code, judged, on_time in db.execute(
            text(
                "select supplier_code, count(*), count(*) filter (where received_on <= promised_date) "  # noqa: S608
                "from order_history h where supplier_code is not null and promised_date is not null "
                f"and received_on between :f and :d and {NO_OWN_PURCHASE} group by supplier_code"
            ),
            {"f": start, "d": end, "tz": tz},
        )
    }
