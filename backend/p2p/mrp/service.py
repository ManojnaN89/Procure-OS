"""MRP runs: the plan exploded down the bills of materials, netted, stored, and released to the store check.

The arithmetic is `formulas/mrp.py` (pure). This module reads the tables, writes the run with the figures and the
versions it used, and on release hands the buy lines to the services that already exist: `requests.material` makes the
material request and `requests.stock_check` proposes the check a storekeeper confirms.

What is read, and how:

* the plan: `production_order` where status is open (one order when the caller names it);
* the bills of materials: status active, in force on the run's day, the highest version per parent;
* stock: usable on hand at the run's place only (`stock_level`, which counts quality `usable` alone: quarantine and
  blocked never cover a need), **less what is already set aside for open material request lines**: MRP nets free stock,
  not reserved stock (G4), read exactly as the store check reads it;
* safety stock: `item_location.safety_stock` at the place, through `reservation.safety_stock`, the one reader;
* incoming: the same D-5 pool the store check counts (`supply_dates.cover_by_date`) — an acknowledged order line for the
  place, promised, usable by the item's need date under the receiving and inspection buffer — and an order line or a
  requirement that is already pegged is not counted again (G2). Requirements an earlier released run is still buying
  count as supply too, dated their need date: releasing run 2 after run 1 buys only the delta (G3, Q12).

One rule, one function: `formulas/material.in_time` and `allocate_supply` decide what is in time for a need and share
each part out once. The store check asks the same functions.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from itertools import groupby
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import material as rules
from p2p.formulas import mrp
from p2p.formulas.calendar import BusinessCalendar, business_today
from p2p.formulas.money import format_qty
from p2p.formulas.words import count
from p2p.platform import audit, numbering, reference
from p2p.platform.sod import Actor
from p2p.requests import material, reservation, stock_check, supply_dates

ZERO = Decimal(0)
RULE_VERSION = "mrp v2 (D-5)"
ACKNOWLEDGED = ("acknowledged", "part_received")  # the supplier has said yes: the goods are expected and dated

# an order source whose request line is already pegged to an open material request line, or the line it is on when a
# stock check's confirmation pegged it, is not incoming any more: it is spoken for. Pegging is per `po_line_source`
# (6.3): a consolidated line may carry one request-driven source that is spoken for and one manual source that is not.
_PEGGED_SOURCE = """
    exists (
        select 1 from material_request_buy b
        join material_request_line ml on ml.id = b.mr_line_id
        where b.request_no = s.request_no and b.request_line_no = s.request_line_no
          and ml.status = 'open' and b.qty > 0)
