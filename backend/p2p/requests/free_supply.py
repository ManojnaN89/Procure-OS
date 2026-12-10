"""What counts as supply for a request line when the quantity is checked: free supply only.

A line has a need: the material requests (production orders, joiner plans) it buys for, from its links in
`material_request_buy` or the MR numbers in its request's `source_ref`. Supply tied to a different need is that need's
own and is never counted, never mentioned. What counts:

- stock on hand that is not set aside for any need (`reservation.free_by_place`), less safety stock (but not for a line of
  a net MRP requirement: the ERP already counted the stock, as in `reservation.py`);
- requests and orders tied to the same need (their part for it);
- requests and orders tied to no need (typed by a person, or a restock) only when they look like a repeat by the duplicate
  rule (`duplicates.find_duplicates`: same item, same place, need dates within the company's duplicate window). They are
  named "possible repeat".

What the request itself already put on order is its own and does not count.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import numbering
from p2p.requests import reservation

D = Decimal
LIVE_REQUEST = ("draft", "submitted", "approved", "returned")
NOT_SENT = ("draft", "submitted", "approved")
SENT = ("sent", "acknowledged", "part_received")
SAME_NEED, REPEAT = "same need", "possible repeat"

Needs = frozenset[str]
Key = tuple[str, int]  # (request no, line no)


@dataclass
class Part:
    """Part of a request line's quantity (stock unit): what it buys for one need, or (needs is None) for no need."""

    needs: Needs | None
    qty: Decimal


@dataclass
class Supply:
    kind: str  # stock, request, order
    ref: str  # the document number (stock: "stock")
    qty: Decimal  # stock unit
    why: str  # free stock, same need, possible repeat, or free
    sent: bool = False  # an order already sent to the supplier


def _mr_refs(source_ref: str | None, prefix: str | None) -> Needs | None:
    """The material requests in a request's source reference (MR-... numbers, comma-separated), if that is all it holds."""
    refs = {r.strip() for r in (source_ref or "").split(",") if r.strip()}
    return frozenset(refs) if refs and prefix and all(r.startswith(f"{prefix}-") for r in refs) else None


def close(a: date | None, b: date | None, window: int) -> bool:
    """Whether two need dates are within the duplicate window (a missing date is close to anything)."""
    return a is None or b is None or abs((a - b).days) <= window


def parts_of(db: Session, keys: list[Key]) -> dict[Key, list[Part]]:
    """What each request line buys, by need. A line with nothing linked is all one part (of its source reference's needs,
    or of no need)."""
    prefix = numbering.prefix(db, "material_request")
    lines = db.execute(
        text(
            "select rl.request_no, rl.line_no, coalesce(rl.base_qty, rl.qty) as qty, r.source_ref from request_line rl "
            "join request r on r.no = rl.request_no where rl.request_no = any(:r)"
        ),
        {"r": sorted({k[0] for k in keys})},
    ).mappings()
    linked: dict[Key, list[tuple[str, Decimal]]] = {}
    for no, line_no, mr_no, qty in db.execute(
        text(
            "select b.request_no, b.request_line_no, m.mr_no, sum(b.qty) from material_request_buy b "
            "join material_request_line m on m.id = b.mr_line_id where b.request_no = any(:r) and m.status <> 'cancelled' "
            "and b.qty > 0 group by b.request_no, b.request_line_no, m.mr_no"
        ),
        {"r": sorted({k[0] for k in keys})},
    ):
        linked.setdefault((no, line_no), []).append((mr_no, D(qty)))
    out: dict[Key, list[Part]] = {}
    for ln in lines:
        key, qty = (ln["request_no"], ln["line_no"]), D(ln["qty"])
        links = linked.get(key, [])
        if links:
            parts = [Part(frozenset({mr}), q) for mr, q in links]
            rest = qty - sum((q for _, q in links), D(0))
            out[key] = parts + ([Part(None, rest)] if rest > 0 else [])
        else:
            out[key] = [Part(_mr_refs(ln["source_ref"], prefix), qty)]
    return out


