"""Quality of stock (task 4.1): usable, quarantine (waiting for a quality decision) and blocked (judged bad, waiting for
return or scrap). Held stock (quarantine and blocked) is never set aside, issued or counted: `on_hand` everywhere is
usable stock.

Stock comes into quarantine when goods that need inspection are received (they wait there for the inspection, not yet
received for the order), and when a store person holds usable stock (damage, expiry, a suspect lot). Holding stock that
is set aside gives back the reservations of the lines needed latest first, then the store check runs for that place.
A decision moves quarantine stock to usable and/or blocked, or blocked stock back to usable, always with a reason;
usable stock gained is set aside at once for the open material requests. Blocked stock leaves only by a return or
scrap (block 9). Each change is a pair of `requalify` movements (minus the old quality, plus the new one) with the same
reference: the receipt for an inspection, `HOLD-<id>` otherwise. Every posting takes the per item-location lock.
"""

import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.workflow import org_code_of
from p2p.formulas.calendar import business_today
from p2p.formulas.stock import QTY
from p2p.platform import audit
from p2p.platform.sod import user
from p2p.receiving import stock
from p2p.receiving.batches import lot_of
from p2p.requests import reservation

QUALITIES = ("quarantine", "blocked")
ZERO = Decimal(0)


class QualityError(Exception):
    """The hold or decision makes no sense: `status` is the HTTP answer (404, 409, 422)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Held:
    hold_id: int
    released: dict[str, dict[str, Decimal]] = field(default_factory=dict)
    store_check: bool = False


@dataclass
class Decided:
    hold_id: int
    left_qty: Decimal
    blocked_hold_id: int | None = None
    reservations: dict[str, dict[str, Decimal]] = field(default_factory=dict)


def _requalify(
    db: Session,
    item: str,
    location: str,
    qty: Decimal,
    frm: str,
    to: str,
    ref: str,
    on: date,
    cost: Decimal | None,
    lot_id: int | None = None,
) -> None:
    """Move `qty` from one quality to another: a pair of movements with the same reference, of the same batch when one
    is named."""
    for sign, quality in ((-1, frm), (1, to)):
        db.execute(
            text(
                "insert into stock_movement (id, item_code, location_code, date, type, qty, unit_cost, ref_doc, source, "
                "quality, lot_id) values (:id, :i, :l, :d, 'requalify', :q, :c, :r, 'platform', :k, :lot)"
            ),
            {
                "id": f"SM-RQ-{ref}-{quality[:1].upper()}-{uuid.uuid4().hex[:8]}",
                "i": item, "l": location, "d": on, "q": sign * qty, "c": cost if quality == "usable" else None,
                "r": ref, "k": quality, "lot": lot_id,
            },
        )  # fmt: skip


def _new_hold(
    db: Session, item: str, location: str, quality: str, qty: Decimal, reason: str, reference: str | None, source: str,
    by: str, *, gr: tuple[str, int] | None = None, parent: int | None = None,
) -> int:  # fmt: skip
    return int(
        db.execute(
            text(
                "insert into stock_hold (item_code, location_code, quality, qty, left_qty, reason, reference, source, "
                "gr_no, gr_line_no, parent_id, held_by) values (:i, :l, :k, :q, :q, :why, :ref, :s, :g, :gl, :p, :by) "
                "returning id"
            ),
            {
                "i": item, "l": location, "k": quality, "q": qty, "why": reason, "ref": reference, "s": source,
                "g": gr[0] if gr else None, "gl": gr[1] if gr else None, "p": parent, "by": by,
            },
        ).scalar_one()
    )  # fmt: skip


def _close(db: Session, hold_id: int, doc: str) -> None:
    """Close a hold and say what closed it: the return challan, the scrap, or the receipt it came with."""
    db.execute(
        text("update stock_hold set left_qty = 0, closed_at = now(), closed_by_doc = :d where id = :i"),
        {"d": doc, "i": hold_id},
    )


def _who(db: Session, user_id: int) -> str:
    return org_code_of(db, user_id) or f"user:{user_id}"


def hold(
    db: Session,
    tenant: str | None,
    user_id: int,
    item: str,
    location: str,
    qty: Decimal,
    quality: str,
    reason: str,
    reference: str | None = None,
    *,
    today: date | None = None,
) -> Held:
    """A store person holds usable stock as quarantine or blocked. What it takes from stock set aside is given back from
    the lines needed latest first, and the store check runs for the place. Commits."""
    today = today or business_today()
    why = (reason or "").strip()
    if quality not in QUALITIES:
        raise QualityError(422, "the quality must be quarantine or blocked")
    qty = Decimal(qty).quantize(QTY)
    if qty <= 0:
        raise QualityError(422, "the quantity must be more than zero")
    if not why:
        raise QualityError(422, "say why the stock is held")
    try:
        stock.check_place(db, item, location)
    except stock.StockError as exc:
        db.rollback()
        raise QualityError(404, str(exc)) from None
    have = stock.on_hand(db, item, location)
    if qty > have:
        db.rollback()
        raise QualityError(
            409, f"only {have.normalize():f} usable is on the shelf, so {qty.normalize():f} cannot be held"
        )
    actor = user(user_id)
    hold_id = _new_hold(
        db, item, location, quality, qty, why, (reference or "").strip() or None, "manual", _who(db, user_id)
    )
    _requalify(db, item, location, qty, "usable", quality, f"HOLD-{hold_id}", today, None)
    over = qty - (have - stock.reserved(db, item, location))
    released = (
        reservation.release_latest(
            db, actor, item, location, over, f"{format(qty.normalize(), 'f')} held as {quality}: {why}"
        )
        if over > 0
        else {}
    )
    audit.record(
        db, actor, "stock.hold", "stock_hold", hold_id,
        after={"item": item, "location": location, "qty": str(qty), "quality": quality, "reference": reference,
               "released": {mr: {i: str(q) for i, q in v.items()} for mr, v in released.items()}},
        reason=why,
    )  # fmt: skip
    db.commit()
    result = Held(hold_id, released)
    if released:
        from p2p.requests import material  # noqa: PLC0415 - the store check buys what the hold took away

        material.check_after(db, tenant, [(item, location)], why=f"hold {hold_id}")
        result.store_check = True
    return result


def _locked_hold(db: Session, hold_id: int) -> dict[str, Any]:
    row = db.execute(text("select * from stock_hold where id = :i for update"), {"i": hold_id}).mappings().first()
    if row is None:
        db.rollback()
        raise QualityError(404, f"there is no hold {hold_id}")
    return dict(row)


def _cost(db: Session, item: str, location: str, gr_no: str | None) -> Decimal | None:
    """The cost of the stock coming back to usable: its receipt's, else the item's last."""
    if gr_no:
        found = db.execute(
            text(
                "select unit_cost from stock_movement where ref_doc = :g and item_code = :i and unit_cost is not null"
            ),
            {"g": gr_no, "i": item},
        ).scalar()
        if found is not None:
            return Decimal(found)
    return stock.last_cost(db, item, location)


def _apply(
    db: Session, h: dict[str, Any], to_usable: Decimal, to_blocked: Decimal, reason: str, by: str, ref: str, on: date
) -> int | None:
    """Move what was decided out of a hold. Returns the blocked hold made from a quarantine one."""
    cost = _cost(db, h["item_code"], h["location_code"], h["gr_no"])
    if to_usable:
        _requalify(db, h["item_code"], h["location_code"], to_usable, h["quality"], "usable", ref, on, cost)
    blocked = None
    if to_blocked:
        _requalify(db, h["item_code"], h["location_code"], to_blocked, "quarantine", "blocked", ref, on, None)
        blocked = _new_hold(
            db, h["item_code"], h["location_code"], "blocked", to_blocked, reason, h["reference"], "decision", by,
            gr=(h["gr_no"], h["gr_line_no"]) if h["gr_no"] else None, parent=int(h["id"]),
        )  # fmt: skip
    left = Decimal(h["left_qty"]) - to_usable - to_blocked
    db.execute(
        text(
            "update stock_hold set left_qty = :l, closed_at = case when :l = 0 then now() else closed_at end "
            "where id = :i"
        ),
        {"l": left, "i": h["id"]},
    )
    return blocked


def decide(
    db: Session,
    tenant: str | None,
    user_id: int,
    hold_id: int,
    to_usable: Decimal,
    to_blocked: Decimal,
    reason: str,
    *,
    today: date | None = None,
) -> Decided:
    """The quality decision on a hold: quarantine to usable and/or blocked, blocked back to usable. Usable stock gained
    is set aside at once for the open material requests. Commits."""
    today = today or business_today()
    why = (reason or "").strip()
    to_usable, to_blocked = Decimal(to_usable).quantize(QTY), Decimal(to_blocked).quantize(QTY)
    h = _locked_hold(db, hold_id)
    if h["closed_at"] is not None or h["left_qty"] <= 0:
        db.rollback()
        raise QualityError(409, f"hold {hold_id} is already closed")
    if h["source"] == "receipt":
        db.rollback()
        raise QualityError(409, f"hold {hold_id} waits for the inspection of {h['gr_no']}: record it on Receiving")
    if not why:
        db.rollback()
        raise QualityError(422, "say why")
    if to_usable < 0 or to_blocked < 0 or to_usable + to_blocked == 0:
        db.rollback()
        raise QualityError(422, "say how much goes to usable or to blocked (more than zero)")
    if to_blocked and h["quality"] == "blocked":
        db.rollback()
        raise QualityError(422, "the stock is already blocked")
    if to_usable + to_blocked > h["left_qty"]:
        db.rollback()
        raise QualityError(409, f"only {Decimal(h['left_qty']).normalize():f} is left on hold {hold_id}")
    db.execute(
        text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"stock:{h['item_code']}:{h['location_code']}"}
    )
    actor = user(user_id)
    blocked = _apply(db, h, to_usable, to_blocked, why, _who(db, user_id), f"HOLD-{hold_id}", today)
    left = Decimal(h["left_qty"]) - to_usable - to_blocked
    audit.record(
        db, actor, "stock.hold_decide", "stock_hold", hold_id,
        before={"quality": h["quality"], "left_qty": str(h["left_qty"])},
        after={"to_usable": str(to_usable), "to_blocked": str(to_blocked), "left_qty": str(left),
               "blocked_hold": blocked},
        reason=why,
    )  # fmt: skip
    db.commit()
    reserved: dict[str, dict[str, Decimal]] = {}
    if to_usable:
        place = (h["item_code"], h["location_code"])
        reserved = reservation.stock_rose(db, tenant, [place], why=f"Hold {hold_id} released to usable: {why}")
    return Decided(hold_id, left, blocked, reserved)


def holds(db: Session, *, item: str | None = None, location: str | None = None) -> list[dict[str, Any]]:
    """The open holds, oldest first."""
    rows = db.execute(
        text(
            "select h.id, h.item_code, i.name as item_name, i.base_uom as uom, h.location_code, "
            "h.quality, h.qty, h.left_qty, h.reason, h.reference, h.source, h.gr_no, h.gr_line_no, h.held_by, h.held_at, "
            "g.po_no, coalesce(s.trade_name, s.legal_name) as supplier, "
            "coalesce(owner.display_name, case when h.source = 'excess' then buyer.name end) as owner "
            "from stock_hold h "
            "join item i on i.code = h.item_code "
            "left join goods_receipt g on g.no = h.gr_no left join po p on p.no = g.po_no "
            "left join supplier s on s.code = p.supplier_code "
            "left join org_user buyer on buyer.code = p.buyer and buyer.active "
            "left join task t on t.case_key = 'held_stock:' || h.id and t.status in ('open', 'overdue') "
            "left join user_profile owner on owner.user_id = t.assignee "
            "where h.closed_at is null and (cast(:i as text) is null or h.item_code = :i) "
            "and (cast(:l as text) is null or h.location_code = :l) order by h.held_at, h.id"
        ),
        {"i": item, "l": location},
    ).mappings()
    return [dict(r) for r in rows]


# ---- goods that need inspection ----------------------------------------------------------------------


def receive_into_quarantine(
    db: Session,
    gr_no: str,
    line_no: int,
    item: str,
    location: str,
    qty: Decimal,
    cost: Decimal | None,
    by: str,
    on: date,
    lot_id: int | None = None,
) -> int:
    """Goods that need inspection go into stock as quarantine at posting, waiting for the inspection. The caller commits."""
    db.execute(text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"stock:{item}:{location}"})
    db.execute(
        text(
            "insert into stock_movement (id, item_code, location_code, date, type, qty, unit_cost, ref_doc, source, "
            "quality, lot_id) values (:id, :i, :l, :d, 'receipt', :q, :c, :r, 'platform', 'quarantine', :lot)"
        ),
        {
            "id": f"SM-{gr_no}-{line_no}-Q", "i": item, "l": location, "d": on, "q": qty, "c": cost, "r": gr_no,
            "lot": lot_id,
        },
    )  # fmt: skip
    return _new_hold(
        db, item, location, "quarantine", qty, f"Waiting for the inspection of {gr_no}", gr_no, "receipt", by,
        gr=(gr_no, line_no),
    )  # fmt: skip


def inspect_hold(
    db: Session, gr_no: str, line_no: int, counted: Decimal, excess: Decimal, rejected: Decimal,
    reason: str | None, by: str, on: date, lot_id: int | None = None,
) -> tuple[int | None, int | None]:  # fmt: skip
    """The inspection decides a lot in quarantine: the counted part to usable, the excess stays in quarantine as the
    buyer's (a child hold, source `excess`), the rejected part to blocked with the reason. The caller commits. Returns
    the blocked hold and the excess hold, if any."""
    row = (
        db.execute(
            text(
                "select * from stock_hold where source = 'receipt' and gr_no = :g and gr_line_no = :l "
                "and closed_at is null for update"
            ),
            {"g": gr_no, "l": line_no},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None, None
    h = dict(row)
    db.execute(
        text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"stock:{h['item_code']}:{h['location_code']}"}
    )
    why = (reason or "").strip() or f"Rejected at the inspection of {gr_no}"
    if counted:
        _requalify(
            db,
            h["item_code"],
            h["location_code"],
            counted,
            "quarantine",
            "usable",
            gr_no,
            on,
            _cost(db, h["item_code"], h["location_code"], gr_no),
            lot_id,
        )
    blocked = None
    if rejected:
        _requalify(db, h["item_code"], h["location_code"], rejected, "quarantine", "blocked", gr_no, on, None, lot_id)
        blocked = _new_hold(
            db, h["item_code"], h["location_code"], "blocked", rejected, why, gr_no, "decision", by,
            gr=(gr_no, line_no), parent=int(h["id"]),
        )  # fmt: skip
    excess_hold = None
    if excess:
        # the units stay in quarantine: only the hold changes hands, to the buyer's excess
        excess_hold = _new_hold(
            db, h["item_code"], h["location_code"], "quarantine", excess,
            f"Above the order on {gr_no}: waiting for the buyer", gr_no, "excess", by,
            gr=(gr_no, line_no), parent=int(h["id"]),
        )  # fmt: skip
    _close(db, int(h["id"]), gr_no)
    return blocked, excess_hold


def receive_excess(
    db: Session, gr_no: str, line_no: int, item: str, location: str, qty: Decimal, cost: Decimal | None, by: str,
    on: date, lot_id: int | None = None,
) -> int:  # fmt: skip
    """Goods above the order go into stock as quarantine at posting and wait for the buyer (C3). The caller commits."""
    db.execute(text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"stock:{item}:{location}"})
    db.execute(
        text(
            "insert into stock_movement (id, item_code, location_code, date, type, qty, unit_cost, ref_doc, source, "
            "quality, lot_id) values (:id, :i, :l, :d, 'receipt', :q, :c, :r, 'platform', 'quarantine', :lot)"
        ),
        {
            "id": f"SM-{gr_no}-{line_no}-X", "i": item, "l": location, "d": on, "q": qty, "c": cost, "r": gr_no,
            "lot": lot_id,
        },
    )  # fmt: skip
    return _new_hold(
        db, item, location, "quarantine", qty, f"Above the order on {gr_no}: waiting for the buyer", gr_no, "excess",
        by, gr=(gr_no, line_no),
    )  # fmt: skip


def release_excess(db: Session, hold_id: int, by: str, on: date) -> Decimal:
    """The buyer accepted goods above the order: their hold's units go from quarantine to usable, at the receipt's cost.
    Commits nothing (the acceptance's transaction). Returns the quantity."""
    h = _locked_hold(db, hold_id)
    if h["source"] != "excess":
        db.rollback()
        raise QualityError(409, f"hold {hold_id} is not an excess hold")
    if h["closed_at"] is not None or Decimal(h["left_qty"]) <= 0:
        db.rollback()
        raise QualityError(409, f"hold {hold_id} is already closed")
    qty = Decimal(h["left_qty"])
    db.execute(
        text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"stock:{h['item_code']}:{h['location_code']}"}
    )
    cost = _cost(db, h["item_code"], h["location_code"], h["gr_no"])
    lot = lot_of(db, h["gr_no"], h["gr_line_no"])
    _requalify(
        db, h["item_code"], h["location_code"], qty, "quarantine", "usable", str(h["gr_no"] or hold_id), on, cost,
        lot["id"] if lot else None,
    )  # fmt: skip
    _close(db, hold_id, str(h["gr_no"] or hold_id))
    if h["gr_no"]:
        from p2p.receiving import autopilot_receipts

        po_no = db.execute(text("select po_no from goods_receipt where no = :no"), {"no": h["gr_no"]}).scalar_one()
        autopilot_receipts.queue(db, po_no, h["gr_no"], f"excess:{hold_id}", on=on)
    return qty