"""

# acknowledged order sources at the place that nothing has pegged yet: the D-5 pool MRP may count
_SUPPLY = (  # noqa: S608 - the only fragment is _PEGGED_SOURCE, written here
    "select s.po_no, s.po_line_no, pl.item_code, pl.promised_date, s.qty, s.received_qty, s.need_by, "  # noqa: S608
    "pl.qty as line_qty, coalesce(pl.base_qty, pl.qty) as line_base, coalesce(pl.short_closed_qty, 0) as short_closed, "
    "coalesce((select sum(sp.qty) from supply_peg sp where sp.po_no = s.po_no and sp.po_line_no = s.po_line_no), 0) "
    "as pegged "
    "from po_line_source s join po_line pl on pl.po_no = s.po_no and pl.line_no = s.po_line_no "
    "join po p on p.no = s.po_no "
    "where p.status = any(:ack) and p.ship_to_location = :loc and s.status in ('open', 'part_received') "
    "and pl.promised_date is not null and pl.item_code is not null and s.qty > 0 and not (" + _PEGGED_SOURCE + ") "
    "order by s.po_no, s.po_line_no, coalesce(s.need_by, pl.need_by), s.request_no, s.request_line_no"
)


class MrpError(Exception):
    """The run cannot be made or released as asked."""


class NoSuchRun(MrpError):
    """There is no MRP run with that number."""


@dataclass(frozen=True)
class Incoming:
    """Acknowledged order-line supply still to come, or a requirement an earlier release is still buying: the item, how
    much, and the day it is expected."""

    item: str
    qty: Decimal
    promised: date
    ref: str = ""


@dataclass(frozen=True)
class Plan:
    """Everything a run reads before the pure explosion: the plan rows, the place, the bills, the stock and the supply."""

    orders: list[dict[str, Any]]
    location: str
    today: date
    parts: list[mrp.BomPart]
    items: dict[str, mrp.ItemFacts]
    names: dict[str, str]
    on_hand: dict[str, Decimal]
    safety: dict[tuple[str, str], Decimal]
    incoming: list[Incoming]
    boms: dict[str, int]
    calendar: BusinessCalendar
    buffer: int  # the receiving and inspection buffer of D-5, in working days


# ---- reading -------------------------------------------------------------------------------------


def _orders(db: Session, plan: str | None) -> list[dict[str, Any]]:
    rows = db.execute(
        text(
            "select order_no, product_code, qty, need_by, location_code from production_order "
            "where status = 'open' and (cast(:p as text) is null or order_no = :p) order by need_by, order_no"
        ),
        {"p": plan},
    ).mappings()
    orders = [dict(r) for r in rows]
    if not orders:
        if plan:
            raise MrpError(f"there is no open production order {plan}: nothing to plan")
        raise MrpError("there is nothing to plan: no open production order")
    places = sorted({str(o["location_code"]) for o in orders})
    if len(places) > 1:
        raise MrpError(
            f"the open plan covers {count(len(places), 'place')} ({', '.join(places)}): run one production order at a "
            "time, so each run nets that place's stock"
        )
    return orders


def _parts(db: Session, today: date) -> tuple[list[mrp.BomPart], dict[str, int], dict[str, tuple[Decimal, Decimal]]]:
    """The components of every active bill of materials in force today, the highest version per parent, and the batch
    facts of a formula bill (what one batch holds, the yield of the process) — an assembly bill has none."""
    rows = db.execute(
        text(
            "select b.parent_item_code, b.version, b.bom_type, b.batch_qty, b.yield_pct, "
            "l.component_item_code, l.qty_per, l.scrap_pct, l.uom "
            "from bom b join bom_line l on l.bom_id = b.id "
            "where b.status = 'active' and b.effective_from <= :d and (b.effective_to is null or b.effective_to >= :d) "
            "and b.version = (select max(b2.version) from bom b2 where b2.parent_item_code = b.parent_item_code "
            "and b2.status = 'active' and b2.effective_from <= :d "
            "and (b2.effective_to is null or b2.effective_to >= :d)) "
            "order by b.parent_item_code, l.line_no"
        ),
        {"d": today},
    ).mappings()
    parts: list[mrp.BomPart] = []
    versions: dict[str, int] = {}
    formula: dict[str, tuple[Decimal, Decimal]] = {}
    for r in rows:
        versions[str(r["parent_item_code"])] = int(r["version"])
        if str(r["bom_type"]) == "formula" and r["batch_qty"] is not None:
            formula[str(r["parent_item_code"])] = (Decimal(r["batch_qty"]), Decimal(r["yield_pct"] or 100))
        parts.append(
            mrp.BomPart(
                parent=str(r["parent_item_code"]),
                component=str(r["component_item_code"]),
                qty_per=Decimal(r["qty_per"]),
                scrap_pct=Decimal(r["scrap_pct"] or 0),
                uom=str(r["uom"]) if r["uom"] else None,
            )
        )
    return parts, versions, formula


def _items(db: Session, location: str) -> tuple[dict[str, mrp.ItemFacts], dict[str, str]]:
    """Every item's facts at the place: its unit, whether it is made or bought, its lead time there, its lot, its level."""
    rows = db.execute(
        text(
            "select i.code, coalesce(i.name, i.code) as name, coalesce(i.base_uom, 'NOS') as uom, "
            "coalesce(i.make_or_buy, 'buy') as make_or_buy, "
            "coalesce(il.lead_days_override, i.default_lead_days, 0) as lead_days, "
            "coalesce(i.lot_size_min, 0) as lot_size_min, coalesce(i.low_level_code, 0) as low_level "
            "from item i left join item_location il on il.item_code = i.code and il.location_code = :loc"
        ),
        {"loc": location},
    ).mappings()
    items: dict[str, mrp.ItemFacts] = {}
    names: dict[str, str] = {}
    for r in rows:
        code = str(r["code"])
        names[code] = str(r["name"])
        items[code] = mrp.ItemFacts(
            code=code,
            uom=str(r["uom"]),
            make_or_buy=str(r["make_or_buy"]),
            lead_days=int(r["lead_days"]),
            lot_size_min=Decimal(r["lot_size_min"]),
            low_level=int(r["low_level"]),
        )
    return items, names


