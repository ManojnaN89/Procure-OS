"""Stock held by batch (lot): the batch a receipt line made, its dates, which batch a need may take, and the release of
a batch into usable stock.

An item is kept by batch when `item.batch_controlled` says so (a per-item flag: the same machinery serves castings with a
heat number and a filling run with a best-before date). Every receipt of it then names the batch, the manufacturing date
and the expiry date, and the units of that receipt line are one `stock_lot`; the movements of the line carry the lot, so
what is left of a batch is the sum of its movements (`stock_batch_level`).

**FEFO.** A need is covered by the batch that expires first, then by the one that arrived first (`formulas.stock.fefo`).
A batch whose expiry has passed is out of everything, and a batch that expires before the day a need falls due cannot
serve that need: it is not set aside for it (`Shelf`) and the store check says so on the line (`exclusions`). Stock that
no batch accounts for (an opening balance, a count, a hold taken by hand) stays in the item's total; `fefo_picks` settles
that part first when it is negative, so the batches and the shelf never drift apart.

**Quality release.** Goods that need inspection wait in quarantine (block 9). The inspection decides them, and the batch
is released by the person who inspected it, never by the person who received the goods. A category that requires a
certificate (`item_category.certificate_required`) is released only once a second person has verified the certificate on
file; the certificate is a stored document (`platform/files.py`), never a new document store.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import stock as rules
from p2p.formulas.money import format_qty
from p2p.platform import audit
from p2p.platform.sod import user

ZERO = Decimal(0)


class BatchError(Exception):
    """The batch cannot be made, released or certified as asked. `status` is the HTTP answer (404, 409, 422)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _who(db: Session, user_id: int) -> str:
    """The person's organisation code, or `user:<id>` for a login with no place in the organisation."""
    from p2p.approvals.workflow import org_code_of  # noqa: PLC0415 - the approvals chain owns the lookup

    return org_code_of(db, user_id) or f"user:{user_id}"


# ---- the flag and the batch ----------------------------------------------------------------------


def kept_by_batch(db: Session, item_code: str | None) -> bool:
    """Whether this item's stock is held by batch (the per-item flag)."""
    if not item_code:
        return False
    value = db.execute(text("select batch_controlled from item where code = :c"), {"c": item_code}).scalar()
    return bool(value)


def certificate_required(db: Session, item_code: str | None) -> bool:
    """Whether this item's category arrives with a certificate that must be verified before a batch is released."""
    if not item_code:
        return False
    value = db.execute(
        text(
            "select coalesce(c.certificate_required, false) from item i "
            "left join item_category c on c.code = i.category_code where i.code = :c"
        ),
        {"c": item_code},
    ).scalar()
    return bool(value)


def open_lot(
    db: Session,
    *,
    gr_no: str,
    line_no: int,
    item: str,
    location: str,
    batch_no: str,
    mfg_date: date | None,
    expiry_date: date | None,
    waiting: bool,
) -> int:
    """The batch of one receipt line: waiting for its inspection, or usable at once. The caller commits."""
    return int(
        db.execute(
            text(
                "insert into stock_lot (item_code, location_code, batch_no, mfg_date, expiry_date, gr_no, gr_line_no, "
                "status) values (:i, :l, :b, :m, :e, :g, :n, :s) returning id"
            ),
            {
                "i": item,
                "l": location,
                "b": batch_no,
                "m": mfg_date,
                "e": expiry_date,
                "g": gr_no,
                "n": line_no,
                "s": "quarantine" if waiting else "received",
            },
        ).scalar_one()
    )


def lot_of(db: Session, gr_no: str | None, line_no: int | None) -> dict[str, Any] | None:
    """The batch a receipt line made, if it made one."""
    if not gr_no or line_no is None:
        return None
    row = (
        db.execute(text("select * from stock_lot where gr_no = :g and gr_line_no = :l"), {"g": gr_no, "l": line_no})
        .mappings()
        .first()
    )
    return dict(row) if row else None


def lots(
    db: Session, *, item: str | None = None, location: str | None = None, open_only: bool = False
) -> list[dict[str, Any]]:
    """The batches at these places, the one that expires first first, with what is left of each."""
    rows = db.execute(
        text(
            "select b.*, i.name as item_name, i.base_uom as uom, lot.source_lot_id, "
            "src.location_code as source_location, "
            "(select ref_doc from stock_movement where lot_id = b.lot_id and type = 'transfer_in' "
            " and source = 'platform' order by date, id limit 1) as transfer_reference, "
            "(select coalesce(s.trade_name, s.legal_name) from goods_receipt g join po on po.no = g.po_no "
            " join supplier s on s.code = po.supplier_code where g.no = b.gr_no) as supplier "
            "from stock_batch_level b join item i on i.code = b.item_code "
            "join stock_lot lot on lot.id = b.lot_id left join stock_lot src on src.id = lot.source_lot_id "
            "where (cast(:i as text) is null or b.item_code = :i) and (cast(:l as text) is null or b.location_code = :l) "
            "order by b.expiry_date nulls last, b.created_at, b.lot_id"
        ),
        {"i": item, "l": location},
    ).mappings()
    out = [dict(r) for r in rows]
    return [r for r in out if not open_only or Decimal(r["on_hand"]) > 0]


