"""Read the company's planning facts and persist the engine's replayable run.

The service revalidates the inputs at release and uses the existing net-demand
and store-check services in the release transaction.
"""

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime, time
from decimal import Decimal
from itertools import groupby
from typing import Any
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autonomy, autopilot, autopilot_policy, triggers
from p2p.formulas import mrp
from p2p.formulas.calendar import IST, BusinessCalendar, business_now, business_today
from p2p.masters import org
from p2p.mrp import buy_preview, exceptions, policy, quantities, release_guard, run_page
from p2p.platform import audit, notifications, numbering, permissions, reference, task_lifecycle, tenants
from p2p.platform.sod import Actor
from p2p.receiving.stock import stock_levels
from p2p.requests import demand_sources, drafts, material, replenishment, reservation, stock_check
from p2p.sourcing import route as buying_route

ZERO = Decimal(0)
RULE_VERSION = "mrp v6 (D65)"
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
    "and pl.status not in ('cancelled', 'received', 'closed', 'short_closed') "
    "and pl.promised_date is not null and pl.item_code is not null and s.qty > 0 and not (" + _PEGGED_SOURCE + ") "
    "order by s.po_no, s.po_line_no, coalesce(s.need_by, pl.need_by), s.request_no, s.request_line_no"
)


class MrpError(Exception):
    """The run cannot be made or released as asked."""


class Conflict(MrpError):
    def __init__(self, detail: str, code: str):
        super().__init__(detail)
        self.code = code


class NoSuchRun(MrpError):
    """There is no MRP run with that number."""


@dataclass(frozen=True)
class Incoming:
    """Acknowledged order-line supply still to come, or a requirement an earlier release is still buying: the item, how
    much, and the day it is expected."""

    item: str
    qty: Decimal
    promised: date
    ref: str
    source_type: str


# ---- reading -------------------------------------------------------------------------------------


def _open_orders(db: Session, plan: str | None = None, location: str | None = None) -> list[dict[str, Any]]:
    rows = db.execute(
        text(
            "select p.order_no, p.product_code, p.qty, p.need_by, p.location_code, p.project_code, exists ("
            "select 1 from material_requirement r where r.production_order_id = p.id "
            "and r.status in ('open', 'raised', 'fulfilled')) as components_accounted from production_order p "
            "where status = 'open' and (cast(:p as text) is null or order_no = :p) "
            "and (cast(:loc as text) is null or location_code = :loc) order by need_by, order_no"
        ),
        {"p": plan, "loc": location},
    ).mappings()
    return [dict(r) for r in rows]


def _orders(
    db: Session, plan: str | None, *, location: str | None = None, locations: set[str] | None = None
) -> list[dict[str, Any]]:
    orders = _open_orders(db, plan, location)
    if locations is not None:
        scoped = [row for row in orders if row["location_code"] in locations]
        if orders and not scoped:
            raise NoSuchRun("There is no open production order in your scope")
        orders = scoped
    if not orders:
        if plan:
            raise MrpError(f"there is no open production order {plan}: nothing to plan")
        if location:
            raise MrpError(f"There are no open production orders at {location}.")
        raise MrpError("there is nothing to plan: no open production order")
    return orders


def run_options(db: Session, user_id: int) -> dict[str, Any]:
    """List open orders and their places within the planner's grants."""
    orders = _open_orders(db)
    counts: dict[str, int] = {}
    for order in orders:
        loc = order["location_code"]
        counts[loc] = counts.get(loc, 0) + 1
    person = org.person_by_email(db, notifications.email_of(user_id))
    home = person.location if person else None
    places = [
        {"code": code, "name": name or code, "open_orders": counts.get(code, 0)}
        for code, name in db.execute(text("select code, name from location order by name, code"))
        if (code in counts or code == home) and permissions.can(db, user_id, "mrp.run", location=code)
    ]
    permitted = {place["code"] for place in places}
    return {
        "default_scope": "all",  # the sweep over every place below that has open orders
        "default_location": home if home in permitted else places[0]["code"] if len(places) == 1 else None,
        "locations": places,
        "orders": [
            {key: order[key] for key in ("order_no", "product_code", "need_by", "location_code")}
            for order in orders
            if order["location_code"] in permitted
        ],
    }


def _parts(db: Session, today: date) -> list[dict[str, Any]]:
    """Read only the selected versions and their complete component rows."""
    rows = db.execute(
        text("""
        select b.parent_item_code as parent, b.version, b.status, b.effective_from, b.effective_to,
               case when b.bom_type = 'formula' then b.batch_qty end as batch_qty, b.yield_pct,
               l.component_item_code as component, l.qty_per, l.scrap_pct, l.uom
        from bom b left join bom_line l on l.bom_id = b.id
        where b.status = 'active' and b.effective_from <= :day
          and (b.effective_to is null or b.effective_to >= :day)
        order by b.parent_item_code, b.version, l.line_no
        """),
        {"day": today},
    ).mappings()
    grouped = []
    for _, records in groupby(rows, key=lambda row: (row["parent"], row["version"])):
        group = list(records)
        found = {
            key: group[0][key]
            for key in ("parent", "version", "status", "effective_from", "effective_to", "batch_qty", "yield_pct")
        }
        found["parts"] = [
            {key: row[key] for key in ("component", "qty_per", "scrap_pct", "uom")}
            for row in group
            if row["component"] is not None
        ]
        grouped.append(found)
    return list(mrp.effective_boms(grouped, today).values())


def _items(db: Session, location: str) -> tuple[dict[str, mrp.ItemFacts], dict[str, str], set[str]]:
    """Every item's facts at the place: its unit, whether it is made or bought, its lead time there, its lot, its level."""
    rows = db.execute(
        text(
            "select i.code, coalesce(i.name, i.code) as name, coalesce(i.base_uom, 'NOS') as uom, "
            "coalesce(i.make_or_buy, 'buy') as make_or_buy, i.attributes, "
            "coalesce(il.lead_days_override, i.default_lead_days, 0) as lead_days, "
            "coalesce(i.lot_size_min, 0) as lot_size_min, coalesce(i.low_level_code, 0) as low_level, "
            "i.moq, i.base_uom, i.purchase_uom, i.pack_size, u.factor "
            "from item i left join item_location il on il.item_code = i.code and il.location_code = :loc"
            " left join uom_conversion u on u.item_code = i.code and u.from_uom = i.purchase_uom and u.to_uom = i.base_uom"
        ),
        {"loc": location},
    ).mappings()
    items: dict[str, mrp.ItemFacts] = {}
    names: dict[str, str] = {}
    whole: set[str] = set()
    for r in rows:
        code = str(r["code"])
        names[code] = str(r["name"])
        if quantities.whole_numbers_only(r["uom"], r["attributes"]):
            whole.add(code)
        minimum = Decimal(r["lot_size_min"])
        if r["make_or_buy"] == "buy" and r["moq"]:
            _, factor = drafts.purchase_unit(dict(r))
            minimum = max(minimum, Decimal(r["moq"]) * factor)
        items[code] = mrp.ItemFacts(
            code=code,
            uom=str(r["uom"]),
            make_or_buy=str(r["make_or_buy"]),
            lead_days=int(r["lead_days"]),
            lot_size_min=minimum,
            low_level=int(r["low_level"]),
        )
    return items, names, whole