def _on_hand(db: Session, location: str) -> dict[str, Decimal]:
    """Usable stock at the place, less what open material request lines already hold: MRP nets **free** stock (G4).
    Quarantine and blocked lots never enter (they are not in `stock_level`)."""
    held = {
        str(r[0]): Decimal(r[1])
        for r in db.execute(
            text(
                "select item_code, sum(reserved_qty) from material_request_line "
                "where location_code = :loc and status = 'open' group by item_code"
            ),
            {"loc": location},
        )
    }
    rows = db.execute(
        text("select item_code, sum(on_hand) from stock_level where location_code = :loc group by item_code"),
        {"loc": location},
    )
    return {str(r[0]): max(Decimal(r[1]) - held.get(str(r[0]), ZERO), ZERO) for r in rows}


def _supply(db: Session, location: str, today: date) -> list[Incoming]:
    """Acknowledged order sources at the place that nothing has pegged yet, plus the requirements an earlier released
    run is still buying: the incoming MRP may count, dated as it is promised.

    Each `po_line_source` is counted on its own (6.3): a consolidated line's request-driven source that a material
    request already relies on is left out while its manual source still counts. What a short close or a stock check's
    confirmation pegged for the line is taken off in need order, before anything is counted."""
    found: list[Incoming] = []
    rows = [dict(r) for r in db.execute(text(_SUPPLY), {"ack": list(ACKNOWLEDGED), "loc": location}).mappings()]
    for _, group in groupby(rows, key=lambda r: (r["po_no"], r["po_line_no"])):
        sources = list(group)
        line = sources[0]
        line_qty = Decimal(line["line_qty"])
        per = Decimal(line["line_base"]) / line_qty if line_qty else Decimal(1)
        # a short close is the line's, and a peg names the line: both come off earliest need first
        taken = Decimal(line["short_closed"]) * per + Decimal(line["pegged"])
        for r in sources:
            left = max(Decimal(r["qty"]) - Decimal(r["received_qty"]), ZERO) * per
            off = min(left, taken)
            taken -= off
            left -= off
            if left > 0:
                found.append(
                    Incoming(
                        str(r["item_code"]),
                        mrp.quantity(left),
                        rules.supply_date(r["promised_date"], r["promised_date"], today),
                        f"order {r['item_code']}",
                    )
                )
    for req in db.execute(
        text(
            "select l.item_code, l.need_by, l.need_qty, l.issued_qty, l.reserved_qty, m.no "
            "from material_request_line l join material_request m on m.no = l.mr_no "
            "join material_requirement q on q.id = l.requirement_id "
            "where l.status = 'open' and m.status = 'open' and q.source_kind = 'mrp' and l.location_code = :loc"
        ),
        {"loc": location},
    ).mappings():
        left = max(Decimal(req["need_qty"]) - Decimal(req["issued_qty"]) - Decimal(req["reserved_qty"]), ZERO)
        if left > 0:  # what an earlier release is still buying for this place
            found.append(
                Incoming(str(req["item_code"]), mrp.quantity(left), req["need_by"], f"requirement {req['no']}")
            )
    return found


def _read(db: Session, plan: str | None, today: date) -> Plan:
    orders = _orders(db, plan)
    location = str(orders[0]["location_code"])
    parts, versions, formula = _parts(db, today)
    items, names = _items(db, location)
    for code, (batch_qty, yield_pct) in formula.items():  # a formula bill is planned in whole batches
        facts = items.get(code)
        if facts is not None:
            items[code] = replace(facts, batch_size=batch_qty, yield_pct=yield_pct)
    places = [(code, location) for code in items]
    return Plan(
        orders=orders,
        location=location,
        today=today,
        parts=parts,
        items=items,
        names=names,
        on_hand=_on_hand(db, location),
        safety=reservation.safety_stock(db, places),
        incoming=_supply(db, location, today),
        boms=versions,
        calendar=reference.calendar_for_location(db, location),
        buffer=supply_dates.buffer_days(db),
    )


# ---- the explosion -------------------------------------------------------------------------------


def _in_time(
    incoming: Sequence[Incoming], needs: dict[str, date], buffer: int, calendar: BusinessCalendar
) -> dict[str, Decimal]:
    """Per item, the incoming that is usable by its need date under D-5, each part given to one need only: the same
    allocation the store check makes (`formulas/material.allocate_supply`)."""
    by_item: dict[str, list[rules.Part]] = {}
    for part in incoming:
        if part.item in needs:
            by_item.setdefault(part.item, []).append(rules.Part(part.qty, part.promised, part.ref))
    out: dict[str, Decimal] = {}
    for item, parts in by_item.items():
        need = needs[item]
        got = rules.allocate_supply(parts, [(item, need, sum((p.qty for p in parts), ZERO))], buffer, calendar)
        out[item] = sum((p.qty for p in got.get(item, [])), ZERO)
    return out