# ---- FEFO: which batch a need takes ---------------------------------------------------------------


def lots_at(db: Session, item: str, location: str) -> list[rules.Lot]:
    """What is left of each batch of this item at this place."""
    rows = db.execute(
        text(
            "select lot_id, on_hand, expiry_date, created_at from stock_batch_level "
            "where item_code = :i and location_code = :l and on_hand > 0"
        ),
        {"i": item, "l": location},
    )
    return [rules.Lot(int(r[0]), Decimal(r[1]), r[2], r[3].date()) for r in rows]


def inbound_cost(db: Session, lot_id: int) -> Decimal | None:
    """What the lot came in at, never the warehouse cost carried by a later issue."""
    cost = db.execute(
        text(
            "select unit_cost from stock_movement where lot_id = :lot and qty > 0 and quality = 'usable' "
            "and unit_cost is not null and type in ('receipt', 'transfer_in', 'requalify') "
            "order by case when type = 'requalify' then 1 else 0 end, date, id limit 1"
        ),
        {"lot": lot_id},
    ).scalar()
    return Decimal(cost) if cost is not None else None


def unbatched(db: Session, item: str, location: str) -> Decimal:
    """Stock the batches do not account for: the opening balance, a count, a hold or a scrap taken by hand. Negative
    when more was taken out without a batch than came in that way."""
    on_hand = db.execute(
        text("select on_hand from stock_level where item_code = :i and location_code = :l"), {"i": item, "l": location}
    ).scalar()
    in_lots = db.execute(
        text("select coalesce(sum(on_hand), 0) from stock_batch_level where item_code = :i and location_code = :l"),
        {"i": item, "l": location},
    ).scalar_one()
    return (Decimal(on_hand) if on_hand is not None else ZERO) - Decimal(in_lots or 0)


def fefo_picks(
    db: Session, item: str, location: str, qty: Decimal, *, need_by: date, today: date
) -> tuple[list[rules.Pick], Decimal]:
    """The batches an issue of `qty` takes, earliest expiry first, and what they cannot cover. Stock no batch accounts
    for is settled first when it is negative (a hold by hand took usable stock out without naming a lot), and used last
    when positive, because it never expires."""
    spare = unbatched(db, item, location)
    left, picks = Decimal(qty), []
    if spare < 0:
        take = min(left, -spare)
        if take > 0:
            picks.append(rules.Pick(None, take))
            left -= take
    if left > 0:
        got, left = rules.fefo(lots_at(db, item, location), left, need_by=need_by, today=today)
        picks += got
    if left > 0 and spare > 0:
        take = min(left, spare)
        picks.append(rules.Pick(None, take))
        left -= take
    return picks, left


def exclusions(db: Session, item: str, location: str, *, need_by: date, today: date) -> tuple[Decimal, str | None]:
    """What usable stock here cannot serve a need on `need_by` (expired batches, batches that expire before it), and a
    sentence for the line the storekeeper reads."""
    by_reason = rules.excluded(lots_at(db, item, location), need_by=need_by, today=today)
    if not by_reason:
        return ZERO, None
    total = sum(by_reason.values(), ZERO)
    words = ", ".join(f"{format_qty(q)} {rules.REASON[why]}" for why, q in sorted(by_reason.items()))
    return total, words


@dataclass
class Shelf:
    """How much of a place's stock still lasts to a need date: the batches that fit, less what the material requests of
    this place already have set aside and what the lines of this run took before it (the earliest need takes the earliest
    expiry, `formulas.stock.fefo`).

    A reservation is kept as a quantity on the material request line, never against a batch, so what is already set aside
    is taken off the fitting stock as a whole. The shelf therefore errs on the safe side: a line can stay short while a
    batch that would fit it is still on the shelf, when an earlier reservation of another batch was counted against it.
    The other way round would promise a batch that expires before the need.
    """

    lots: list[rules.Lot]
    spare: Decimal  # stock no batch accounts for: it never expires
    reserved: Decimal  # set aside for the open material requests of this place before this run
    today: date
    taken: Decimal = field(default=ZERO)

    @classmethod
    def for_place(cls, db: Session, item: str, location: str, today: date) -> "Shelf | None":
        """The shelf of a place, or None when the item is not kept by batch (nothing to weigh)."""
        if not kept_by_batch(db, item):
            return None
        already = db.execute(
            text(
                "select coalesce(sum(reserved_qty), 0) from material_request_line "
                "where status = 'open' and item_code = :i and location_code = :l"
            ),
            {"i": item, "l": location},
        ).scalar_one()
        return cls(lots_at(db, item, location), max(unbatched(db, item, location), ZERO), Decimal(already), today)

    def fit(self, need_by: date | None, take: Decimal, over: Decimal) -> tuple[Decimal, Decimal]:
        """Trim what a line would take to what still lasts to its need date. Returns the take and the part a request
        line pays for, which is never negative and never past the shelf."""
        need = max(need_by or self.today, self.today)
        fitting = sum(
            (lot.qty for lot in self.lots if rules.lot_fit(lot, need_by=need, today=self.today) is None), ZERO
        )
        room = max(fitting + self.spare - self.reserved - self.taken, ZERO)
        if take + over > room:
            over = min(over, room)
            take = min(take, room - over)
        self.taken += take + over
        return take, over


