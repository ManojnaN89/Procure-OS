"""Sales orders, the main demand: each line is routed by how its product is fulfilled (`item.make_or_buy`).

- `make`: a production order (`production_order.source` sales_order, numbered by the `production_order` series) that the
  MRP run here explodes through the bill of materials. When the company's ERP sends production orders (an ERP profile,
  `platform/erp_mode.py`), none is made here: the ERP sends it, and the line is only marked `make`. An open production
  order already loaded for the same product and sales order (its reason or sales order names it) is used, never doubled.
- `buy`: a material requirement for the product itself at the line's place (`stock` for a stocked item, else
  `non_stock`), so the store check nets free stock and buys only the shortfall.
- `subcontract`: a requirement of kind `subcontract` for the product, netted like a stock buy; the item's subcontractor
  is its single source (sourcing/route.py), so the request it leads to is bought from that firm by the line's need-by.

`product_demand.route` records the route. A later change or cancel of the line reaches what it made through
requests/demand_changes.py (rule Q21). Every write is audited; the caller commits.
"""

from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.mrp import quantities
from p2p.platform import audit, erp_mode, numbering
from p2p.platform.sod import Actor
from p2p.requests import demand_sources

QTY = Decimal("0.0001")
ROUTES = ("make", "buy", "subcontract")

_ITEMS = """
    select i.code, coalesce(i.make_or_buy, 'buy') as route, i.subcontractor_code, i.base_uom, i.attributes,
           coalesce(i.subcontract_lead_days, i.default_lead_days) as lead_days
    from item i where i.code = any(:codes)
"""


@dataclass
class Routed:
    """What one sales order line became, for the import report."""

    order_no: str
    product_code: str
    location_code: str
    route: str
    made: str | None  # the production order made or found, or the requirement's key
    note: str

    def view(self) -> dict[str, Any]:
        return asdict(self)


def base_qty(item: dict[str, Any], qty: Decimal) -> Decimal:
    """A quantity in the item's own unit, rounded up to whole pieces where the item is counted."""
    whole = quantities.whole_numbers_only(item["base_uom"], item["attributes"])
    return quantities.round_up(Decimal(qty), whole).quantize(QTY)


def items(db: Session, codes: list[str]) -> dict[str, dict[str, Any]]:
    return {str(r["code"]): dict(r) for r in db.execute(text(_ITEMS), {"codes": sorted(set(codes))}).mappings()}


def route_lines(db: Session, actor: Actor, records: list[dict[str, Any]], *, import_id: int) -> list[Routed]:
    """Route the sales order lines just loaded (`product_demand` rows with their ids). The caller commits."""
    lines = [r for r in records if r.get("status") != "cancelled"]
    if not lines:
        return []
    facts = items(db, [r["product_code"] for r in lines])
    kinds = demand_sources.item_kinds(db, list(facts))
    erp_sends_orders = erp_mode.has_erp(db)
    today = business_today()
    out: list[Routed] = []
    for rec in lines:
        item = facts[rec["product_code"]]
        route = str(item["route"])
        if route == "make":
            routed = _make(db, actor, rec, import_id, today, erp_sends_orders)
        else:
            stocked = "stock" if kinds.get(item["code"]) == "stock" else "non_stock"
            kind = "subcontract" if route == "subcontract" else stocked
            routed = _requirement(db, rec, item, kind, import_id)
        db.execute(text("update product_demand set route = :r where id = :i"), {"r": route, "i": rec["id"]})
        audit.record(
            db, actor, "sales_order.route", "product_demand", rec["id"],
            after={"order_no": rec["doc_no"], "product": rec["product_code"], **routed.view()}, reason=routed.note,
        )  # fmt: skip
        out.append(routed)
    return out


def _make(
    db: Session, actor: Actor, rec: dict[str, Any], import_id: int, today: date, erp_sends_orders: bool
) -> Routed:
    so, product, place = rec["doc_no"], rec["product_code"], rec["location_code"]

    def routed(made: str | None, note: str) -> Routed:
        return Routed(so, product, place, "make", made, note)

    if erp_sends_orders:
        return routed(None, "Made in-house: the ERP sends the production order for this line.")
    found = db.execute(
        text(
            "select order_no from production_order where product_code = :p and location_code = :l "
            "and status <> 'cancelled' and (sales_order_no = :so or reason = :so) order by id limit 1"
        ),
        {"p": product, "l": place, "so": so},
    ).scalar()
    if found:
        return routed(str(found), f"Made in-house on production order {found}, already loaded.")
    no = numbering.next_number(db, "production_order", today, location_code=place)
    db.execute(
        text(
            "insert into production_order (order_no, product_code, qty, need_by, reason, location_code, status, "
            "import_id, source, sales_order_no) values (:no, :p, :q, :d, :so, :l, 'open', :imp, 'sales_order', :so)"
        ),
        {"no": no, "p": product, "q": rec["qty"], "d": rec["need_by"], "so": so, "l": place, "imp": import_id},
    )
    audit.record(
        db, actor, "production_order.create", "production_order", no,
        after={"product": product, "qty": str(rec["qty"]), "need_by": rec["need_by"].isoformat(), "location": place,
               "sales_order": so},
        reason=f"Made from sales order {so}",
    )  # fmt: skip
    return routed(no, f"Production order {no} made for MRP to plan.")