def _explode(read: Plan) -> list[mrp.Planned]:
    """The plan through the bills of materials. Incoming depends on each item's need date, so the explosion runs first
    with no incoming (which yields the need dates: they come from the plan, the bills and the lead times, not from the
    buckets), then again with the quantity each item has promised by its own need date.

    A plan line for an item that is made but has no bill of materials in force is refused, naming it: there is nothing
    to explode, and buying a product the plant makes would order what the ERP cannot build."""
    for order in read.orders:
        code = str(order["product_code"])
        facts = read.items.get(code)
        if facts is not None and facts.make_or_buy == "make" and code not in read.boms:
            raise MrpError(
                f"{order['order_no']} asks for {code} ({read.names.get(code, code)}), which is made but has no bill of "
                f"materials in force on {read.today.isoformat()}: add its bill of materials in the ERP, or mark {code} "
                "as bought"
            )
    demands = [
        mrp.Demand(
            item=str(o["product_code"]),
            qty=Decimal(o["qty"]),
            need_date=o["need_by"],
            order_no=str(o["order_no"]),
        )
        for o in read.orders
    ]

    def buckets(with_incoming: dict[str, Decimal]) -> dict[str, mrp.Bucket]:
        return {
            code: mrp.Bucket(
                on_hand=read.on_hand.get(code, ZERO),
                incoming=with_incoming.get(code, ZERO),
                safety=read.safety.get((code, read.location), ZERO),
            )
            for code in {*read.items, *(p.component for p in read.parts)}
        }

    try:
        dry = mrp.explode(demands, read.parts, read.items, buckets({}), read.calendar)
        needs = {line.item: line.need_date for line in dry}
        buffer = read.buffer
        timed = _in_time(read.incoming, needs, buffer, read.calendar)
        return mrp.explode(demands, read.parts, read.items, buckets(timed), read.calendar)
    except ValueError as exc:  # a bill of materials that loops through itself
        raise MrpError(str(exc)) from None


# ---- the run ------------------------------------------------------------------------------------


def _q(value: Any) -> str:
    return str(mrp.quantity(Decimal(value or 0)))


def _line(row: dict[str, Any]) -> dict[str, Any]:
    """One stored line as the screens read it: quantities as strings, dates as ISO days."""
    return {
        "item_code": str(row["item_code"]),
        "item_name": str(row["item_name"] or row["item_code"]),
        "level": int(row["level"]),
        "make_or_buy": str(row["make_or_buy"]),
        "pegged_parent": str(row["pegged_parent"]) if row["pegged_parent"] else None,
        "pegged_order_no": str(row["pegged_order_no"]) if row["pegged_order_no"] else None,
        "need_date": row["need_date"].isoformat(),
        "gross": _q(row["gross"]),
        "on_hand": _q(row["on_hand"]),
        "incoming": _q(row["incoming"]),
        "safety": _q(row["safety"]),
        "net": _q(row["net"]),
        "planned_qty": _q(row["planned_qty"]),
        "uom": str(row["uom"] or ""),
        "order_by": row["order_by"].isoformat() if row["order_by"] else None,
        "lead_days": int(row["lead_days"] or 0),
        "request_no": str(row["request_no"]) if row.get("request_no") else None,
        "check_no": str(row["check_no"]) if row.get("check_no") else None,
    }


def lines(db: Session, run_id: int) -> list[dict[str, Any]]:
    """The run's lines, each with the request and the stock check its requirement became (null until it is released)."""
    rows = db.execute(
        text(
            "select l.*, m.no as request_no, c.no as check_no from mrp_line l "
            "left join material_requirement q on q.mrp_run_id = l.run_id and q.item_code = l.item_code "
            "left join material_request_line ml on ml.requirement_id = q.id "
            "left join material_request m on m.no = ml.mr_no "
            "left join lateral (select cc.no from stock_check cc where cc.mr_no = ml.mr_no "
            "order by cc.id desc limit 1) c on true "
            "where l.run_id = :r order by l.level, l.item_code"
        ),
        {"r": run_id},
    ).mappings()
    return [_line(dict(r)) for r in rows]