# ---- quality release and the certificate ---------------------------------------------------------


def release(
    db: Session,
    user_id: int,
    lot_id: int,
    *,
    receiver: str | None,
    certificate_required: bool,
    today: date,
) -> None:
    """The inspection releases the batch into usable stock, by the person who inspected it and never the one who
    received the goods, and only with the certificate a category requires verified. The caller commits."""
    row = db.execute(text("select * from stock_lot where id = :i for update"), {"i": lot_id}).mappings().first()
    if row is None:
        raise BatchError(404, f"there is no batch {lot_id}")
    batch = dict(row)
    by = _who(db, user_id)
    if batch["status"] == "released":
        return
    if receiver and by == receiver:
        raise BatchError(409, "segregation of duties: the person who received the goods cannot release the batch")
    if certificate_required and batch["certificate_verified_at"] is None:
        raise BatchError(
            409,
            f"batch {batch['batch_no']} of {batch['item_code']} is released only with its certificate verified, and none "
            f"is on file",
        )
    db.execute(
        text("update stock_lot set status = 'released', released_by = :by, released_at = now() where id = :i"),
        {"by": by, "i": lot_id},
    )
    audit.record(
        db,
        user(user_id),
        "stock.lot_release",
        "stock_lot",
        lot_id,
        after={
            "item": batch["item_code"],
            "batch": batch["batch_no"],
            "location": batch["location_code"],
            "expiry": batch["expiry_date"].isoformat() if batch["expiry_date"] else None,
            "certificate": batch["certificate_no"],
            "on": today.isoformat(),
        },
    )


def attach_certificate(db: Session, user_id: int, lot_id: int, *, document_id: int, number: str | None = None) -> None:
    """Say that a batch's certificate is the stored document `document_id` (uploaded with `/api/files`), with the number
    it carries. A new document is unverified until a second person checks it. Commits."""
    batch = _locked(db, lot_id)
    if db.execute(text("select 1 from document where id = :i"), {"i": document_id}).first() is None:
        raise BatchError(404, f"there is no file {document_id}")
    db.execute(
        text(
            "update stock_lot set certificate_no = :n, certificate_document_id = :d, "
            "certificate_verified_by = null, certificate_verified_at = null where id = :i"
        ),
        {"n": (number or "").strip() or None, "d": document_id, "i": lot_id},
    )
    audit.record(
        db,
        user(user_id),
        "stock.lot_certificate",
        "stock_lot",
        lot_id,
        after={
            "item": batch["item_code"],
            "batch": batch["batch_no"],
            "document": document_id,
            "number": number,
        },
    )
    db.commit()


def verify_certificate(db: Session, user_id: int, lot_id: int) -> None:
    """A second person checks the certificate against the original: never the person who uploaded it (the supplier
    document rule). Commits."""
    batch = _locked(db, lot_id)
    document_id = batch["certificate_document_id"]
    if not document_id:
        raise BatchError(409, f"batch {batch['batch_no']} has no certificate on file")
    uploader = db.execute(text("select uploaded_by from document where id = :i"), {"i": document_id}).scalar()
    if uploader is not None and str(uploader) == str(user_id):
        raise BatchError(409, "segregation of duties: the person who uploaded a certificate cannot verify it")
    db.execute(
        text("update stock_lot set certificate_verified_by = :by, certificate_verified_at = now() where id = :i"),
        {"by": _who(db, user_id), "i": lot_id},
    )
    audit.record(
        db,
        user(user_id),
        "stock.lot_certificate_verify",
        "stock_lot",
        lot_id,
        after={
            "item": batch["item_code"],
            "batch": batch["batch_no"],
            "document": document_id,
            "number": batch["certificate_no"],
        },
    )
    db.commit()


def _locked(db: Session, lot_id: int) -> dict[str, Any]:
    from p2p.receiving.stock import lock_place  # noqa: PLC0415 - stock uses batches

    place = db.execute(text("select item_code, location_code from stock_lot where id = :i"), {"i": lot_id}).first()
    if place is not None:
        lock_place(db, *place)
    row = db.execute(text("select * from stock_lot where id = :i for update"), {"i": lot_id}).mappings().first()
    if row is None:
        db.rollback()
        raise BatchError(404, f"there is no batch {lot_id}")
    if row["source_lot_id"] is not None:
        db.rollback()
        raise BatchError(409, "this transferred batch keeps the certificate that was on file when it moved")
    return dict(row)