def _stock(db: Session, location: str) -> dict[str, tuple[Decimal, Decimal]]:
    """Usable stock and the part still free for MRP (G4). Quarantine and blocked lots are outside stock_level."""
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
    return {str(r[0]): (Decimal(r[1]), max(Decimal(r[1]) - held.get(str(r[0]), ZERO), ZERO)) for r in rows}


def _supply(db: Session, location: str) -> list[Incoming]:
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
        remaining = ZERO
        for r in sources:
            left = max(Decimal(r["qty"]) - Decimal(r["received_qty"]), ZERO) * per
            off = min(left, taken)
            taken -= off
            left -= off
            remaining += left
        if remaining > 0:
            found.append(
                Incoming(
                    str(line["item_code"]),
                    mrp.quantity(remaining),
                    line["promised_date"],
                    f"{line['po_no']}/{line['po_line_no']}",
                    "purchase_order",
                )
            )
    for req in db.execute(
        text(
            "select l.item_code, l.need_by, l.need_qty, l.issued_qty, l.reserved_qty, m.no, l.line_no "
            "from material_request_line l join material_request m on m.no = l.mr_no "
            "join material_requirement q on q.id = l.requirement_id "
            "where l.status = 'open' and m.status = 'open' and q.source_kind = 'mrp' and l.location_code = :loc "
            "order by m.no, l.line_no"
        ),
        {"loc": location},
    ).mappings():
        left = max(Decimal(req["need_qty"]) - Decimal(req["issued_qty"]) - Decimal(req["reserved_qty"]), ZERO)
        if left > 0:  # what an earlier release is still buying for this place
            found.append(
                Incoming(
                    str(req["item_code"]),
                    mrp.quantity(left),
                    req["need_by"],
                    f"{req['no']}/{req['line_no']}",
                    "released_requirement",
                )
            )
    return found


def _current_firm(db: Session, location: str) -> list[dict[str, Any]]:
    rows = db.execute(
        text("""
        select * from (
            select distinct on (id) * from mrp_firm_order
            where location = :loc order by id, revision desc
        ) current_orders where status = 'firm' order by id
        """),
        {"loc": location},
    ).mappings()
    return [dict(row) for row in rows]


def _scope(db: Session, actor: Actor, action: str, location: str | None, *, hide: bool = False) -> None:
    if actor.kind == "user" and not permissions.can(db, int(actor.id), action, location=location):
        if hide and permissions.can_anywhere(db, int(actor.id), action):
            raise NoSuchRun("No MRP object at a location in your scope")
        raise permissions.refusal(action, location, None)


def _snapshot(db: Session, orders: list[dict[str, Any]], today: date) -> tuple[dict[str, Any], dict[str, str]]:
    location = str(orders[0]["location_code"])
    items, names, whole = _items(db, location)
    boms = _parts(db, today)
    firms = _current_firm(db, location)
    relevant = {row["product_code"] for row in orders}
    relevant.update(row["item_code"] for row in firms if row["source_type"] == "local_plan")
    by_parent = {row["parent"]: row for row in boms}
    pending = list(relevant)
    while pending:
        code = pending.pop()
        if code in items and items[code].make_or_buy == "make" and code in by_parent:
            children = {part["component"] for part in by_parent[code]["parts"]} - relevant
            relevant.update(children)
            pending.extend(children)
    items = {code: facts for code, facts in items.items() if code in relevant}
    calendar = reference.calendar_for_location(db, location)
    stock = _stock(db, location)
    safety = reservation.safety_stock(db, [(code, location) for code in items])
    policies = policy.resolved(db, location, today)
    applied = []
    for code in sorted(items):
        row = policies.get(code, policies[None])
        facts = {key: row[key] for key in (*policy.FIELDS, "revision")}
        if code in whole:
            facts["pack_qty"] = quantities.whole_pack(facts["qty_quantum"], facts["pack_qty"])
        applied.append({"item": code, **facts})
    linked = {(row["source_type"], row["source_ref"]): row for row in firms if row["source_type"] != "local_plan"}
    supplies = []
    for incoming in _supply(db, location):
        if incoming.item not in relevant:
            continue
        pinned = linked.get((incoming.source_type, incoming.ref))
        supplies.append(
            {
                "ref": incoming.ref,
                "item": incoming.item,
                "qty": incoming.qty,
                "due_on": incoming.promised,
                "source_type": incoming.source_type,
                "firm": pinned is not None,
                "firm_revision": pinned["revision"] if pinned else None,
            }
        )
    for row in firms:
        if row["source_type"] == "local_plan":
            supplies.append(
                {
                    "ref": row["source_ref"],
                    "item": row["item_code"],
                    "qty": row["qty"],
                    "due_on": row["due_on"],
                    "source_type": row["source_type"],
                    "firm": True,
                    "firm_revision": row["revision"],
                    "pegs": row["pegs"],
                }
            )
    production_firms = {ref: row for (kind, ref), row in linked.items() if kind == "production_order"}
    if production_firms:
        for row in _orders(db, None, location=location):
            pinned = production_firms.get(row["order_no"])
            if pinned is not None and row["product_code"] in relevant and pinned["item_code"] == row["product_code"]:
                supplies.append(
                    {
                        "ref": row["order_no"],
                        "item": row["product_code"],
                        "qty": row["qty"],
                        "due_on": row["need_by"],
                        "source_type": "production_order",
                        "firm": True,
                        "firm_revision": pinned["revision"],
                        "components_accounted": row["components_accounted"],
                    }
                )
    return {
        "business_date": today,
        "location": location,
        "calendar": {
            "working_weekdays": sorted(set(range(7)) - calendar.weekly_off),
            "holidays": sorted(calendar.holidays),
        },
        "items": [
            {**asdict(items[code]), "name": names[code], "whole_numbers_only": code in whole} for code in sorted(items)
        ],
        "demands": [
            {
                "ref": row["order_no"],
                "item": row["product_code"],
                "qty": quantities.round_up(row["qty"], row["product_code"] in whole),
                "need_on": row["need_by"],
                "project_code": row["project_code"],
                "components_accounted": row["components_accounted"],
            }
            for row in orders
        ],
        "boms": [row for row in boms if row["parent"] in relevant],
        "stock": [
            {"item": code, "on_hand": on_hand, "usable": free, "safety": safety.get((code, location), ZERO)}
            for code in sorted(items)
            for on_hand, free in [stock.get(code, (ZERO, ZERO))]
        ],
        "supply": sorted(supplies, key=lambda row: (row["item"], row["due_on"], row["ref"], row["source_type"])),
        "policy": applied,
    }, names


