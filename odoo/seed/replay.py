"""Apply one eligible Apex replay export to Odoo without exposing future demand."""

import os
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from odoo import fields
from odoo.addons.p2p_bridge.projection import decimal, number
from odoo.addons.p2p_bridge.purchase import planned_date
from scheduler import run

START = date(2026, 9, 1)
END = date(2026, 11, 30)


def opening_stock(seed):
    totals = defaultdict(Decimal)
    for row in seed.read("master", "stock_opening"):
        totals[(row["item_code"], row["location_code"])] += decimal(row["qty"])
    for row in seed.read("history", "stock_movement"):
        qty = decimal(row["qty"])
        if date.fromisoformat(row["date"]) >= START:
            raise ValueError("An opening movement belongs to the replay window.")
        kind = row["type"]
        if kind in {"issue", "return", "transfer_out"}:
            qty = -qty
        elif kind not in {"receipt", "transfer_in", "adjustment", "count", "reversal"}:
            raise ValueError(f"Map opening stock movement {kind} before publishing the replay.")
        totals[(row["item_code"], row["location_code"])] += qty
    seed.each(
        "opening stock",
        [
            {"item_code": item, "location_code": location, "qty": number(qty)}
            for (item, location), qty in sorted(totals.items())
            if qty
        ],
        seed.stock,
    )


def opening_bom(seed):
    sources = seed.read("inputs", "bom")
    if not sources or "component_item_code" in sources[0]:
        return
    for group in seed.group(sources, "product_code"):
        seed.bom(
            [
                {
                    "parent_item_code": row["product_code"],
                    "version": "1",
                    "line_no": str(index),
                    "effective_from": (START - timedelta(days=1)).isoformat(),
                    "status": "active",
                    "component_item_code": row["item_code"],
                    "qty_per": row["qty"],
                    "uom": row["unit"],
                    "scrap_pct": "",
                    "bom_type": "assembly",
                    "batch_qty": "",
                    "yield_pct": "",
                }
                for index, row in enumerate(group, 1)
            ]
        )


def plan_demand(seed, folder, chosen):
    """Load legacy gross inputs as native dated demand before deriving net ERP proposals."""
    for group in seed.group(seed.read(folder, "mrp_result"), "plan_no"):
        plan = group[0]["plan_no"]
        keys = {}
        for row in group:
            if row.get("basis") not in ("", "gross") or row.get("status") == "cancelled":
                raise ValueError(f"{plan} needs a native planning basis before this row can be replayed.")
            key = (row["location_code"], row["item_code"])
            if key in keys:
                raise ValueError(f"{plan} repeats {key[1]} at {key[0]}; reconcile its planning line keys.")
            keys[key] = (int(row["line_no"]), row["need_by"])
            wh, product = seed.get("warehouse", key[0]), seed.get("product", key[1])
            move = seed.put(
                "plan_demand",
                (plan, row["line_no"]),
                "stock.move",
                {
                    "name": f"{plan}/{row['line_no']}",
                    "company_id": seed.company.id,
                    "product_id": product.id,
                    "product_uom_qty": row["qty"],
                    "product_uom": seed.get("unit", row["unit"]).id,
                    "location_id": wh.lot_stock_id.id,
                    "location_dest_id": seed.env.ref("stock.stock_location_customers").id,
                    "date": planned_date(row["need_by"]),
                    "date_deadline": planned_date(row["need_by"]),
                },
                once=True,
            )
            if move.state == "draft":
                move._action_confirm(merge=False)
        run(seed, plan, chosen, demand=keys)


def prepare(seed, action, login, password, tenant):
    if action == "opening":
        if seed.company.p2p_snapshot_at:
            return
        if seed.ref("head", "item_master"):
            raise ValueError("Use a fresh dedicated Odoo database for the replay opening.")
        seed.scope(login, password, tenant)
        seed.masters()
        opening_bom(seed)
        opening_stock(seed)
        seed.env["p2p.bridge"]._freeze_replay_export((START - timedelta(days=1)).isoformat() + "T23:59:59+05:30")
        return

    chosen = date.fromisoformat(os.environ.get("ODOO_REPLAY_DAY") or "")
    if not START <= chosen <= END or not seed.company.p2p_snapshot_at:
        raise ValueError("Apply the opening, then choose a business date in the replay window.")
    slots = [(date.fromisoformat(row["day"]), row["arrives_at"]) for row in seed.read("replay", "erp_export")]
    published = datetime.fromisoformat(seed.company.p2p_snapshot_at)
    arrived = next(((day, stamp) for day, stamp in slots if stamp and day > published.date()), None)
    if arrived is None or chosen <= published.date() or chosen < arrived[0]:
        return
    if chosen != arrived[0]:
        raise ValueError(f"Publish the earlier Odoo export for {arrived[0]} before {chosen}.")
    stamp = datetime.fromisoformat(arrived[1])
    if stamp.utcoffset() is None or stamp.date() != chosen:
        raise ValueError("The replay arrival must name the same business date and include its timezone.")
    folder = f"replay/erp/{chosen.isoformat()}"
    if not (seed.dataset / folder).is_dir():
        raise ValueError(f"The replay export for {chosen} is missing.")
    with patch.object(fields.Date, "today", return_value=chosen):
        seed.each("production_order", seed.read(folder, "production_order"), seed.production)
        seed.each("production_order_line", seed.read(folder, "production_order_line"), seed.component)
        for group in seed.group(seed.read(folder, "sales_order"), "order_no"):
            seed.each("sales_order", [group], seed.sale)
        seed.each("demand_plan", seed.read(folder, "demand_plan"), seed.forecast)
        seed.each("erp_pr", seed.read(folder, "erp_pr"), seed.request)
        plan_demand(seed, folder, chosen)
    if seed.omissions:
        raise ValueError("Odoo could not apply the replay day: " + "; ".join(seed.omissions))
    seed.env["p2p.bridge"]._freeze_replay_export(stamp.isoformat())