def scrap(db: Session, user_id: int, hold_id: int, qty: Decimal, reason: str, *, today: date | None = None) -> Decimal:
    """Blocked stock that cannot be returned is scrapped, with a reason (OP-12). Commits. Returns what is left on the
    hold."""
    today = today or business_today()
    why = (reason or "").strip()
    if not why:
        raise QualityError(422, "say why the stock is scrapped")
    qty = Decimal(qty).quantize(QTY)
    if qty <= 0:
        raise QualityError(422, "the quantity must be more than zero")
    h = _locked_hold(db, hold_id)
    if h["closed_at"] is not None or Decimal(h["left_qty"]) <= 0:
        db.rollback()
        raise QualityError(409, f"hold {hold_id} is already closed")
    if h["quality"] != "blocked":
        db.rollback()
        raise QualityError(409, f"hold {hold_id} is {h['quality']}: only blocked stock is scrapped")
    if qty > Decimal(h["left_qty"]):
        db.rollback()
        raise QualityError(409, f"only {Decimal(h['left_qty']).normalize():f} is left on hold {hold_id}")
    db.execute(
        text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"stock:{h['item_code']}:{h['location_code']}"}
    )
    actor = user(user_id)
    cost = _cost(db, h["item_code"], h["location_code"], h["gr_no"])
    db.execute(
        text(
            "insert into stock_movement (id, item_code, location_code, date, type, qty, unit_cost, ref_doc, source, "
            "quality) values (:id, :i, :l, :d, 'scrap', :q, :c, :ref, 'platform', 'blocked')"
        ),
        {
            "id": f"SM-SCR-{hold_id}-{uuid.uuid4().hex[:8]}", "i": h["item_code"], "l": h["location_code"],
            "d": today, "q": qty, "c": cost, "ref": f"SCRAP-{hold_id}",
        },
    )  # fmt: skip
    left = Decimal(h["left_qty"]) - qty
    if left == 0:
        _close(db, hold_id, f"SCRAP-{hold_id}")
    else:
        db.execute(text("update stock_hold set left_qty = :l where id = :i"), {"l": left, "i": hold_id})
    serials = _scrapped_serials(db, h, qty, today)
    audit.record(
        db, actor, "stock.scrap", "stock_hold", hold_id,
        before={"left_qty": str(h["left_qty"])},
        after={"qty": str(qty), "left_qty": str(left), "value": str((qty * cost).quantize(Decimal("0.01"))) if cost
               else None, "serials": serials},
        reason=why,
    )  # fmt: skip
    db.commit()
    return left


def _scrapped_serials(db: Session, h: dict[str, Any], qty: Decimal, on: date) -> list[str]:
    """The serial numbers of the units scrapped: the ones on the receipt line still received."""
    if not h["gr_no"] or not h["gr_line_no"]:
        return []
    rows = [
        r[0]
        for r in db.execute(
            text(
                "select serial from serial_number where gr_no = :g and po_line_no = :l and status = 'received' "
                "order by serial limit :n for update"
            ),
            {"g": h["gr_no"], "l": h["gr_line_no"], "n": int(qty)},
        )
    ]
    if rows:
        db.execute(
            text("update serial_number set status = 'scrapped' where serial = any(:s) and item_code = :i"),
            {"s": rows, "i": h["item_code"]},
        )
    return rows