def _gate(db: Session, ref: str, snapshot: dict[str, Any], day: date) -> None:
    tenant = tenants.slug_of(str(db.get_bind().engine.url.database or ""))
    if tenant is None:
        raise MrpError("An MRP run requires a company database")
    versions = sorted({row["revision"] for row in snapshot["policy"]})
    now = business_now()
    if now.date() != day:
        now = datetime.combine(day, time(9), tzinfo=IST)
    decided = autopilot.may_do(
        db,
        tenant,
        "mrp.run",
        f"run:{ref}",
        subject={"type": "mrp_run", "ref": ref, "version": 1},
        facts={
            "location": snapshot["location"],
            "requires_erp": False,
            "rules": [{"ref": "mrp_policy", "version": version, "resolved": True} for version in versions],
        },
        now=now,
        attempt_key=str(uuid4()),
    )
    if decided.outcome != "allow":
        db.commit()  # Preserve the gate decision and any assigned task.
        raise Conflict(decided.reason, decided.reason_code)


# ---- the run ------------------------------------------------------------------------------------


def _q(value: Any) -> str:
    return str(mrp.quantity(Decimal(value or 0)))


def _line(row: dict[str, Any]) -> dict[str, Any]:
    """One stored line as the screens read it: quantities as strings, dates as ISO days."""
    old_result = {
        "need_on": row["need_date"].isoformat(),
        "reschedule_qty": _q(0),
        "release_qty": _q(0),
        "batches": _q(0),
        "disposition": "ready" if row["planned_qty"] else "no_new_supply",
        "policy_revision": None,
        "bom_version": None,
        "firm_refs": [],
        "supply_refs": [],
        "pegs": [],
    }
    return {
        **(row.get("planning_result") or old_result),
        "line_no": int(row["line_no"]),
        "item_code": str(row["item_code"]),
        "item_name": str(row["item_name"] or row["item_code"]),
        "level": int(row["level"]),
        "make_or_buy": str(row["make_or_buy"]),
        "pegged_parent": str(row["pegged_parent"]) if row["pegged_parent"] else None,
        "pegged_order_no": str(row["pegged_order_no"]) if row["pegged_order_no"] else None,
        "need_date": row["need_date"].isoformat(),
        "gross": _q(row["gross"]),
        "on_hand": _q(row["on_hand"]),
        "stock_used": _q(row["on_hand"]),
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
            "select l.*, link.request_no, link.check_no from mrp_line l "
            "left join lateral (select m.no as request_no, "
            "(select c.no from stock_check c where c.mr_no = m.no order by c.id desc limit 1) as check_no "
            "from material_requirement q join material_request_line ml on ml.requirement_id = q.id "
            "join material_request m on m.no = ml.mr_no where q.mrp_run_id = l.run_id "
            "and (q.mrp_line_no = l.line_no or (q.mrp_line_no is null and q.item_code = l.item_code)) "
            "order by q.id limit 1) link on true where l.run_id = :r order by l.line_no"
        ),
        {"r": run_id},
    ).mappings()
    return [_line(dict(r)) for r in rows]