def _requirement(db: Session, rec: dict[str, Any], item: dict[str, Any], kind: str, import_id: int) -> Routed:
    so, product, place = rec["doc_no"], rec["product_code"], rec["location_code"]
    key = demand_sources.key("sales_order", so, product)
    db.execute(
        text(
            "insert into material_requirement (source_kind, source_doc_no, line_key, demand_key, requirement_kind, "
            "production_order_id, item_code, qty, unit, base_qty, need_by, location_code, status, import_id) "
            "values ('sales_order', :so, :p, :key, :kind, null, :p, :q, :u, :b, :d, :l, 'open', :imp)"
        ),
        {
            "so": so, "p": product, "key": key, "kind": kind, "q": Decimal(rec["qty"]).quantize(QTY),
            "u": item["base_uom"], "b": base_qty(item, rec["qty"]), "d": rec["need_by"], "l": place, "imp": import_id,
        },
    )  # fmt: skip
    if kind == "subcontract":
        who = item["subcontractor_code"]
        lead = f", lead time {item['lead_days']} days" if item["lead_days"] is not None else ""
        note = f"Subcontracted to {who}{lead}: bought from them by {rec['need_by']:%d %b %Y}."
        return Routed(so, product, place, "subcontract", key, note)
    return Routed(so, product, place, "buy", key, "Bought: the store check nets free stock and buys the rest.")


def mark_subcontractors(db: Session, actor: Actor, routed: list[Routed]) -> None:
    """After the import's commit: each subcontracted item is bought from its subcontractor only (its single source).
    Commits when a mark changes."""
    from p2p.sourcing import route as buying_route  # noqa: PLC0415 - sourcing builds on requests

    codes = sorted({r.product_code for r in routed if r.route == "subcontract"})
    if not codes:
        return
    current: dict[str, str] = dict(
        db.execute(
            text("select item_code, supplier_code from item_single_source where item_code = any(:c)"), {"c": codes}
        ).all()
    )
    for code, item in items(db, codes).items():
        who = item["subcontractor_code"]
        if who and current.get(code) != who:
            buying_route.mark_single_source(db, actor, code, str(who), f"Subcontracted item: made by {who}")


# ---- what a line made, for its later changes (requests/demand_changes.py) ------------------------------------------


def production_order_of(db: Session, so: str, product: str) -> dict[str, Any] | None:
    """The production order made here for a sales order line, if one was."""
    row = (
        db.execute(
            text(
                "select * from production_order where source = 'sales_order' and sales_order_no = :so "
                "and product_code = :p order by id desc limit 1"
            ),
            {"so": so, "p": product},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def requirements_of(db: Session, so: str, product: str) -> list[dict[str, Any]]:
    """The live requirements a bought or subcontracted sales order line raised."""
    rows = db.execute(
        text(
            "select * from material_requirement where source_kind = 'sales_order' and source_doc_no = :so "
            "and line_key = :p and status <> 'cancelled' order by id"
        ),
        {"so": so, "p": product},
    ).mappings()
    return [dict(r) for r in rows]


def components_of(db: Session, order: dict[str, Any]) -> list[dict[str, Any]]:
    """The live material requirements of a production order: its own lines, and what an MRP release pegged to it."""
    rows = db.execute(
        text(
            "select * from material_requirement where status <> 'cancelled' and (production_order_id = :id "
            "or (source_kind = 'mrp' and mrp_demand_ref = :no)) order by id"
        ),
        {"id": order["id"], "no": order["order_no"]},
    ).mappings()
    return [dict(r) for r in rows]


def scaled(db: Session, req: dict[str, Any], ratio: Decimal, days: int) -> dict[str, Any]:
    """A requirement after its order's quantity changed by `ratio` and its date by `days`."""
    item = items(db, [req["item_code"]])[req["item_code"]]
    return {
        **req,
        "qty": (Decimal(req["qty"]) * ratio).quantize(QTY),
        "base_qty": base_qty(item, Decimal(req["base_qty"]) * ratio),
        "need_by": req["need_by"] + timedelta(days=days),
    }
