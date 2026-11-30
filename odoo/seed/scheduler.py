"""Run the native Odoo orderpoint scheduler and retain the procurements it actually generated."""

import os
from datetime import datetime, time
from decimal import Decimal
from unittest.mock import patch

from odoo import fields
from odoo.addons.p2p_bridge.projection import day, decimal, number


def point_rows(seed, scope):
    """A pointed location's forecast already includes its stock and dated supply."""
    moves = seed.env["stock.move"].search(
        [
            ("company_id", "=", seed.company.id),
            ("state", "not in", ["draft", "done", "cancel"]),
            ("location_id.usage", "=", "internal"),
        ]
    )
    points = seed.env["stock.warehouse.orderpoint"]
    for move in moves.sorted("date"):
        product, warehouse = move.product_id, move.location_id.warehouse_id
        if not (warehouse.p2p_code and product.default_code and product.is_storable):
            continue
        if move.location_dest_id.usage == "internal" and move.location_dest_id.warehouse_id == warehouse:
            continue
        location = warehouse.lot_stock_id
        reference = (warehouse.p2p_code, product.default_code)
        if scope is not None and reference not in scope:
            continue
        point = points.search(
            [
                ("company_id", "=", seed.company.id),
                ("location_id", "=", location.id),
                ("product_id", "=", product.id),
            ]
        )
        if not point:
            point = seed.put(
                "orderpoint",
                reference,
                "stock.warehouse.orderpoint",
                {
                    "company_id": seed.company.id,
                    "product_id": product.id,
                    "location_id": location.id,
                    "warehouse_id": warehouse.id,
                    "trigger": "auto",
                    "product_min_qty": 0,
                    "product_max_qty": 0,
                },
                once=True,
            )
        points |= point
    return points


def proposals(seed, points):
    by_point = {}
    for model, qty, unit, eligible in (
        ("purchase.order.line", "product_qty", "product_uom_id", ("order_id.state", "in", ["draft", "sent"])),
        ("mrp.production", "product_qty", "product_uom_id", ("state", "in", ["draft", "confirmed"])),
    ):
        records = seed.env[model].search([("orderpoint_id", "in", points.ids), eligible])
        for row in records:
            by_point.setdefault(row.orderpoint_id.id, {})[(model, row.id)] = (
                row,
                decimal(row[qty]) * decimal(row[unit].factor) / decimal(row.orderpoint_id.product_uom.factor),
            )
    return by_point


def run(seed, plan, business_day=None, *, demand=None):
    if not plan:
        raise ValueError("Set ODOO_PLAN to a stable scheduler run identity.")
    if seed.ref("schedule_run", plan):
        return
    raw_day = business_day or os.environ.get("ODOO_PLAN_DAY")
    if not raw_day:
        raise ValueError("Set ODOO_PLAN_DAY to the planning business date.")
    planning_day = fields.Date.to_date(raw_day)
    stamp = datetime.combine(planning_day, time.min)
    with (
        patch.object(fields.Date, "today", return_value=planning_day),
        patch.object(fields.Datetime, "now", return_value=stamp),
    ):
        points = point_rows(seed, demand)
        before = proposals(seed, points)
        points._compute_qty_to_order_computed()
        points._compute_deadline_date()
        expected = {point.id: decimal(point.qty_to_order) for point in points}
        points._procure_orderpoint_confirm(company_id=seed.company.id)
        after = proposals(seed, points)
        line = 0
        for point in points.sorted("id"):
            if expected[point.id] <= 0:
                continue
            prior = before.get(point.id, {})
            generated = []
            for key, (proposal, qty) in after.get(point.id, {}).items():
                delta = qty - prior.get(key, (None, Decimal(0)))[1]
                if delta > 0:
                    generated.append((proposal, delta))
            if not generated:
                raise ValueError(
                    f"Odoo did not produce a purchase or manufacturing proposal for {point.product_id.default_code}."
                )
            for proposal, qty in generated:
                is_buy = proposal._name == "purchase.order.line"
                if not is_buy:
                    proposal.write({"p2p_proposal": True})
                if demand is None:
                    line += 1
                    line_no = line
                    need_by = day(point._get_orderpoint_procurement_date())
                else:
                    key = (point.warehouse_id.p2p_code, point.product_id.default_code)
                    line_no, need_by = demand[key]
                    if len(generated) != 1:
                        raise ValueError(f"Odoo generated more than one proposal for {plan} line {line_no}.")
                seed.put(
                    "requirement",
                    (plan, line_no),
                    "p2p.requirement",
                    {
                        "company_id": seed.company.id,
                        "plan_no": plan,
                        "line_no": line_no,
                        "qty": number(qty),
                        "orderpoint_id": point.id,
                        "product_id": point.product_id.id,
                        "uom_id": point.product_uom.id,
                        "warehouse_id": point.warehouse_id.id,
                        "need_by": need_by,
                        "purchase_line_id": proposal.id if is_buy else False,
                        "production_id": False if is_buy else proposal.id,
                    },
                    once=True,
                )
        seed.put("schedule_run", plan, "res.company", {}, base=seed.company, once=True)