def tree(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The lines nested under what pegged them, so the screen draws the explosion: the plan's products are the roots."""
    nodes = {r["line_no"]: {**r, "children": []} for r in rows}
    parents: dict[str, dict[str, Any]] = {}
    for row in rows:
        parents.setdefault(row["item_code"], nodes[row["line_no"]])
    roots: list[dict[str, Any]] = []
    for row in rows:
        parent = row["pegged_parent"]
        if parent and parent in parents:
            parents[parent]["children"].append(nodes[row["line_no"]])
        else:
            roots.append(nodes[row["line_no"]])
    return roots


def bom_tree(rows: Sequence[dict[str, Any]], snapshot: dict[str, Any]) -> dict[str, Any]:
    """Use the frozen BOMs so shared parts appear under each parent. Runs without a snapshot use their stored pegs."""
    results = {row["item_code"]: row for row in rows}
    items = {
        item["code"]: {"name": item.get("name") or item["code"], "make_or_buy": item["make_or_buy"], "children": []}
        for item in snapshot.get("items", [])
    }
    for code, row in results.items():
        item = items.setdefault(code, {"children": []})
        item.update(name=row["item_name"], make_or_buy=row["make_or_buy"], line_no=row["line_no"])
    if snapshot.get("boms"):
        for bom in snapshot["boms"]:
            parent = items.get(bom["parent"])
            if parent and parent["make_or_buy"] == "make":
                parent["children"] = list(
                    dict.fromkeys(p["component"] for p in bom["parts"] if p["component"] in items)
                )
    else:
        for code, row in results.items():
            parent = items.get(row["pegged_parent"])
            if parent and parent["make_or_buy"] == "make":
                parent["children"].append(code)
    children = {code for item in items.values() for code in item["children"]}
    roots = dict.fromkeys(demand["item"] for demand in snapshot.get("demands", []) if demand["item"] in items)
    roots.update(dict.fromkeys(code for code in results if code not in children))
    return {"roots": list(roots), "items": items}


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


def _require_local_mrp(db: Session, day: date) -> None:
    """A company whose ERP sends its own MRP results does not run MRP here: running it would net on top of the ERP's."""
    if autopilot_policy.stage_mode(db, "mrp", day) == "erp":
        raise Conflict(
            "This company's ERP plans material and sends its MRP results: MRP is not run or released here",
            "stage_conflict",
        )


def run(
    db: Session,
    actor: Actor,
    *,
    plan: str | None = None,
    location: str | None = None,
    today: date | None = None,
    locations: set[str] | None = None,
    automatic: bool = False,
    release_by_autopilot: bool = False,
    swept: bool = False,
) -> dict[str, Any]:
    """Run the plan through the bills of materials and store the result: supersedes the run before it, writes one
    `mrp_line` per item and audits `mrp.run`. With no place and no order it is the sweep over every place (`sweep`).
    Background callers set `automatic=True`. With `release_by_autopilot` (a run Autopilot started: requests/autoflow.py,
    the ERP sync) a clean run is released as if automatic release were on; the release guard's checks still decide.
    Commits."""
    if plan and location:
        raise MrpError("Choose either a place or a production order.")
    if not plan and not location:
        return sweep(
            db, actor, today=today, locations=locations, automatic=automatic, release_by_autopilot=release_by_autopilot
        )
    if location:
        if not swept:  # a place the sweep chose was scoped by its caller, as a run with no place always was
            _scope(db, actor, "mrp.run", location)
        if db.execute(text("select 1 from location where code = :loc"), {"loc": location}).scalar() is None:
            raise MrpError(f"There is no place called {location}.")
    day = today or business_today()
    _require_local_mrp(db, day)
    controls = release_guard.settings_in_force(db)
    if controls[release_guard.AUTO] == "true" or automatic or release_by_autopilot:
        autopilot_policy.lock_switch(db)
        controls = release_guard.settings_in_force(db)
    if release_by_autopilot:
        controls = {**controls, release_guard.AUTO: "true"}
    auto_release = controls[release_guard.AUTO] == "true"
    policy.lock(db)
    if auto_release:
        # Keep demand imports outside the plan and its release decision.
        db.execute(text("select pg_advisory_xact_lock(hashtext('store_check'))"))
    orders = _orders(db, plan, location=location, locations=locations)
    location = str(orders[0]["location_code"])
    snapshot, names = _snapshot(db, orders, day)
    no = _next_no(db, day)
    if automatic:
        _gate(db, no, snapshot, day)
    planning_error = None
    try:
        result = mrp.plan_with_details(snapshot)
    except (ValueError, OverflowError) as exc:
        if not auto_release:
            raise MrpError(str(exc)) from None
        planning_error = str(exc)
        result = mrp.PlanResult([], [])
    for line in result.lines:
        if any(
            line[key] >= quantities.STORED_QTY_LIMIT
            for key in ("gross", "on_hand", "incoming", "safety", "net", "planned_qty")
        ):
            raise MrpError(f"Planning {line['item_code']} exceeds the supported quantity limit.")
    versions = {row["parent"]: row["version"] for row in snapshot["boms"]}
    units = {item["code"]: item["uom"] for item in snapshot["items"]}
    last_import, last_change = db.execute(
        text("""
        select (select coalesce(max(id), 0) from demand_import), (select coalesce(max(id), 0) from demand_change)
        """)
    ).one()
    parameters = {
        "plan": plan,
        "today": day.isoformat(),
        "location": location,
        "orders": [
            {
                "order_no": row["ref"],
                "product_code": row["item"],
                "qty": _q(row["qty"]),
                "uom": units.get(row["item"]),
                "need_by": row["need_on"].isoformat(),
            }
            for row in snapshot["demands"]
        ],
        "bom_version": max(versions.values(), default=None),
        "boms": versions,
        "working_days_off": sorted(set(range(7)) - set(snapshot["calendar"]["working_weekdays"])),
        "receiving_buffer_days": snapshot["policy"][0]["receiving_buffer_workdays"] if snapshot["policy"] else 0,
        "rule": RULE_VERSION,
        "whole_unit_items": [item["code"] for item in snapshot["items"] if item["whole_numbers_only"]],
        "planning_failed": planning_error is not None,
        "last_demand_import": last_import,
        "last_demand_change": last_change,
    }
    superseded = db.execute(
        text("""
        update mrp_run set status = 'superseded' where status = 'done' and parameters->>'location' = :loc
        and (plan_no is null or cast(:plan as text) is null or plan_no = :plan) returning no
        """),
        {"loc": location, "plan": plan},
    ).all()
    for (run_no,) in superseded:
        task_lifecycle.reconcile(db, actor, subject_type="mrp_run", ref=run_no)
    head = (
        db.execute(
            text(
                "insert into mrp_run (no, plan_no, run_by, parameters, status, bom_version, input_snapshot) "
                "values (:no, :plan, :by, cast(:p as jsonb), 'done', :v, cast(:snapshot as jsonb)) returning id, run_at"
            ),
            {
                "no": no,
                "plan": plan,
                "by": int(actor.id) if actor.kind == "user" and actor.id.isdigit() else None,
                "p": _json(parameters),
                "snapshot": _json(snapshot),
                "v": parameters["bom_version"],
            },
        )
        .mappings()
        .one()
    )
    run_id = int(head["id"])
    for line in result.lines:
        db.execute(
            text("""
            insert into mrp_line (run_id, line_no, item_code, item_name, level, make_or_buy, pegged_parent,
                pegged_order_no, need_date, gross, on_hand, incoming, safety, net, planned_qty, uom, order_by,
                lead_days, planning_result)
            values (:run_id, :line_no, :item_code, :name, :level, :make_or_buy, :pegged_parent, :pegged_order_no,
                :need_on, :gross, :on_hand, :incoming, :safety, :net, :planned_qty, :uom, :order_by, :lead_days,
                cast(:planning_result as jsonb))
            """),
            {
                **line,
                "run_id": run_id,
                "name": names.get(line["item_code"]),
                "planning_result": _json(_line_result(line)),
            },
        )
    exceptions.store(db, run_id, location, result.exceptions)
    audit.record(
        db,
        actor,
        "mrp.run",
        "mrp_run",
        no,
        after={
            "plan": plan,
            "orders": [o["order_no"] for o in orders],
            "location": location,
            "lines": len(result.lines),
            "short": sum(1 for ln in result.lines if ln["net"] > 0),
            "make": sum(1 for ln in result.lines if ln["make_or_buy"] == "make"),
            "boms": versions,
            "rule": RULE_VERSION,
        },
    )
    decision, released = _guard_release(db, no, run_id, plan, snapshot, result.lines, controls, planning_error)
    db.commit()
    if released:
        # as a release by hand: under Autopilot the released lines are its demand, planned now, then checked
        _plan_autopilot_demand(db, released, location)
        _confirm_release_checks(db, released)
    return {
        "no": no,
        "location": location,
        "status": "released" if released else "done",
        "run_at": head["run_at"].isoformat(),
        "lines": lines(db, run_id),
        "exception_count": len(result.exceptions),
        "release_guard": {"status": decision.status, "reason": decision.reason},
        "material_requests": released["material_requests"] if released else [],
        "checks": released["checks"] if released else [],
        "store_checks": released["store_checks"] if released else [],
    }


REORDER_NOTE = (
    "Items at or below their reorder point are listed for information. MRP does not request them: "
    "the daily replenishment run does."
)


def sweep(
    db: Session,
    actor: Actor,
    *,
    today: date | None = None,
    locations: set[str] | None = None,
    automatic: bool = False,
    release_by_autopilot: bool = False,
) -> dict[str, Any]:
    """Plan every place with open production orders in one call: one run per place, each netted on that place's own
    stock and supply only, so release, supersede, firm orders and exceptions stay per place. A place that cannot be
    planned is reported and does not stop the others. A planner limited to some places sweeps only those.

    The result lists each place's run, the places that failed and, for information, the items at or below their reorder
    point at the places swept (never requested here). One place planned and none failed: the run's own result as well,
    so a single-place company reads the same answer as before. Nothing planned anywhere: the reason is raised."""
    day = today or business_today()
    _require_local_mrp(db, day)
    orders = _open_orders(db)
    places = sorted({str(o["location_code"]) for o in orders})
    if locations is not None:  # the API passes a planner's places, as for a run with no place before the sweep
        places = [p for p in places if p in locations]
    if not places:
        if orders:
            raise NoSuchRun("There is no open production order in your scope")
        raise MrpError("there is nothing to plan: no open production order")
    names = {
        str(r[0]): str(r[1] or r[0])
        for r in db.execute(text("select code, name from location where code = any(:p)"), {"p": places})
    }
    made: list[dict[str, Any]] = []
    failed: list[tuple[str, MrpError]] = []
    for place in places:
        try:
            made.append(
                run(
                    db, actor, location=place, today=day, automatic=automatic,
                    release_by_autopilot=release_by_autopilot, swept=True,
                )
            )  # fmt: skip
        except MrpError as exc:
            db.rollback()
            if isinstance(exc, Conflict) and exc.code == "stage_conflict":
                raise
            failed.append((place, exc))
    if not made:
        if len(failed) == 1:
            raise failed[0][1]
        raise MrpError(
            "MRP planned no place: " + "; ".join(f"{names.get(p) or p}: {str(e).rstrip('.')}" for p, e in failed) + "."
        )
    reorder = reorder_points(db, places)
    result: dict[str, Any] = {
        "sweep": {
            "places": [
                {"location": p, "location_name": names.get(p) or p} | _place_summary(made, failed, p) for p in places
            ],
            "planned": len(made),
            "failed": len(failed),
            "reorder_points": reorder,
            "reorder_note": REORDER_NOTE,
        }
    }
    audit.record(
        db, actor, "mrp.sweep", "mrp_run", ",".join(r["no"] for r in made),
        after={
            "date": day.isoformat(), "runs": [r["no"] for r in made],
            "failed": {p: str(e) for p, e in failed}, "reorder_points": len(reorder),
        },
    )  # fmt: skip
    db.commit()
    if len(made) == 1 and not failed:
        return {**made[0], **result}
    return result


def _place_summary(made: list[dict[str, Any]], failed: list[tuple[str, MrpError]], place: str) -> dict[str, Any]:
    """One place's line in the sweep: its run in short, or why it could not be planned."""
    for found in made:
        if found["location"] == place:
            lines = found["lines"]
            return {
                "outcome": "planned",
                "no": found["no"],
                "status": found["status"],
                "lines": len(lines),
                "short": sum(1 for ln in lines if ln["make_or_buy"] != "make" and Decimal(ln["net"]) > 0),
                "make": sum(1 for ln in lines if ln["make_or_buy"] == "make" and Decimal(ln["net"]) > 0),
                "exception_count": found["exception_count"],
                "release_guard": found["release_guard"],
                "material_requests": found["material_requests"],
            }
    reason = next(e for p, e in failed if p == place)
    return {"outcome": "failed", "detail": str(reason), "code": getattr(reason, "code", "invalid_planning_facts")}


def reorder_points(db: Session, places: Sequence[str]) -> list[dict[str, Any]]:
    """Read only: the stocked items at each place at or below their reorder point that nothing yet covers. The daily
    replenishment run owns the requests for them; MRP only shows them."""
    found = []
    for place in places:
        for line in stock_levels(db, location=place):
            if line.policy in (None, "none") or line.status not in replenishment.NEEDS_ORDER:
                continue
            found.append(
                {
                    "location": line.location_code,
                    "location_name": line.location_name,
                    "item_code": line.item_code,
                    "item_name": line.item_name,
                    "uom": line.uom,
                    "free": _q(line.free),
                    "reorder_point": _q(line.reorder_point) if line.reorder_point is not None else None,
                    "on_order": _q(line.on_order),
                    "status": line.status,
                }
            )
    return found


def _guard_release(
    db: Session,
    no: str,
    run_id: int,
    plan: str | None,
    snapshot: dict[str, Any],
    planned: list[dict[str, Any]],
    controls: dict[str, str],
    planning_error: str | None,
) -> tuple[release_guard.Decision, dict[str, Any] | None]:
    released = None
    if controls[release_guard.AUTO] != "true":
        decision = release_guard.Decision("manual", "Release by hand. Automatic MRP release is off.")
    elif planning_error:
        decision = release_guard.held(planning_error.rstrip(".") + ". Fix the planning data and run MRP again.")
    elif autonomy.switch_is_on(db):
        decision = release_guard.held("the emergency stop is on.")
    else:
        decision = release_guard.check(db, run_id, plan, snapshot, planned, controls)
        if decision.status == "released":
            try:
                with db.begin_nested():
                    result = release(db, no, autopilot.ACTOR, today=snapshot["business_date"], commit=False)
                    if autonomy.switch_is_on(db):
                        raise MrpError("The emergency stop is on")
                released = result
            except (MrpError, stock_check.StockCheckError) as exc:
                decision = release_guard.held(f"{str(exc).rstrip('.')}. Review the plan before release.")
    audit.record(
        db, autopilot.ACTOR, release_guard.ACTION, "mrp_run", no,
        after={"status": decision.status, "location": snapshot["location"], "settings": controls},
        reason=decision.reason, rule_version=release_guard.RULE,
    )  # fmt: skip
    return decision, released


def _line_result(line: dict[str, Any]) -> dict[str, Any]:
    quantities = ("reschedule_qty", "planned_qty", "release_qty", "batches")
    return {
        **{key: _q(line[key]) for key in quantities},
        **{
            key: line[key]
            for key in ("need_on", "disposition", "policy_revision", "bom_version", "firm_refs", "supply_refs")
        },
        "pegs": [{**peg, "qty": _q(peg["qty"])} for peg in line["pegs"]],
        "claims": [{**claim, "qty": _q(claim["qty"])} for claim in line["claims"]],
        "first_need_on": line["first_need_on"],
        "usable_on_hand": _q(line["usable_on_hand"]) if line["usable_on_hand"] is not None else None,
        "minimum_lot_applied": _q(line["minimum_lot_applied"]) if line["minimum_lot_applied"] is not None else None,
    }


def _json(value: Any) -> str:
    return json.dumps(value, default=str, sort_keys=True)


# ---- reading a run back for the screen -----------------------------------------------------------


def _guard_view(row: Any) -> dict[str, str] | None:
    return {"status": row["guard_status"], "reason": row["guard_reason"]} if row["guard_reason"] else None


def runs(db: Session, actor: Actor | None = None) -> list[dict[str, Any]]:
    """The runs newest first: what each covered, how many lines, how many of them short, and whether it was released."""
    rows = db.execute(
        text("""
        select r.no, r.run_at, r.status, r.released_at, r.parameters, coalesce(p.display_name, 'the system') as by,
            g.reason as guard_reason, g.after->>'status' as guard_status,
            (select count(*) from mrp_line l where l.run_id = r.id) as lines,
            (select count(*) from mrp_line l where l.run_id = r.id and l.net > 0) as short,
            (select count(*) from mrp_line l where l.run_id = r.id and l.make_or_buy = 'make') as make
        from mrp_run r left join user_profile p on p.user_id = r.run_by
        left join audit_event g on g.entity = 'mrp_run' and g.entity_id = r.no and g.action = :guard
        order by r.run_at desc, r.no desc
        """),
        {"guard": release_guard.ACTION},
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
            "release_guard": _guard_view(r),
            "released_at": r["released_at"].isoformat() if r["released_at"] else None,
        }
        for r in rows
        if actor is None
        or actor.kind != "user"
        or permissions.can(db, int(actor.id), "mrp.run", location=r["parameters"].get("location"))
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


def _trigger_mode(db: Session) -> str:
    level = db.execute(
        text("select level from autonomy_setting where decision_type = :decision"),
        {"decision": triggers.DECISION},
    ).scalar()
    return "automatic" if level == "auto" else "manual"


def _release_event(db: Session, run_no: str) -> dict[str, Any]:
    row = (
        db.execute(
            text("""
        select a.actor_type, a.actor_id, a.after->'checks' as checks,
               coalesce(p.display_name, o.name) as person_name
        from audit_event a
        left join user_profile p on a.actor_type = 'user' and p.user_id::text = replace(a.actor_id, 'user:', '')
        left join org_user o on a.actor_type = 'user' and o.code = a.actor_id
        where a.entity = 'mrp_run' and a.entity_id = :no and a.action = 'mrp.release'
        order by a.id desc limit 1
        """),
            {"no": run_no},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else {}


def _release_actor(event: dict[str, Any]) -> dict[str, str] | None:
    if not event:
        return None
    kind, actor_id = event["actor_type"], event["actor_id"]
    if kind in {"service", "rule"} and actor_id.split(".")[0] == autopilot.ACTOR.id:
        return {"kind": "autopilot", "name": "Autopilot"}
    return {"kind": kind, "name": (event["person_name"] or "Former user") if kind == "user" else "System"}


def _store_checks(db: Session, checks: list[str]) -> list[dict[str, Any]]:
    if not checks:
        return []
    # The plan tracker also prefers an active Store role holder at the request's location.
    rows = db.execute(
        text("""
        select c.no, c.status, store.name as owner
        from stock_check c join material_request m on m.no = c.mr_no
        left join lateral (
            select o.name from org_user_role r join org_user o on o.code = r.user_code
            where lower(r.role) = 'store' and coalesce(o.active, true)
            order by (o.location_code is not distinct from m.location_code) desc, o.code limit 1
        ) store on true
        where c.no = any(:checks) order by c.id
        """),
        {"checks": checks},
    ).mappings()
    return [dict(row) for row in rows]


def run_detail(db: Session, run_no: str, actor: Actor | None = None) -> dict[str, Any]:
    """One run with the figures it used, its lines and the explosion tree; what its release made, once it was released."""
    head = (
        db.execute(
            text("""
            select r.id, r.no, r.run_at, r.status, r.parameters, r.input_snapshot, r.released_at, r.release_result,
                coalesce(p.display_name, 'the system') as by, g.reason as guard_reason, g.after->>'status' as guard_status,
                r.run_by, g.after->'settings'->>:limit as guard_limit,
                (select l.name from location l where l.code = r.parameters->>'location') as location_name
            from mrp_run r left join user_profile p on p.user_id = r.run_by
            left join audit_event g on g.entity = 'mrp_run' and g.entity_id = r.no and g.action = :guard
            where r.no = :n
            """),
            {"n": run_no, "guard": release_guard.ACTION, "limit": release_guard.VALUE},
        )
        .mappings()
        .first()
    )
    if head is None:
        raise NoSuchRun(f"there is no MRP run {run_no}")
    parameters = head["parameters"] or {}
    if actor is not None:
        _scope(db, actor, "mrp.run", parameters.get("location"), hide=True)
    snapshot = head["input_snapshot"] or {}
    stored = lines(db, int(head["id"]))
    requests, checks = _release_links(db, int(head["id"]))
    event = _release_event(db, run_no) if head["released_at"] else {}
    released_by = _release_actor(event)
    result = head["release_result"] or {}
    released_checks = result.get("checks", event.get("checks"))
    trigger_mode = result.get("trigger_mode")
    if trigger_mode is None:
        trigger_mode = "automatic" if released_by and released_by["kind"] == "autopilot" else _trigger_mode(db)
    page = _page(db, head, snapshot, stored, requests)
    return {
        "no": str(head["no"]),
        "run_at": head["run_at"].isoformat(),
        "status": str(head["status"]),
        "by": str(head["by"]),
        "parameters": head["parameters"] or {},
        "released_at": head["released_at"].isoformat() if head["released_at"] else None,
        "released_by": released_by,
        "release_guard": _guard_view(head),
        "trigger_mode": trigger_mode,
        "material_requests": requests,
        "checks": checks,
        "store_checks": _store_checks(db, checks if released_checks is None else released_checks),
        "lines": stored,
        "tree": tree(stored),
        "bom_tree": bom_tree(stored, snapshot),
        "business_date": snapshot.get("business_date") or parameters.get("today"),
        "policy_revisions": {row["item"]: row["revision"] for row in snapshot.get("policy", [])},
        "bom_versions": parameters.get("boms", {}),
        "exception_count": exceptions.count_for(db, int(head["id"])),
        **page,
    }


def _page(
    db: Session, head: Any, snapshot: dict[str, Any], stored: list[dict[str, Any]], requests: list[str]
) -> dict[str, Any]:
    """The run page's own reading: each buy line's estimate, route, likely suppliers and last price (added to the line),
    how the run started, why it waits, its orders, a summary from the figures and what its release led to."""
    parameters = head["parameters"] or {}
    location = str(parameters.get("location") or "")
    on = date.fromisoformat(str(snapshot.get("business_date") or parameters.get("today") or business_today()))
    try:
        buying = buy_preview.preview(db, snapshot, stored, location) if snapshot else buy_preview.Buying({}, [])
    except buying_route.RouteError:  # no buying route rule in force: the page shows the run without routes
        buying = buy_preview.Buying({}, [])
    for line in stored:
        line.update(buying.lines.get(line["line_no"], {}))
    figures = buying.summary()
    rule = buying_route.rule_for(db, None, on) if buying.lines else None
    place = str(head["location_name"] or location)
    return {
        "location_name": place,
        "started": run_page.started(head["run_by"], str(head["by"])),
        "hold": run_page.hold(head["guard_status"], head["guard_reason"], head["guard_limit"], buying.total()),
        "buying": figures,
        "run_orders": run_page.orders(db, parameters, stored, buying),
        "summary": run_page.summary(
            place,
            stored,
            buying,
            rule.reorder_within_days if rule else None,
            buy_preview.rupees(rule.reorder_below) if rule else None,
        ),
        "downstream": run_page.downstream(db, requests),
        "demand_import": run_page.demand_import(db, parameters.get("last_demand_import")),
        "controls": run_page.controls(db, head["guard_limit"], on, buying.total()),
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
            "where run_id = :r and make_or_buy = 'make' and planned_qty > 0 order by line_no"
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


def _run_header(db: Session, run_no: str, *, lock: bool = False) -> dict[str, Any]:
    query = (
        text("select * from mrp_run where no = :n for update") if lock else text("select * from mrp_run where no = :n")
    )
    head = db.execute(query, {"n": run_no}).mappings().first()
    if head is None:
        raise NoSuchRun(f"There is no MRP run {run_no}")
    return dict(head)


def run_header(db: Session, run_no: str, actor: Actor, action: str, *, lock: bool = False) -> dict[str, Any]:
    head = _run_header(db, run_no, lock=lock)
    _scope(db, actor, action, head["parameters"].get("location"), hide=True)
    return head


def _revalidate(db: Session, head: dict[str, Any], day: date) -> dict[str, Any]:
    snapshot: dict[str, Any] | None = head["input_snapshot"]
    if head["status"] == "superseded":
        raise Conflict("This run was superseded by a later run", "stale_run")
    if head["parameters"].get("planning_failed"):
        raise Conflict("Fix the planning data and run MRP again before releasing shortages", "invalid_planning_facts")
    if (
        head["status"] != "done"
        or not snapshot
        or head["parameters"].get("rule") != RULE_VERSION
        or snapshot["business_date"] != day.isoformat()
    ):
        raise Conflict("Run MRP again before using this plan", "stale_run")
    try:
        live, _ = _snapshot(db, _orders(db, head["plan_no"], location=snapshot["location"]), day)
    except MrpError as exc:
        raise Conflict("Demand changed since this run", "stale_run") from exc
    if snapshot != json.loads(_json(live)):
        raise Conflict("Planning inputs changed since this run. Run MRP again", "stale_run")
    return snapshot


def _requirements(db: Session, actor: Actor, head: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not rows:
        return []
    whole_items = {item["code"] for item in head["input_snapshot"]["items"] if item.get("whole_numbers_only")}
    ready = [(line, quantities.release_pegs(line["pegs"], line["item_code"] in whole_items)) for line in rows]
    import_id = demand_sources.opening(db, actor, f"MRP {head['no']}", sum(len(pegs) for _, pegs in ready))
    released = []
    for line, pegs in ready:
        refs = []
        for peg_no, peg, qty in pegs:
            ref = f"{line['line_no']}/{peg_no}"
            demand_sources.record(
                db,
                import_id=import_id,
                source_kind="mrp",
                source_doc_no=head["no"],
                line_key=ref,
                requirement_kind="stock",
                item_code=line["item_code"],
                qty=qty,
                unit=line["uom"],
                base_qty=qty,
                need_by=date.fromisoformat(peg.get("need_on", line["need_on"])),
                location_code=head["parameters"]["location"],
                basis="net",
                project_code=peg["project_code"],
                mrp_run_id=head["id"],
                mrp_line_no=line["line_no"],
                mrp_demand_ref=peg["demand_ref"],
            )
            refs.append(demand_sources.key("mrp", head["no"], ref))
        released.append({"line_no": line["line_no"], "demand_refs": refs})
    return released


def release(
    db: Session,
    run_no: str,
    actor: Actor,
    *,
    today: date | None = None,
    idempotent: bool = False,
    commit: bool = True,
) -> dict[str, Any]:
    """Release each BUY line through the existing net-demand and store-check services."""
    day = today or business_today()
    _require_local_mrp(db, day)
    policy.lock(db)
    head = _run_header(db, run_no, lock=True)
    if head["status"] == "released":
        if not idempotent:
            when = head["released_at"].strftime("%d %b %Y") if head["released_at"] else "before"
            raise MrpError(f"{run_no} was released on {when}: its requirements are already with the store")
        if head["release_result"] is not None:
            result = dict(head["release_result"])
            if "store_checks" not in result:
                result["store_checks"] = _store_checks(db, result["checks"])
            return result
        requests, checks = _release_links(db, head["id"])
        return {
            "material_requests": requests,
            "checks": checks,
            "store_checks": _store_checks(db, checks),
            "make": _make_rows(db, head["id"]),
            "carried": {},
            "released": [],
            "held": [],
        }
    snapshot = _revalidate(db, head, day)
    stored = lines(db, head["id"])
    held = [{"line_no": line["line_no"], "code": "fence"} for line in stored if line["disposition"] == "held_by_fence"]
    buys = [line for line in stored if Decimal(line["release_qty"]) > 0]
    makes = _make_rows(db, head["id"])
    if not buys and not held and not makes and not any(line["firm_refs"] for line in stored):
        raise MrpError("Nothing is short in this run: there is nothing to release")
    carried = _open_requirements(db, snapshot["location"])
    released = _requirements(db, actor, head, buys)
    made = material.make_requests(db, actor, today=day, only_mrp_run=head["id"], commit=False) if released else []
    checks = [
        str(check["no"])
        for no in made
        for check in stock_check.propose(db, actor, only_mr=no, today=day, trigger="event", commit=False).checks
    ]
    result = {
        "material_requests": made,
        "checks": checks,
        "store_checks": _store_checks(db, checks),
        "trigger_mode": _trigger_mode(db),
        "make": makes,
        "carried": {item: str(qty) for item, qty in sorted(carried.items())},
        "released": released,
        "held": held,
    }
    db.execute(
        text("""
        update mrp_run set status = 'released', released_at = now(), release_result = cast(:result as jsonb)
        where id = :id
        """),
        {"id": head["id"], "result": _json(result)},
    )
    task_lifecycle.reconcile(db, actor, subject_type="mrp_run", ref=run_no)
    audit.record(db, actor, "mrp.release", "mrp_run", run_no, after={**result, "location": snapshot["location"]})
    if commit:
        db.commit()
        _plan_autopilot_demand(db, result, snapshot["location"])
        _confirm_release_checks(db, result)
    return result


def _plan_autopilot_demand(db: Session, result: dict[str, Any], location: str) -> None:
    """With Autopilot on, released lines wait as its demand: run its planning step now, as an ERP import does."""
    tenant = tenants.slug_of(str(db.get_bind().engine.url.database or ""))
    if not tenant or result["checks"] or not result["material_requests"]:
        return
    from p2p.requests import demand_list  # noqa: PLC0415 - demand_list reaches back into the material services

    policy_now = autopilot_policy.policy_in_force(db, business_today())
    if not policy_now.enabled or policy_now.mrp_mode != "local":
        return
    resumed = demand_list.process_planning(db, tenant, now=business_now(), location=location)
    db.commit()
    if resumed:
        proposed = stock_check.propose(db, tenant=tenant, mr_nos=sorted(set(resumed)), trigger="event")
        result["checks"] = [str(check["no"]) for check in proposed.checks]
        result["store_checks"] = _store_checks(db, result["checks"])


def _confirm_release_checks(db: Session, result: dict[str, Any]) -> None:
    checks = result["checks"]
    tenant = tenants.slug_of(str(db.get_bind().engine.url.database or ""))
    if tenant and checks and stock_check.confirm_by_autopilot(db, tenant, checks):
        result["store_checks"] = _store_checks(db, checks)  # some were confirmed by Autopilot just now


_FIRM_FIELDS = (
    "id",
    "revision",
    "item_code",
    "location",
    "qty",
    "uom",
    "due_on",
    "source_type",
    "source_ref",
    "status",
)


def _firm_result(row: Any) -> dict[str, Any]:
    return {**{key: row[key] for key in _FIRM_FIELDS}, "qty": _q(row["qty"]), "due_on": row["due_on"].isoformat()}


def firm(
    db: Session,
    actor: Actor,
    run_no: str,
    line_no: int,
    *,
    reason: str,
    key: str,
    today: date,
) -> dict[str, Any]:
    policy.lock(db)
    head = run_header(db, run_no, actor, "mrp.firm", lock=True)
    key = key.strip()
    if not reason.strip() or not key:
        raise MrpError("Give a reason and an Idempotency-Key")
    previous = (
        db.execute(
            text("""
        select * from mrp_firm_order where run_no = :run and line_no = :line and revision = 1
        """),
            {"run": run_no, "line": line_no},
        )
        .mappings()
        .first()
    )
    if previous:
        if previous["request_key"] == key and previous["reason"] == reason:
            return _firm_result(previous)
        raise Conflict("This line already has a firm order", "firm_conflict")
    if autopilot_policy.stage_mode(db, "mrp", today) != "local":
        raise Conflict("Firming requires local MRP", "stage_conflict")
    snapshot = _revalidate(db, head, today)
    line = next((row for row in lines(db, head["id"]) if row["line_no"] == line_no), None)
    if line is None:
        raise NoSuchRun("There is no such MRP line")
    qty = Decimal(line["planned_qty"])
    source_type, source_ref = "local_plan", f"{run_no}/{line_no}"
    due = _receipt_date(snapshot, line)
    if not qty:
        # A covered line can pin one identified purchase order, without adding supply.
        sources = [
            row
            for row in snapshot["supply"]
            if row["ref"] in line["supply_refs"] and row["source_type"] == "purchase_order" and not row["firm"]
        ]
        if len(sources) != 1 or len(line["supply_refs"]) != 1 or not Decimal(line["incoming"]):
            raise Conflict("This line has no new supply to firm or single acknowledged order to pin", "firm_conflict")
        chosen = sources[0]
        source_type, source_ref = chosen["source_type"], chosen["ref"]
        qty, due = Decimal(chosen["qty"]), date.fromisoformat(chosen["due_on"])
        prior = db.execute(
            text("""
            select id from mrp_firm_order where source_type = :kind and source_ref = :ref
            order by revision desc limit 1
            """),
            {"kind": source_type, "ref": source_ref},
        ).first()
        if prior is not None:
            raise Conflict("This order already has a firm order record", "firm_conflict")
    row = (
        db.execute(
            text("""
        insert into mrp_firm_order (revision, item_code, location, qty, uom, due_on, source_type,
            source_ref, status, reason, actor, run_no, line_no, request_key, pegs)
        values (1, :item_code, :location, :qty, :uom, :due, :source_type, :ref, 'firm',
            :reason, :actor, :run, :line_no, :key, cast(:pegs as jsonb))
        returning *
        """),
            {
                **line,
                "location": snapshot["location"],
                "qty": qty,
                "source_type": source_type,
                "due": due,
                "ref": source_ref,
                "reason": reason,
                "actor": actor.identity,
                "run": run_no,
                "key": key,
                "pegs": _json(line["pegs"]),
            },
        )
        .mappings()
        .one()
    )
    result = _firm_result(row)
    audit.record(db, actor, "mrp.firm", "mrp_firm_order", row["id"], after=result, reason=reason)
    db.commit()
    return result


def _receipt_date(snapshot: dict[str, Any], line: dict[str, Any]) -> date:
    calendar = snapshot["calendar"]
    days = next(row["receiving_buffer_workdays"] for row in snapshot["policy"] if row["item"] == line["item_code"])
    return mrp.offset(
        date.fromisoformat(line["need_on"]),
        days,
        BusinessCalendar(
            frozenset(date.fromisoformat(day) for day in calendar["holidays"]),
            frozenset(set(range(7)) - set(calendar["working_weekdays"])),
        ),
    )


def revise_firm(
    db: Session,
    actor: Actor,
    firm_id: int,
    *,
    revision: int,
    qty: Decimal,
    due_on: date,
    status: str,
    reason: str,
    today: date,
) -> dict[str, Any]:
    policy.lock(db)
    current = (
        db.execute(
            text("""
        select * from mrp_firm_order where id = :id order by revision desc limit 1
        """),
            {"id": firm_id},
        )
        .mappings()
        .first()
    )
    if current is None:
        raise NoSuchRun("There is no such firm order")
    _scope(db, actor, "mrp.firm", current["location"], hide=True)
    if current["revision"] != revision:
        raise Conflict("Reload the current firm revision before editing", "stale_revision")
    if autopilot_policy.stage_mode(db, "mrp", today) != "local":
        raise Conflict("Firm orders require local MRP", "stage_conflict")
    if current["source_type"] != "local_plan" and (qty != current["qty"] or due_on != current["due_on"]):
        raise Conflict("Change the date or quantity through the source order", "source_conflict")
    reason = reason.strip()
    if not reason or status not in {"firm", "unfirmed"}:
        raise MrpError("Give a reason and a valid firm status")
    qty = policy.decimal(qty, positive=True)
    if status == "firm" and current["source_type"] == "local_plan":
        items, _, whole = _items(db, current["location"])
        item = items[current["item_code"]]
        if item.uom != current["uom"]:
            raise Conflict("The planning unit has changed. Create a new plan", "source_conflict")
        qty = quantities.round_up(qty, item.code in whole)
        bom = next((row for row in _parts(db, today) if row["parent"] == item.code), None)
        if item.make_or_buy == "make" and bom and bom["batch_qty"] is not None:
            good = mrp.quantity(Decimal(bom["batch_qty"]) * Decimal(bom["yield_pct"]) / 100)
            if not good or qty % good:
                raise MrpError("Firm quantity must be a whole number of good batches")
    row = (
        db.execute(
            text("""
        insert into mrp_firm_order (id, revision, item_code, location, qty, uom, due_on, source_type,
            source_ref, status, reason, actor, run_no, line_no, pegs)
        values (:id, :revision, :item_code, :location, :qty, :uom, :due_on, :source_type, :source_ref,
            :status, :reason, :actor, :run_no, :line_no, cast(:pegs as jsonb))
        returning *
        """),
            {
                **current,
                "revision": revision + 1,
                "qty": qty,
                "due_on": due_on,
                "status": status,
                "reason": reason,
                "actor": actor.identity,
                "pegs": _json(current["pegs"]),
            },
        )
        .mappings()
        .one()
    )
    result = _firm_result(row)
    audit.record(
        db,
        actor,
        "mrp.firm.revise",
        "mrp_firm_order",
        firm_id,
        before=_firm_result(current),
        after=result,
        reason=reason,
    )
    db.commit()
    return result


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
        "bom": _bom_tree(db, code, business_today()),
    }


def _bom_tree(
    db: Session, code: str, today: date, seen: frozenset[str] = frozenset(), depth: int = 0
) -> dict[str, Any] | None:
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
            "where b.parent_item_code = :c and b.status = 'active' and b.effective_from <= :day "
            "and (b.effective_to is null or b.effective_to >= :day) "
            "and b.version = (select max(b2.version) from bom b2 where b2.parent_item_code = b.parent_item_code "
            "and b2.status = 'active' and b2.effective_from <= :day "
            "and (b2.effective_to is null or b2.effective_to >= :day)) "
            "order by l.line_no"
        ),
        {"c": code, "day": today},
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
                "bom": _bom_tree(db, str(r["component_item_code"]), today, seen, depth + 1)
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
