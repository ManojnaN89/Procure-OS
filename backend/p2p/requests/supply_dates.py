"""When the supply bought for a material request line comes, and whether it comes in time (rule Q17, task 6.1).

Each line's pegged supply (what `material_request_buy` links to it) is split into the parts still to come, each dated:
on an order line its promised date, else the date the order asked for; on a request line not yet ordered (open, or out
for quotation) its need-by. A date already passed with the goods not in counts as today. The parts of one request line
go earliest first to its material request lines earliest need-by first (as `material_request_cover` shares what arrived).
A part counts for the need (timely) only when it is usable by the line's need-by under D-5: the arrival plus
`receiving_buffer_days` working days of receiving and inspection on the calendar of the line's place (the one rule MRP
nets with, `formulas/material.in_time`). The rest is late. All of it is read here; the arithmetic is in
formulas/material.py.

Which order line covers which material request line is kept on the line (`LineCover.ordered`), because a confirmation
records it (`supply_peg`): MRP must never count an order line a material request already relies on twice.

An acknowledged order at the place that no material request bought for (B1) also counts, unless the company switches it
off (`store_check_counts_open_orders`): what it still brings, less what a confirmation pegged to another line
(`formulas/material.free_order_supply`), goes to the open lines there earliest need-by first, each only for what its own
supply leaves short and only when it arrives in time (`allocate_supply`), so no two lines and no line twice count the same
quantity. A line keeps what a confirmation pegged for it. Late free supply does not count. Stock comes first: setting
stock aside never looks at it (`free_orders=False`).
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import material as rules
from p2p.formulas.calendar import business_today
from p2p.platform import reference, settings

ZERO = Decimal(0)
LIVE = ("cancelled", "rejected")  # request statuses whose cover no longer counts

# every link of the request lines that buy for the given material request lines, in the order cover is shared
_LINKS = """
    select b.id, b.mr_line_id, b.qty, b.request_no, b.request_line_no, m.need_by,
           coalesce(rl.base_qty, rl.qty) as rl_base, rl.need_by as rl_need_by, rl.status as rl_status
    from material_request_buy b
    join material_request_line m on m.id = b.mr_line_id
    join request_line rl on rl.request_no = b.request_no and rl.line_no = b.request_line_no
    join request r on r.no = b.request_no
    where (b.request_no, b.request_line_no) in (
            select request_no, request_line_no from material_request_buy where mr_line_id = any(:ids))
      and m.status <> 'cancelled' and rl.status <> 'cancelled' and r.status not in ('cancelled', 'rejected')
    order by b.request_no, b.request_line_no, m.need_by, b.id
"""

_ORDER_LINES = """
    select s.request_no, s.request_line_no, pl.po_no, pl.line_no, s.ordered_base, s.done_base, s.base_per_unit,
           pl.status, pl.promised_date, pl.need_by, pl.unit_price,
           p.buyer, p.supplier_code, sup.legal_name as supplier
    from po_source_supply s
    join po_line pl on pl.po_no = s.po_no and pl.line_no = s.po_line_no
    join po p on p.no = pl.po_no
    left join supplier sup on sup.code = p.supplier_code
    where (s.request_no, s.request_line_no) in (select unnest(cast(:r as text[])), unnest(cast(:l as int[])))
    order by pl.po_no, pl.line_no, s.request_no, s.request_line_no
"""

_RFQS = """
    select distinct on (l.request_no, l.request_line_no) l.request_no, l.request_line_no, r.no
    from rfq_line l join rfq r on r.no = l.rfq_no
    where (l.request_no, l.request_line_no) in (select unnest(cast(:r as text[])), unnest(cast(:l as int[])))
      and r.status <> 'cancelled'
    order by l.request_no, l.request_line_no, r.no desc
