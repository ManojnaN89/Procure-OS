"""Post one completed move between two of the company's stock locations."""

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import stock as rules
from p2p.formulas.calendar import business_today
from p2p.formulas.material import free_stock
from p2p.formulas.money import format_qty
from p2p.platform import audit, permissions
from p2p.platform.sod import user
from p2p.receiving import batches, stock
from p2p.requests import reservation

ACTION = "stock.issue"
ZERO = Decimal(0)


def allowed_locations(db: Session, user_id: int, locations: list[str]) -> list[str]:
    """The same store authority as an issue, but required at both ends of the move."""
    if not permissions.can_anywhere(db, user_id, ACTION) or reservation.mode(db) != "platform":
        return []
    return [location for location in locations if permissions.can(db, user_id, ACTION, location=location)]


def post(
    db: Session,
    user_id: int,
    item: str,
    source: str,
    destination: str,
    qty: Decimal,
    *,
    today: date | None = None,
) -> dict[str, Any]:
    """Commit equal out/in movements, their lot lineage and one audit event, or none of them."""
    on = today or business_today()
    try:
        result = _move(db, user_id, item, source, destination, qty, on)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


def _move(
    db: Session, user_id: int, item: str, source: str, destination: str, qty: Decimal, on: date
) -> dict[str, Any]:
    if not qty.is_finite() or not ZERO < qty < Decimal("100000000000000") or qty != qty.quantize(rules.QTY):
        raise stock.StockError("enter a positive stock quantity with up to four decimal places")
    if not source or not destination or source == destination:
        raise stock.StockError("choose two different stock locations")
    for location in (source, destination):
        permissions.need(db, user_id, ACTION, location=location)
    if reservation.mode(db) != "platform":
        raise stock.StockError("the ERP owns this stock; post the transfer there")
    item_row = (
        db.execute(text("select stocked, serialised, batch_controlled from item where code = :i"), {"i": item})
        .mappings()
        .first()
    )
    if not item_row or not item_row["stocked"]:
        raise stock.StockError(f"{item or 'the item'} is not a stocked item")
    if item_row["serialised"]:
        raise stock.StockError("serialised stock cannot be transferred here")
    for location in sorted((source, destination)):
        stock.check_place(db, item, location)
    if db.execute(
        text("select 1 from stock_opening where item_code = :i and location_code in (:s, :d) and as_of > :on"),
        {"i": item, "s": source, "d": destination, "on": on},
    ).first():
        raise stock.StockError("the transfer date is before an opening stock date")

    picks, lot_rows = _select(db, item, source, qty, on, item_row["batch_controlled"])
    ref = f"TRF-{on:%Y%m%d}-{uuid.uuid4().hex}"
    posted = [
        _post_pair(db, item, source, destination, pick, on, ref, lot_rows.get(pick.lot_id or 0)) for pick in picks
    ]
    result = {"reference": ref, "date": on.isoformat(), "item_code": item, "source": source,
              "destination": destination, "qty": format_qty(qty), "lines": posted}  # fmt: skip
    audit.record(db, user(user_id), "stock.transfer", "stock_transfer", ref, after=result)
    return result


def _select(
    db: Session, item: str, place: str, qty: Decimal, on: date, batch_controlled: bool
) -> tuple[list[rules.Pick], dict[int, dict[str, Any]]]:
    have = stock.on_hand(db, item, place)
    held, safety = stock.reserved(db, item, place), stock.safety(db, item, place)
    rows = {b["lot_id"]: b for b in batches.lots(db, item=item, location=place, open_only=True)}
    certified = batches.certificate_required(db, item)
    if batch_controlled or rows or certified:
        if db.execute(
            text(
                "select 1 from stock_hold h left join stock_hold parent on parent.id = h.parent_id "
                "where h.item_code = :i and h.location_code = :p and h.closed_at is null and h.left_qty > 0 "
                "and (h.source = 'manual' or parent.source = 'manual' or not exists "
                "(select 1 from stock_lot l where l.gr_no = h.gr_no and l.gr_line_no = h.gr_line_no))"
            ),
            {"i": item, "p": place},
        ).first():
            raise stock.StockError("a quality hold does not identify its batch; resolve the hold before transferring")
        if batches.unbatched(db, item, place) < ZERO:
            raise stock.StockError("the batch balances do not match usable stock; check counts and quality holds first")
        eligible = [
            rules.Lot(lot_id, row["on_hand"], row["expiry_date"], row["created_at"].date())
            for lot_id, row in rows.items()
            if row["status"] in ("received", "released")
            and (row["mfg_date"] is None or row["mfg_date"] <= on)
            and (
                not certified
                or (row["status"] == "released" and row["certificate_document_id"] and row["certificate_verified_at"])
            )
        ]
        fitting = sum((lot.qty for lot in eligible if rules.lot_fit(lot, need_by=on, today=on) is None), ZERO)
        free = max(free_stock(min(have, fitting), held, safety), ZERO)
        picks, _ = rules.fefo(eligible, min(qty, free), need_by=on, today=on)
    else:
        free = max(free_stock(have, held, safety), ZERO)
        picks = [rules.Pick(None, qty)]
    if qty > free:
        raise stock.StockError(
            f"only {format_qty(free)} can be transferred from {place}; stock that is reserved, safety stock, "
            "held, expired or missing required batch or certificate details cannot be transferred"
        )
    return picks, rows


def _post_pair(
    db: Session, item: str, source: str, destination: str, pick: rules.Pick, on: date, ref: str,
    lot: dict[str, Any] | None,
) -> dict[str, Any]:  # fmt: skip
    destination_lot = None
    if pick.lot_id is not None:
        destination_lot = db.execute(
            text(
                "insert into stock_lot (item_code, location_code, batch_no, mfg_date, expiry_date, status, "
                "released_by, released_at, certificate_no, certificate_document_id, certificate_verified_by, "
                "certificate_verified_at, created_at, source_lot_id) "
                "select item_code, :destination, batch_no, mfg_date, expiry_date, status, released_by, released_at, "
                "certificate_no, certificate_document_id, certificate_verified_by, certificate_verified_at, created_at, id "
                "from stock_lot where id = :lot returning id"
            ),
            {"destination": destination, "lot": pick.lot_id},
        ).scalar_one()
    cost = batches.inbound_cost(db, pick.lot_id) if pick.lot_id is not None else stock.last_cost(db, item, source)
    out = stock.post_movement(db, "transfer_out", item, source, pick.qty, on, ref, unit_cost=cost, lot_id=pick.lot_id)
    into = stock.post_movement(db, "transfer_in", item, destination, pick.qty, on, ref, unit_cost=cost,
                               lot_id=destination_lot)  # fmt: skip
    details = {}
    if lot:
        details = {
            "batch_no": lot["batch_no"],
            "mfg_date": lot["mfg_date"].isoformat() if lot["mfg_date"] else None,
            "expiry_date": lot["expiry_date"].isoformat() if lot["expiry_date"] else None,
            "certificate_no": lot["certificate_no"],
            "certificate_document_id": lot["certificate_document_id"],
            "certificate_verified_by": lot["certificate_verified_by"],
            "certificate_verified_at": lot["certificate_verified_at"].isoformat()
            if lot["certificate_verified_at"]
            else None,
        }
    return {"out_movement": out, "in_movement": into, "source_lot_id": pick.lot_id,
            "destination_lot_id": destination_lot, "qty": format_qty(pick.qty), **details}  # fmt: skip