class Counter:
    """Decides, for one request line, which part of another document's quantity is free supply for it. `repeats` are the
    lines of other requests that `duplicates.find_duplicates` says repeat this line. An order bought for no need is a repeat
    when its need date is within the window of this line's (a request that is all ordered is closed, so the gate does not
    flag it, but its order is still on the way)."""

    def __init__(
        self, db: Session, request_no: str, line_no: int, repeats: set[Key], need_by: date | None, window: int
    ) -> None:
        mine = parts_of(db, [(request_no, line_no)]).get((request_no, line_no), [])
        self.needs: Needs = frozenset(n for p in mine for n in (p.needs or ()))
        self.request_no, self.repeats, self.need_by, self.window = request_no, repeats, need_by, window

    def stock_netted(self, db: Session, item: str) -> bool:
        """Whether the quantity already has the stock taken off, so none is free for it: a line for net MRP requirements
        (the ERP counted the stock) or a restock (sized as maximum less on hand and on order)."""
        source_ref = db.execute(text("select source_ref from request where no = :n"), {"n": self.request_no}).scalar()
        if str(source_ref or "").startswith("replenishment:"):
            return True
        bases = list(
            db.execute(
                text(
                    "select q.basis from material_request_line ml join material_requirement q on q.id = ml.requirement_id "
                    "where ml.mr_no = any(:m) and ml.item_code = :i and ml.status <> 'cancelled'"
                ),
                {"m": sorted(self.needs), "i": item},
            ).scalars()
        )
        return bool(bases) and all(b == "net" for b in bases)

    def share(
        self, key: Key, parts: list[Part], *, on_order: bool = False, need_by: date | None = None
    ) -> tuple[Decimal, str | None]:
        """The fraction of a request line's quantity that counts, and why (same need over possible repeat). On an
        order the repeat is judged by its need date."""
        total = sum((p.qty for p in parts), D(0))
        whys = [self._why(p, key, on_order, need_by) for p in parts]
        counted = sum((p.qty for p, why in zip(parts, whys, strict=True) if why), D(0))
        found = {w for w in whys if w}
        return (counted / total if total > 0 else D(0)), (
            SAME_NEED if SAME_NEED in found else REPEAT if found else None
        )

    def _why(self, part: Part, key: Key, on_order: bool, need_by: date | None) -> str | None:
        if part.needs is not None:  # bought for a need: ours, or someone else's
            return SAME_NEED if part.needs & self.needs else None
        if on_order:
            return REPEAT if close(need_by, self.need_by, self.window) else None
        return REPEAT if key in self.repeats else None


def free_supply(
    db: Session, request_no: str, ln: dict[str, Any], repeats: set[Key], window: int, taken: Decimal | None = None
) -> list[Supply]:
    """The free supply for one line (`ln` as `duplicates._lines` gives it), in the stock unit. `taken` is the free stock
    that earlier lines of the same request for this item and place already count, so a shelf is not counted twice. (Lines
    of separate requests may still each count the same free stock: a known limit.)"""
    item, loc = ln["item_code"], ln["loc"]
    counter = Counter(db, request_no, ln["line_no"], repeats, ln["need_by"], window)
    free = D(0) if counter.stock_netted(db, item) else max(free_stock(db, item, loc) - (taken or D(0)), D(0))
    out = [Supply("stock", "stock", free, "free stock")] if free > 0 else []
    return out + _requests(db, request_no, item, loc, counter) + _orders(db, request_no, item, loc, counter)


def free_stock(db: Session, item: str, loc: str) -> Decimal:
    return max(reservation.free_by_place(db, [(item, loc)]).get((item, loc), D(0)), D(0))


def _add(old: Supply | None, new: Supply) -> Supply:
    """Two lines of one document are one entry: their quantities add, and it is the same need if either one is."""
    if old is None:
        return new
    new.qty += old.qty
    new.why = SAME_NEED if SAME_NEED in (old.why, new.why) else new.why
    return new