"""

COUNTS_OPEN_ORDERS = "store_check_counts_open_orders"
ACKNOWLEDGED = ("acknowledged", "part_received")  # the supplier has said yes: the goods are expected and dated
# acknowledged order sources at these places that no open material request bought for (D-5), with what confirmations
# pegged on their line for open lines
_FREE_SOURCES = """
    select s.po_no, s.po_line_no, pl.item_code, p.ship_to_location as location_code, pl.promised_date, s.qty,
           s.received_qty, pl.qty as line_qty, coalesce(pl.base_qty, pl.qty) as line_base,
           coalesce(pl.short_closed_qty, 0) as short_closed, pl.unit_price, p.buyer, p.supplier_code,
           sup.legal_name as supplier,
           coalesce((select sum(sp.qty) from supply_peg sp
                     join material_request_line pm on pm.id = sp.mr_line_id and pm.status = 'open'
                     where sp.po_no = s.po_no and sp.po_line_no = s.po_line_no), 0) as pegged
    from po_line_source s join po_line pl on pl.po_no = s.po_no and pl.line_no = s.po_line_no
    join po p on p.no = s.po_no left join supplier sup on sup.code = p.supplier_code
    where p.status = any(:ack) and pl.item_code = any(:items) and p.ship_to_location = any(:locs)
      and pl.status not in ('cancelled', 'received', 'closed', 'short_closed') and pl.promised_date is not null
      and s.status in ('open', 'part_received') and s.qty > 0
      and not exists (select 1 from material_request_buy b join material_request_line ml on ml.id = b.mr_line_id
                      where b.request_no = s.request_no and b.request_line_no = s.request_line_no
                        and ml.status = 'open' and b.qty > 0)
    order by s.po_no, s.po_line_no, s.request_no, s.request_line_no
"""

# what a confirmation pegged for a line on an order line not bought for it: that line's own, before anyone else's
_FREE_PEGS = """
    select sp.mr_line_id, sp.po_no, sp.po_line_no, sp.qty from supply_peg sp
    join po_line pl on pl.po_no = sp.po_no and pl.line_no = sp.po_line_no join po p on p.no = pl.po_no
    where sp.mr_line_id = any(:ids) and p.status = any(:ack) and pl.item_code = any(:items)
      and p.ship_to_location = any(:locs) and pl.status not in ('cancelled', 'received', 'closed', 'short_closed')
      and pl.promised_date is not null
      and not exists (select 1 from po_line_source s join material_request_buy b
                      on b.request_no = s.request_no and b.request_line_no = s.request_line_no
                      where s.po_no = sp.po_no and s.po_line_no = sp.po_line_no and b.mr_line_id = sp.mr_line_id)
"""


@dataclass
class LineCover:
    """One material request line's supply still to come, split by date (stock unit)."""

    latest_arrival: date
    buffer_days: int
    parts: list[rules.Part] = field(default_factory=list)

    @property
    def timely(self) -> Decimal:
        return sum((p.qty for p in self.parts if p.date <= self.latest_arrival), ZERO)

    @property
    def late(self) -> Decimal:
        return sum((p.qty for p in self.parts if p.date > self.latest_arrival), ZERO)

    @property
    def ordered(self) -> list[rules.Part]:
        """The timely parts that stand on a purchase order the supplier has promised: what a confirmation pegs (a part
        already pegged for the line is not pegged again)."""
        return [
            p
            for p in self.parts
            if p.date <= self.latest_arrival
            and (p.ref or {}).get("doc_type") == "po"
            and not (p.ref or {}).get("pegged")
        ]

    def supply(self) -> list[dict[str, Any]]:
        """The parts as the screen and the planning tools show them."""
        return [
            {**p.ref, "qty": p.qty, "date": p.date, "timely": p.date <= self.latest_arrival}
            for p in sorted(self.parts, key=lambda p: (p.date, p.ref["doc_no"], p.ref["line_no"]))
        ]


def buffer_days(db: Session) -> int:
    return int(settings.number(db, "receiving_buffer_days", "0"))


def _rl_parts(
    rl_base: Decimal,
    rl_status: str,
    rl_need_by: date,
    orders: list[dict[str, Any]],
    rfq: str | None,
    key: Any,
    today: date,
) -> list[rules.Part]:
    """The parts still to come on one request line: each order line's balance, then what is not ordered yet."""
    parts: list[rules.Part] = []
    ordered = ZERO
    for o in orders:
        base = Decimal(o["ordered_base"])
        ordered += base
        if o["status"] == "closed":
            continue
        left = base - Decimal(o["done_base"])
        if left > 0:
            asked = o["promised_date"] or o["need_by"] or rl_need_by
            kind = "today" if asked < today else "promised" if o["promised_date"] else "need_by"
            parts.append(
                rules.Part(
                    left, rules.supply_date(o["promised_date"], o["need_by"] or rl_need_by, today),
                    {"doc_type": "po", "doc_no": o["po_no"], "line_no": o["line_no"], "date_kind": kind, "asked": asked,
                     "supplier": o["supplier"], "supplier_code": o["supplier_code"], "buyer": o["buyer"],
                      "price": Decimal(o["unit_price"] or 0) / Decimal(o["base_per_unit"])},
                )
            )  # fmt: skip
    rest = max(rl_base - ordered, ZERO) if rl_status in ("open", "sourcing") else ZERO
    if rest > 0:
        parts.append(_unordered(rest, rl_need_by, rfq, key, today))
    return parts