def tree(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The lines nested under what pegged them, so the screen draws the explosion: the plan's products are the roots."""
    nodes: dict[str, dict[str, Any]] = {r["item_code"]: {**r, "children": []} for r in rows}
    roots: list[dict[str, Any]] = []
    for row in rows:
        parent = row["pegged_parent"]
        if parent and parent in nodes:
            nodes[parent]["children"].append(nodes[row["item_code"]])
        else:
            roots.append(nodes[row["item_code"]])
    return roots


def _next_no(db: Session, today: date) -> str:
    """MRP-<fy>-<seq>: there is no `number_series` row for a run, so the series is counted here, once, under a lock."""
    db.execute(text("select pg_advisory_xact_lock(hashtext('mrp_run'))"))
    fy = numbering.fy4(today)
    prefix = f"MRP-{fy}-"
    last = db.execute(
        text("select coalesce(max(cast(substr(no, :n) as integer)), 0) from mrp_run where no like :p"),
        {"p": prefix + "%", "n": len(prefix) + 1},
    ).scalar_one()
    return f"{prefix}{int(last) + 1:04d}"


def run(db: Session, actor: Actor, *, plan: str | None = None, today: date | None = None) -> dict[str, Any]:
    """Run the plan through the bills of materials and store the result: supersedes the run before it, writes one
    `mrp_line` per item and audits `mrp.run`. Commits."""
    day = today or business_today()
    read = _read(db, plan, day)
    planned = _explode(read)
    no = _next_no(db, day)
    orders = [
        {
            "order_no": str(o["order_no"]),
            "product_code": str(o["product_code"]),
            "qty": _q(o["qty"]),
            "uom": read.items[str(o["product_code"])].uom if str(o["product_code"]) in read.items else "",
            "need_by": o["need_by"].isoformat(),
        }
        for o in read.orders
    ]
    parameters = {
        "plan": plan,
        "today": day.isoformat(),
        "location": read.location,
        "orders": orders,
        "bom_version": max(read.boms.values()) if read.boms else None,
        "boms": read.boms,
        "working_days_off": sorted(read.calendar.weekly_off),
        "receiving_buffer_days": read.buffer,
        "rule": RULE_VERSION,
    }
    db.execute(text("update mrp_run set status = 'superseded' where status = 'done'"))
    head = (
        db.execute(
            text(
                "insert into mrp_run (no, plan_no, run_by, parameters, status, bom_version) "
                "values (:no, :plan, :by, cast(:p as jsonb), 'done', :v) returning id, run_at"
            ),
            {
                "no": no,
                "plan": plan,
                "by": int(actor.id) if actor.kind == "user" and actor.id.isdigit() else None,
                "p": _json(parameters),
                "v": parameters["bom_version"],
            },
        )
        .mappings()
        .one()
    )
    run_id = int(head["id"])
    for n, line in enumerate(planned, start=1):
        db.execute(
            text(
                "insert into mrp_line (run_id, line_no, item_code, item_name, level, make_or_buy, pegged_parent, "
                "pegged_order_no, need_date, gross, on_hand, incoming, safety, net, planned_qty, uom, order_by, "
                "lead_days) values (:r, :n, :item, :name, :level, :kind, :parent, :order_no, :need, :gross, :on_hand, "
                ":incoming, :safety, :net, :qty, :uom, :order_by, :lead)"
            ),
            {
                "r": run_id,
                "n": n,
                "item": line.item,
                "name": read.names.get(line.item),
                "level": line.level,
                "kind": line.make_or_buy,
                "parent": line.pegged_parent,
                "order_no": line.pegged_order_no,
                "need": line.need_date,
                "gross": line.gross,
                "on_hand": line.on_hand,
                "incoming": line.incoming,
                "safety": line.safety,
                "net": line.net,
                "qty": line.planned_qty,
                "uom": line.uom,
                "order_by": line.order_by,
                "lead": line.lead_days,
            },
        )
    audit.record(
        db,
        actor,
        "mrp.run",
        "mrp_run",
        no,
        after={
            "plan": plan,
            "orders": [o["order_no"] for o in orders],
            "location": read.location,
            "lines": len(planned),
            "short": sum(1 for ln in planned if ln.net > 0),
            "make": sum(1 for ln in planned if ln.make_or_buy == "make"),
            "boms": read.boms,
            "rule": RULE_VERSION,
        },
    )
    db.commit()
    return {"no": no, "run_at": head["run_at"].isoformat(), "lines": lines(db, run_id)}


def _json(value: Any) -> str:
    return json.dumps(value, default=str, sort_keys=True)


# ---- reading a run back for the screen -----------------------------------------------------------


def runs(db: Session) -> list[dict[str, Any]]:
    """The runs newest first: what each covered, how many lines, how many of them short, and whether it was released."""
    rows = db.execute(
        text(
            "select r.no, r.run_at, r.status, r.released_at, coalesce(p.display_name, 'the system') as by, "
            "(select count(*) from mrp_line l where l.run_id = r.id) as lines, "
            "(select count(*) from mrp_line l where l.run_id = r.id and l.net > 0) as short, "
            "(select count(*) from mrp_line l where l.run_id = r.id and l.make_or_buy = 'make') as make "
            "from mrp_run r left join user_profile p on p.user_id = r.run_by order by r.run_at desc, r.no desc"
        )
    ).mappings()
    return [
        {
            "no": str(r["no"]),
            "run_at": r["run_at"].isoformat(),
            "status": str(r["status"]),
            "by": str(r["by"]),
            "lines": int(r["lines"]),
            "short": int(r["short"]),
            "make": int(r["make"]),
            "released_at": r["released_at"].isoformat() if r["released_at"] else None,
        }
        for r in rows
    ]


def _release_links(db: Session, run_id: int) -> tuple[list[str], list[str]]:
    """The material request numbers a run's requirements became, and the stock checks proposed for them."""
    requests = [
        str(r[0])
        for r in db.execute(
            text(
                "select distinct m.no from material_requirement q "
                "join material_request_line l on l.requirement_id = q.id "
                "join material_request m on m.no = l.mr_no where q.mrp_run_id = :r order by m.no"
            ),
            {"r": run_id},
        )
    ]
    checks = (
        [
            str(r[0])
            for r in db.execute(text("select no from stock_check where mr_no = any(:m) order by id"), {"m": requests})
        ]
        if requests
        else []
    )
    return requests, checks


def run_detail(db: Session, run_no: str) -> dict[str, Any]:
    """One run with the figures it used, its lines and the explosion tree; what its release made, once it was released."""
    head = (
        db.execute(
            text(
                "select r.id, r.no, r.run_at, r.status, r.parameters, r.released_at, coalesce(p.display_name, 'the system') "
                "as by from mrp_run r left join user_profile p on p.user_id = r.run_by where r.no = :n"
            ),
            {"n": run_no},
        )
        .mappings()
        .first()
    )
    if head is None:
        raise NoSuchRun(f"there is no MRP run {run_no}")
    stored = lines(db, int(head["id"]))
    requests, checks = _release_links(db, int(head["id"]))
    return {
        "no": str(head["no"]),
        "run_at": head["run_at"].isoformat(),
        "status": str(head["status"]),
        "by": str(head["by"]),
        "parameters": head["parameters"] or {},
        "released_at": head["released_at"].isoformat() if head["released_at"] else None,
        "material_requests": requests,
        "checks": checks,
        "lines": stored,
        "tree": tree(stored),
    }


# ---- release ------------------------------------------------------------------------------------


def _open_requirements(db: Session, location: str) -> dict[str, Decimal]:
    """What earlier MRP releases are still buying at the place: per item, the part of an open requirement not issued or
    set aside yet. A second release buys only the delta (G3, Q12)."""
    rows = db.execute(
        text(
            "select l.item_code, sum(greatest(l.need_qty - l.issued_qty - l.reserved_qty, 0)) "
            "from material_request_line l join material_request m on m.no = l.mr_no "
            "join material_requirement q on q.id = l.requirement_id "
            "where l.status = 'open' and m.status = 'open' and q.source_kind = 'mrp' and l.location_code = :loc "
            "group by l.item_code"
        ),
        {"loc": location},
    )
    return {str(r[0]): Decimal(r[1]) for r in rows if Decimal(r[1]) > 0}


def _make_rows(db: Session, run_id: int) -> list[dict[str, Any]]:
    rows = db.execute(
        text(
            "select item_code, item_name, level, planned_qty, need_date, order_by, uom, lead_days from mrp_line "
            "where run_id = :r and make_or_buy = 'make' and planned_qty > 0 order by level, item_code"
        ),
        {"r": run_id},
    ).mappings()
    return [
        {
            "item_code": str(r["item_code"]),
            "item_name": str(r["item_name"] or r["item_code"]),
            "level": int(r["level"]),
            "planned_qty": _q(r["planned_qty"]),
            "need_date": r["need_date"].isoformat(),
            "order_by": r["order_by"].isoformat() if r["order_by"] else None,
            "uom": str(r["uom"] or ""),
            "lead_days": int(r["lead_days"] or 0),
        }
        for r in rows
    ]


def release(db: Session, run_no: str, actor: Actor, *, today: date | None = None) -> dict[str, Any]:
    """Turn the buy lines into open material requirements at the run's place, with `basis='net'` (the plan has already
    counted stock, so the store check sets nothing aside in place of buying), then ask for the material request and
    propose the store check a storekeeper confirms. Make lines stay planned. A run is released once. Commits."""
    day = today or business_today()
    head = (
        db.execute(
            text("select id, no, status, parameters, released_at from mrp_run where no = :n for update"), {"n": run_no}
        )
        .mappings()
        .first()
    )
    if head is None:
        raise NoSuchRun(f"there is no MRP run {run_no}")
    if head["status"] == "released":
        when = head["released_at"].strftime("%d %b %Y") if head["released_at"] else "before"
        raise MrpError(f"{head['no']} was released on {when}: its requirements are already with the store")
    if head["status"] != "done":
        raise MrpError(f"{head['no']} was superseded by a later run: run MRP again and release that one")
    run_id = int(head["id"])
    parameters = head["parameters"] or {}
    location = parameters.get("location")
    if not location:
        raise MrpError(f"{head['no']} did not record its place: run MRP again")
    buys = db.execute(
        text(
            "select item_code, uom, planned_qty, net, need_date from mrp_line "
            "where run_id = :r and make_or_buy = 'buy' and planned_qty > 0 and net > 0 order by level, item_code"
        ),
        {"r": run_id},
    ).mappings()
    buy_lines = [dict(r) for r in buys]
    carried = _open_requirements(db, str(location))
    if not buy_lines:
        if not carried:
            raise MrpError(
                f"nothing is short in {head['no']}: every buy line is covered by stock, safety stock and the orders "
                "already coming, so there is nothing to release"
            )
        raise MrpError(
            f"nothing new is short in {head['no']}: every buy line is covered by stock, safety stock and the orders "
            f"already coming, and {count(len(carried), 'item')} from an earlier release still wait with the store "
            f"({', '.join(f'{i} {format_qty(q)}' for i, q in sorted(carried.items()))})."
        )
    import_id = db.execute(
        text(
            "insert into demand_import (source, files, loaded, already_loaded, rejected, imported_by) "
            "values (:s, '{}', :n, 0, 0, :by) returning id"
        ),
        {"s": f"MRP {head['no']}", "n": len(buy_lines), "by": actor.identity},
    ).scalar_one()
    for line in buy_lines:
        db.execute(
            text(
                "insert into material_requirement (source_kind, source_doc_no, line_key, item_code, qty, unit, "
                "base_qty, need_by, location_code, status, import_id, basis, mrp_run_id) "
                "values ('mrp', :doc, :key, :item, :qty, :unit, :qty, :need, :loc, 'open', :import, 'net', :run)"
            ),
            {
                "doc": head["no"],
                "key": line["item_code"],
                "item": line["item_code"],
                "qty": line["planned_qty"],
                "unit": line["uom"] or "NOS",
                "need": line["need_date"],
                "loc": location,
                "import": import_id,
                "run": run_id,
            },
        )
    db.execute(text("update mrp_run set status = 'released', released_at = now() where id = :i"), {"i": run_id})
    makes = _make_rows(db, run_id)
    audit.record(
        db,
        actor,
        "mrp.release",
        "mrp_run",
        head["no"],
        after={
            "requirements": [ln["item_code"] for ln in buy_lines],
            "carried_from_earlier_releases": {i: str(q) for i, q in sorted(carried.items())},
            "location": location,
            "make": [ln["item_code"] for ln in makes],
            "demand_import": import_id,
        },
    )
    db.commit()
    material.make_requests(db, actor, today=day)
    expected = f"{head['no']}/{location}"  # how make_requests names an MRP plan's request
    made = [
        str(r[0])
        for r in db.execute(
            text("select no from material_request where source_kind = 'mrp' and order_no = :o and status = 'open'"),
            {"o": expected},
        )
    ]
    checks: list[str] = []
    for no in made:
        try:
            proposed = stock_check.propose(db, actor, only_mr=no, today=day, trigger="event")
        except stock_check.StockCheckError as exc:  # the requirement is written: the store can check by hand
            raise MrpError(
                f"the requirements are with the store, but {no}'s check could not be proposed: {exc}"
            ) from None
        checks += [str(c["no"]) for c in proposed.checks]
    return {
        "material_requests": made,
        "checks": checks,
        "make": makes,
        "carried": {i: str(q) for i, q in sorted(carried.items())},
    }


# ---- master data the screens draw ----------------------------------------------------------------


def item_view(db: Session, code: str) -> dict[str, Any] | None:
    """One item: made or bought, its lead time, its smallest lot, its level, and its active bill of materials as a tree."""
    head = (
        db.execute(
            text(
                "select i.code, coalesce(i.name, i.code) as name, coalesce(i.base_uom, 'NOS') as uom, "
                "coalesce(i.make_or_buy, 'buy') as make_or_buy, coalesce(i.default_lead_days, 0) as lead_days, "
                "coalesce(i.lot_size_min, 0) as lot_size_min, coalesce(i.low_level_code, 0) as low_level "
                "from item i where i.code = :c"
            ),
            {"c": code},
        )
        .mappings()
        .first()
    )
    if head is None:
        return None
    return {
        "code": str(head["code"]),
        "name": str(head["name"]),
        "uom": str(head["uom"]),
        "make_or_buy": str(head["make_or_buy"]),
        "lead_days": int(head["lead_days"]),
        "lot_size_min": _q(head["lot_size_min"]),
        "low_level": int(head["low_level"]),
        "bom": _bom_tree(db, code),
    }


def _bom_tree(db: Session, code: str, seen: frozenset[str] = frozenset(), depth: int = 0) -> dict[str, Any] | None:
    """The active bill of materials of an item, nested: each component with its quantity per parent, its scrap and its
    own bill. A bill that comes round again stops rather than looping. A formula bill also says what one batch holds and
    the share of it the process turns into good output."""
    rows = db.execute(
        text(
            "select b.version, b.effective_from, b.effective_to, b.bom_type, b.batch_qty, b.yield_pct, "
            "l.component_item_code, coalesce(i.name, l.component_item_code) "
            "as component_name, l.qty_per, l.scrap_pct, l.uom, coalesce(i.make_or_buy, 'buy') as make_or_buy "
            "from bom b join bom_line l on l.bom_id = b.id "
            "left join item i on i.code = l.component_item_code "
            "where b.parent_item_code = :c and b.status = 'active' "
            "and b.version = (select max(b2.version) from bom b2 where b2.parent_item_code = b.parent_item_code "
            "and b2.status = 'active') "
            "order by l.line_no"
        ),
        {"c": code},
    ).mappings()
    found = [dict(r) for r in rows]
    if not found:
        return None
    seen = seen | {code}
    return {
        "parent_item_code": code,
        "version": int(found[0]["version"]),
        "effective_from": found[0]["effective_from"].isoformat(),
        "effective_to": found[0]["effective_to"].isoformat() if found[0]["effective_to"] else None,
        "bom_type": str(found[0]["bom_type"]),
        "batch_qty": _q(found[0]["batch_qty"]) if found[0]["batch_qty"] else None,
        "yield_pct": _q(found[0]["yield_pct"]),
        "level": depth,
        "lines": [
            {
                "item_code": str(r["component_item_code"]),
                "item_name": str(r["component_name"]),
                "qty_per": _q(r["qty_per"]),
                "uom": str(r["uom"] or ""),
                "scrap_pct": _q(r["scrap_pct"]),
                "make_or_buy": str(r["make_or_buy"]),
                "bom": _bom_tree(db, str(r["component_item_code"]), seen, depth + 1)
                if str(r["component_item_code"]) not in seen
                else None,
            }
            for r in found
        ],
    }


def boms(db: Session) -> list[dict[str, Any]]:
    """Every bill of materials with how many lines it has, newest version first per parent."""
    rows = db.execute(
        text(
            "select b.parent_item_code, coalesce(i.name, b.parent_item_code) as parent_name, b.version, b.status, "
            "b.effective_from, b.effective_to, b.bom_type, b.batch_qty, b.yield_pct, "
            "(select count(*) from bom_line l where l.bom_id = b.id) as lines "
            "from bom b left join item i on i.code = b.parent_item_code "
            "order by b.parent_item_code, b.version desc"
        )
    ).mappings()
    return [
        {
            "parent_item_code": str(r["parent_item_code"]),
            "parent_name": str(r["parent_name"]),
            "version": int(r["version"]),
            "status": str(r["status"]),
            "effective_from": r["effective_from"].isoformat(),
            "effective_to": r["effective_to"].isoformat() if r["effective_to"] else None,
            "bom_type": str(r["bom_type"]),
            "batch_qty": _q(r["batch_qty"]) if r["batch_qty"] else None,
            "yield_pct": _q(r["yield_pct"]),
            "lines": int(r["lines"]),
        }
        for r in rows
    ]