def _requests(db: Session, request_no: str, item: str, loc: str, counter: Counter) -> list[Supply]:
    rows = db.execute(
        text(
            "select rl.request_no, rl.line_no from request_line rl join request r on r.no = rl.request_no "
            "where rl.item_code = :i and r.no <> :n and coalesce(rl.delivery_location, r.ship_to_location) = :l "
            "and rl.status in ('open', 'sourcing') and r.status = any(:st) order by rl.request_no, rl.line_no"
        ),
        {"i": item, "n": request_no, "l": loc, "st": list(LIVE_REQUEST)},
    ).all()
    parts = parts_of(db, [(r[0], r[1]) for r in rows])
    found: dict[str, Supply] = {}
    for no, line_no in rows:
        ps = parts[(no, line_no)]
        fraction, why = counter.share((no, line_no), ps)
        qty = fraction * sum((p.qty for p in ps), D(0))
        if why and qty > 0:
            found[no] = _add(found.get(no), Supply("request", no, qty, why))
    return list(found.values())


def _orders(db: Session, request_no: str, item: str, loc: str, counter: Counter) -> list[Supply]:
    lines = db.execute(
        text(
            "select pl.po_no, pl.line_no, po.status, pl.need_by, pl.request_no, pl.request_line_no, "
            "coalesce(pl.base_qty, pl.qty) * greatest(pl.qty - pl.received_qty, 0) / nullif(pl.qty, 0) as balance "
            "from po_line pl join po on po.no = pl.po_no where pl.item_code = :i and po.ship_to_location = :l "
            "and pl.status in ('open', 'part_received') and po.status = any(:st) order by pl.po_no, pl.line_no"
        ),
        {"i": item, "l": loc, "st": list(NOT_SENT + SENT)},
    ).mappings()
    rows = [dict(r) for r in lines if r["balance"]]
    origins: dict[tuple[str, int], list[Key]] = {}
    shares: dict[tuple[str, int], list[Decimal]] = {}
    for po_no, line_no, req_no, req_line, qty in db.execute(
        text(
            "select po_no, po_line_no, request_no, request_line_no, qty from po_line_source "
            "where po_no = any(:p) and status <> 'cancelled'"
        ),
        {"p": sorted({r["po_no"] for r in rows})},
    ):
        origins.setdefault((po_no, line_no), []).append((req_no, req_line))
        shares.setdefault((po_no, line_no), []).append(D(qty))
    for r in rows:
        k = (r["po_no"], r["line_no"])
        if k not in origins and r["request_no"]:
            origins[k], shares[k] = [(r["request_no"], r["request_line_no"])], [D(1)]
    parts = parts_of(db, [o for os in origins.values() for o in os])
    asked = {
        (r[0], r[1]): r[2]
        for r in db.execute(
            text(
                "select rl.request_no, rl.line_no, coalesce(rl.need_by, r.need_by) from request_line rl "
                "join request r on r.no = rl.request_no where rl.request_no = any(:r)"
            ),
            {"r": sorted({o[0] for os in origins.values() for o in os})},
        )
    }
    found: dict[str, Supply] = {}
    for r in rows:
        k = (r["po_no"], r["line_no"])
        counted, whys = D(0), set()
        total_share = sum(shares.get(k, []), D(0)) or D(1)
        if k not in origins or not any(o in parts for o in origins[k]):
            if close(r["need_by"], counter.need_by, counter.window):  # bought for no request: by its need date
                counted, whys = D(r["balance"]), {"free"}
        else:
            for origin, share in zip(origins[k], shares[k], strict=True):
                if origin[0] == counter.request_no or origin not in parts:
                    continue  # this request's own order, or a source that is gone
                fraction, why = counter.share(
                    origin, parts[origin], on_order=True, need_by=r["need_by"] or asked.get(origin)
                )
                if why:
                    counted += D(r["balance"]) * share / total_share * fraction
                    whys.add(why)
        if counted > 0:
            why = SAME_NEED if SAME_NEED in whys else REPEAT if REPEAT in whys else "free"
            found[r["po_no"]] = _add(
                found.get(r["po_no"]), Supply("order", r["po_no"], counted, why, r["status"] in SENT)
            )
    return list(found.values())