def _unordered(qty: Decimal, need_by: date, rfq: str | None, key: Any, today: date) -> rules.Part:
    when = rules.supply_date(None, need_by, today)
    return rules.Part(
        qty, when,
        {"doc_type": "rfq" if rfq else "request", "doc_no": rfq or key[0], "line_no": key[1],
         "date_kind": "today" if need_by < today else "need_by", "supplier": None, "supplier_code": None, "buyer": None,
         "price": None},
    )  # fmt: skip


def counts_open_orders(db: Session) -> bool:
    """Whether the store check counts acknowledged orders no material request bought for (B1; on unless switched off)."""
    return settings.value(db, COUNTS_OPEN_ORDERS, "true").strip().lower() != "false"


def cover_by_date(
    db: Session, lines: list[dict[str, Any]], today: date | None = None, *, free_orders: bool = True
) -> dict[int, LineCover]:
    """Per material request line (rows with id, need_by, location_code, item_code): its supply still to come, dated, and
    its latest arrival. The quantities bought for the line add up to what `material_request_cover` says is still coming
    for it; with `free_orders` (and the company setting) its share of acknowledged orders nobody bought for is added."""
    today = today or business_today()
    out = _own_cover(db, lines, today)
    if free_orders and out and all("item_code" in ln for ln in lines) and counts_open_orders(db):
        _add_free_orders(db, out, lines, today)
    return out


def _own_cover(db: Session, lines: list[dict[str, Any]], today: date) -> dict[int, LineCover]:
    """The supply bought for each line (`material_request_buy`), dated."""
    buffer = buffer_days(db)
    calendars: dict[str, Any] = {}
    out: dict[int, LineCover] = {}
    for ln in lines:
        loc = ln["location_code"]
        if loc not in calendars:
            calendars[loc] = reference.calendar_for_location(db, loc)
        out[int(ln["id"])] = LineCover(rules.latest_arrival(ln["need_by"], buffer, calendars[loc]), buffer)
    if not out:
        return out
    links = [dict(r) for r in db.execute(text(_LINKS), {"ids": list(out)}).mappings()]
    keys = sorted({(r["request_no"], r["request_line_no"]) for r in links})
    params = {"r": [k[0] for k in keys], "l": [k[1] for k in keys]}
    orders: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    rfqs: dict[tuple[str, int], str] = {}
    if keys:
        for o in db.execute(text(_ORDER_LINES), params).mappings():
            orders[(o["request_no"], o["request_line_no"])].append(dict(o))
        rfqs = {(r[0], r[1]): str(r[2]) for r in db.execute(text(_RFQS), params)}
    by_rl: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for r in links:
        by_rl[(r["request_no"], r["request_line_no"])].append(r)
    for key, rl_links in by_rl.items():
        head = rl_links[0]
        mine = orders.get(key, [])
        done = sum((Decimal(o["done_base"]) for o in mine), ZERO)
        wants: list[Decimal] = []
        before = ZERO
        for r in rl_links:  # what is still coming per link, as the cover view shares what arrived or was closed
            wants.append(max(Decimal(r["qty"]) - max(done - before, ZERO), ZERO))
            before += Decimal(r["qty"])
        parts = _rl_parts(
            Decimal(head["rl_base"]), head["rl_status"], head["rl_need_by"], mine, rfqs.get(key), key, today
        )
        for r, got, want in zip(rl_links, rules.time_phase(parts, wants), wants, strict=True):
            line = out.get(int(r["mr_line_id"]))
            if line is None:
                continue
            missing = want - sum((p.qty for p in got), ZERO)
            if missing > 0:  # more is linked than the request line still brings: dated by what was asked
                got = [*got, _unordered(missing, head["rl_need_by"], rfqs.get(key), key, today)]
            line.parts.extend(got)
    return out


def _free_ref(row: dict[str, Any], today: date, *, pegged: bool) -> dict[str, Any]:
    asked = row["promised_date"]
    return {
        "doc_type": "po", "doc_no": row["po_no"], "line_no": row["po_line_no"],
        "date_kind": "today" if asked < today else "promised", "asked": asked, "supplier": row["supplier"],
        "supplier_code": row["supplier_code"], "buyer": row["buyer"],
        "price": Decimal(row["unit_price"] or 0) * Decimal(row["line_qty"]) / Decimal(row["line_base"] or 1),
        "free": True, "pegged": pegged,
    }  # fmt: skip


def _add_free_orders(db: Session, out: dict[int, LineCover], lines: list[dict[str, Any]], today: date) -> None:
    """Give the lines their share of acknowledged orders at their places that nobody bought for, as the module says."""
    from p2p.requests import reservation  # noqa: PLC0415 - reservation reads this module's cover

    places = {(str(ln["item_code"]), str(ln["location_code"])) for ln in lines if int(ln["id"]) in out}
    items, locs = sorted({i for i, _ in places}), sorted({loc for _, loc in places})
    rows = [
        dict(r)
        for r in db.execute(text(_FREE_SOURCES), {"ack": list(ACKNOWLEDGED), "items": items, "locs": locs}).mappings()
        if (r["item_code"], r["location_code"]) in places
    ]
    if not rows:
        return
    free = rules.free_order_supply(
        [
            rules.OrderSource(
                r["po_no"], int(r["po_line_no"]), Decimal(r["qty"]), Decimal(r["received_qty"]),
                Decimal(r["line_qty"]), Decimal(r["line_base"]), Decimal(r["short_closed"]), Decimal(r["pegged"]),
                r["promised_date"], r,
            )
            for r in rows
        ],
        today,
    )  # fmt: skip
    # every open line at these places shares the pool, so a check of some lines never takes what an earlier one needs
    every = [
        r
        for r in reservation.open_lines(db, items=items, today=today)
        if (r["item_code"], r["location_code"]) in places and r.get("basis") != "net"
    ]
    covers = {**_own_cover(db, [r for r in every if int(r["id"]) not in out], today), **out}
    for line_id, po_no, po_line, qty in db.execute(
        text(_FREE_PEGS), {"ids": list(covers), "ack": list(ACKNOWLEDGED), "items": items, "locs": locs}
    ):
        found = free.get((po_no, int(po_line)))
        if found is not None and qty > 0:
            covers[int(line_id)].parts.append(
                rules.Part(min(Decimal(qty), found.remaining), found.date, _free_ref(found.ref, today, pegged=True))
            )
    buffer = buffer_days(db)
    for place in sorted(places):
        pool = [
            rules.Part(f.free, f.date, _free_ref(f.ref, today, pegged=False))
            for f in free.values()
            if f.free > 0 and (f.ref["item_code"], f.ref["location_code"]) == place
        ]
        needs = []
        for r in every:
            line = covers.get(int(r["id"]))
            if line is None or (r["item_code"], r["location_code"]) != place:
                continue
            own = sum((p.qty for p in line.parts), ZERO)
            want = Decimal(r["need_qty"]) - Decimal(r["issued_qty"]) - Decimal(r["reserved_qty"]) - own
            if want > 0:
                needs.append((int(r["id"]), r["need_by"], want))
        if not pool or not needs:
            continue
        calendar = reference.calendar_for_location(db, place[1])
        for line_id, got in rules.allocate_supply(pool, needs, buffer, calendar).items():
            if line_id in out:
                out[line_id].parts.extend(got)


def last_rejected(db: Session, line_ids: list[int]) -> dict[int, str]:
    """Lines whose latest purchase request for them was rejected (after their last live one): that request."""
    if not line_ids:
        return {}
    rows = db.execute(
        text(
            "select distinct on (b.mr_line_id) b.mr_line_id, r.no, r.status from material_request_buy b "
            "join request r on r.no = b.request_no where b.mr_line_id = any(:ids) "
            "order by b.mr_line_id, r.created_at desc, r.no desc"
        ),
        {"ids": line_ids},
    ).all()
    return {int(r[0]): str(r[1]) for r in rows if r[2] == "rejected"}
