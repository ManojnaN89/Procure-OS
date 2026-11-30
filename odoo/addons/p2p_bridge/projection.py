"""Read the canonical feeds from one company in a single Odoo transaction."""

import json
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

KEYS = {
    "plants": ("code",),
    "store_locations": ("code",),
    "cost_centres": ("code",),
    "gl_accounts": ("code",),
    "supplier_master": ("code",),
    "item_master": ("code",),
    "unit_conversions": ("item_code", "from_uom", "to_uom"),
    "contracts": ("code",),
    "prices": (
        "supplier_code",
        "item_code",
        "contract_code",
        "uom",
        "min_qty",
        "location_code",
        "region_code",
        "version",
    ),
    "item_supplier_sources": ("item_code", "supplier_code", "location_code"),
    "budgets": ("cost_centre_code", "location_code", "gl_code", "project_code", "period", "version"),
    "bom": ("parent_item_code", "version", "line_no"),
    "stock": ("item_code", "location_code"),
    "open_po": ("po_no", "item_code"),
    "production_plan": ("order_no",),
    "production_order_line": ("order_no", "item_code"),
    "mrp_results": ("plan_no", "line_no"),
    "planned_orders": ("plan_no", "line_no"),
    "erp_purchase_requests": ("pr_no", "line_no"),
    "sales_orders": ("order_no", "product_code"),
    "demand_plan": ("plan_no", "product_code"),
    "goods_receipts": ("erp_receipt_no", "erp_line"),
    "invoices": ("invoice_no", "supplier_code"),
    "payment_status": ("payment_ref", "invoice_no", "supplier_code"),
}
GROUP = {
    "bom": 2,
    "open_po": 1,
    "production_order_line": 1,
    "sales_orders": 1,
    "goods_receipts": 1,
    "mrp_results": 1,
    "planned_orders": 1,
    "erp_purchase_requests": 1,
    "demand_plan": 1,
}


class FeedProblem(ValueError):
    pass


def canonical(entity, rows):
    result = {}
    for row in rows:
        key = json.dumps([str(row.get(name) or "") for name in KEYS[entity]], separators=(",", ":"))
        if key in result:
            raise FeedProblem("ambiguous")
        result[key] = row
    return result


def changes(entity, before, after):
    """Include document siblings and refuse removals without an explicit transition."""
    current = dict(after)
    removed = before.keys() - current.keys()
    if removed and entity != "stock":
        raise FeedProblem("removed")
    for key in removed:
        current[key] = {**before[key], "qty": "0"}
    selected = {key for key, row in current.items() if row != before.get(key)}
    if width := GROUP.get(entity):
        groups = {tuple(json.loads(key)[:width]) for key in selected}
        selected = {key for key in current if tuple(json.loads(key)[:width]) in groups}
    return {key: current[key] for key in sorted(selected)}


def decimal(value):
    return Decimal(str(value))


def number(value):
    return format(decimal(value).normalize(), "f")


def day(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC).astimezone(IST).date().isoformat()
    return value.isoformat()[:10] if value else None


def unit(uom):
    return uom.p2p_code or uom.name


def warehouse(location):
    return location.warehouse_id.p2p_code


def aggregate(rows, key, quantity):
    grouped = {}
    for row in rows:
        identity = tuple(row[field] for field in key)
        if identity not in grouped:
            grouped[identity] = row
        else:
            last = grouped[identity]
            if any(row[field] != last[field] for field in row if field != quantity):
                raise FeedProblem("ambiguous")
            last[quantity] = number(decimal(last[quantity]) + decimal(row[quantity]))
    return grouped.values()


class Projection:
    def __init__(self, env):
        self.env = env
        self.company = env.company

    def company_rows(self, model, domain=()):
        return self.env[model].search([("company_id", "=", self.company.id), *domain], order="id")

    def shared_rows(self, model, domain):
        return self.env[model].search([("company_id", "in", [False, self.company.id]), *domain], order="id")

    def plants(self):
        model = self.env["stock.warehouse"].with_context(active_test=False)
        for record in model.search([("company_id", "=", self.company.id), ("p2p_code", "!=", False)]):
            yield {
                **(record.p2p_facts or {}),
                "code": record.p2p_code,
                "name": record.name,
                "status": "active" if record.active else "inactive",
            }

    def store_locations(self):
        model = self.env["stock.location"].with_context(active_test=False)
        for record in model.search(
            [
                ("company_id", "=", self.company.id),
                ("usage", "=", "internal"),
                ("p2p_code", "!=", False),
            ]
        ):
            if record.p2p_code == warehouse(record):
                continue
            yield {
                **(record.p2p_facts or {}),
                "code": record.p2p_code,
                "name": record.name,
                "plant_code": warehouse(record),
                "parent_code": record.location_id.p2p_code or warehouse(record),
                "is_stock_location": not record.p2p_exclude_stock,
                "status": "active" if record.active else "inactive",
            }

    def cost_centres(self):
        model = self.env["account.analytic.account"].with_context(active_test=False)
        for record in model.search([("company_id", "=", self.company.id), ("plan_id.p2p_cost_centre", "=", True)]):
            yield {
                "code": record.code,
                "name": record.name,
                "active": record.active,
                "department_code": record.p2p_department or None,
                "location_code": record.p2p_location.p2p_code or None,
            }

    def gl_accounts(self):
        for record in self.env["account.account"].search([("company_ids", "in", self.company.ids)]):
            if record.p2p_facts is not False and record.p2p_facts is not None:
                yield {**record.p2p_facts, "code": record.code, "name": record.name}

    def supplier_master(self):
        for record in self.shared_rows("res.partner", [("p2p_vendor", "=", True)]):
            yield {
                **(record.p2p_facts or {}),
                "code": record.ref,
                "legal_name": record.name,
                "gstin": record.vat or None,
            }

    def products(self):
        return self.shared_rows("product.product", [("default_code", "!=", False), ("categ_id.p2p_code", "!=", False)])

    def item_master(self):
        for record in self.products():
            routes = (record.route_ids | record.categ_id.total_route_ids).rule_ids.mapped("action")
            yield {
                **(record.p2p_facts or {}),
                "code": record.default_code,
                "external_key": str(record.id),
                "name": record.name,
                "category_code": record.categ_id.p2p_code,
                "kind": "service" if record.type == "service" else "goods",
                "base_uom": unit(record.uom_id),
                "purchase_uom": unit(record.p2p_purchase_uom or record.uom_id),
                "standard_price": number(record.standard_price),
                "make_or_buy": "make" if "manufacture" in routes else "buy",
            }

    def unit_conversions(self):
        for item in self.products():
            buy, base = item.p2p_purchase_uom, item.uom_id
            if not buy or buy == base:
                continue
            if buy.parent_path.split("/")[0] != base.parent_path.split("/")[0]:
                raise FeedProblem("ambiguous")
            factor = decimal(buy.factor) / decimal(base.factor)
            if factor <= 0:
                raise FeedProblem("ambiguous")
            yield {
                "item_code": item.default_code,
                "from_uom": unit(buy),
                "to_uom": unit(base),
                "factor": number(factor),
            }

    def contracts(self):
        for record in self.company_rows("purchase.requisition", [("p2p_code", "!=", False)]):
            if record.state == "cancel":
                raise FeedProblem("removed")
            yield {
                **(record.p2p_terms or {}),
                "code": record.p2p_code,
                "supplier_code": record.vendor_id.ref,
                "valid_from": day(record.date_start),
                "valid_to": day(record.date_end),
            }

    def supplier_prices(self):
        records = self.company_rows(
            "product.supplierinfo",
            [
                ("partner_id.p2p_vendor", "=", True),
                "|",
                ("purchase_requisition_id", "=", False),
                ("p2p_agreement", "!=", False),
            ],
        )
        for record in records:
            for product in record.product_id or record.product_tmpl_id.product_variant_ids:
                yield record, product

    def prices(self):
        for record, product in self.supplier_prices():
            yield {
                **(record.p2p_terms or {}),
                "supplier_code": record.partner_id.ref,
                "item_code": product.default_code,
                "contract_code": record.p2p_agreement.p2p_code or None,
                "uom": unit(record.product_uom_id),
                "price": number(record.price),
                "min_qty": number(record.min_qty),
                "valid_from": day(record.date_start),
                "valid_to": day(record.date_end),
                "lead_days": record.delay,
                "version": record.p2p_version,
                "location_code": record.p2p_location.p2p_code or None,
                "status": "inactive" if record.p2p_archived else (None if record.p2p_agreement else "active"),
            }

    def item_supplier_sources(self):
        sources = {}
        for record, product in self.supplier_prices():
            key = (product.default_code, record.partner_id.ref, record.p2p_location.p2p_code or None)
            row = {
                "item_code": key[0],
                "supplier_code": key[1],
                "location_code": key[2],
                "supplier_item_code": record.product_code or None,
                "order_uom": unit(record.product_uom_id),
                "status": "inactive" if record.p2p_archived else "active",
            }
            last = sources.get(key)
            if last and last["status"] == row["status"] and last != row:
                raise FeedProblem("ambiguous")
            if not last or row["status"] == "active":
                sources[key] = row
        return sources.values()

    def budgets(self):
        columns = "cost_centre_code location_code gl_code project_code period amount version policy".split()
        for record in self.company_rows("p2p.budget"):
            yield {column: record[column] if record[column] is not False else None for column in columns}

    def bom(self):
        boms = self.env["mrp.bom"].with_context(active_test=False).search([("company_id", "=", self.company.id)])
        for bom in boms:
            factor = decimal(bom.product_qty)
            formula = bom.p2p_bom_type == "formula"
            if factor <= 0:
                raise FeedProblem("ambiguous")
            for parent in bom.product_id or bom.product_tmpl_id.product_variant_ids:
                for line in bom.bom_line_ids:
                    if line._skip_bom_line(parent):
                        continue
                    yield {
                        "parent_item_code": parent.default_code,
                        "version": bom.p2p_version,
                        "effective_from": day(bom.p2p_effective),
                        "status": "active" if bom.active else "obsolete",
                        "line_no": line.p2p_line or line.id,
                        "component_item_code": line.product_id.default_code,
                        "qty_per": number(decimal(line.product_qty) if formula else decimal(line.product_qty) / factor),
                        "uom": unit(line.product_uom_id),
                        "scrap_pct": line.p2p_scrap or None,
                        "bom_type": "formula" if formula else "assembly",
                        "batch_qty": number(factor) if formula else None,
                        "yield_pct": bom.p2p_yield or None,
                    }

    def stock(self):
        totals = defaultdict(Decimal)
        locations = self.company_rows(
            "stock.location", [("usage", "=", "internal"), ("p2p_code", "!=", False), ("p2p_exclude_stock", "=", False)]
        ).filtered(
            lambda location: location.warehouse_id.active and location != location.warehouse_id.wh_qc_stock_loc_id
        )
        for product in self.products().filtered("is_storable"):
            for location in locations:
                totals[(product.default_code, location.p2p_code, unit(product.uom_id))] = Decimal(0)
        for quant in self.company_rows(
            "stock.quant",
            [
                ("location_id.usage", "=", "internal"),
                ("location_id.active", "=", True),
                ("product_id.categ_id.p2p_code", "!=", False),
                ("owner_id", "=", False),
            ],
        ):
            location = quant.location_id
            wh = location.warehouse_id
            if not wh.p2p_code or not wh.active or location.p2p_exclude_stock or location == wh.wh_qc_stock_loc_id:
                continue
            code = location.p2p_code or (wh.p2p_code if location == wh.lot_stock_id else None)
            if not code:
                continue
            product = quant.product_id
            totals[(product.default_code, code, unit(product.uom_id))] += decimal(quant.quantity)
        for (product, location, uom), qty in totals.items():
            yield {"item_code": product, "location_code": location, "uom": uom, "qty": number(qty)}

    def open_po(self):
        for po in self.company_rows("purchase.order", [("state", "in", ["purchase", "done", "cancel"])]):
            for line in po.order_line.filtered(lambda ln: not ln.display_type):
                ordered = decimal(line.product_qty)
                received = decimal(line.qty_received)
                remaining = max(Decimal(0), ordered - received)
                status = (
                    "cancelled"
                    if po.state == "cancel"
                    else "closed"
                    if remaining == 0
                    else "part_received"
                    if received
                    else "acknowledged"
                )
                yield {
                    "po_no": po.name,
                    "supplier_code": po.partner_id.ref,
                    "location_code": po.p2p_destination.p2p_code or po.picking_type_id.warehouse_id.p2p_code,
                    "item_code": line.product_id.default_code,
                    "qty": number(remaining),
                    "ordered_qty": number(ordered),
                    "received_qty": number(received),
                    "uom": unit(line.product_uom_id),
                    "price": number(line.price_unit),
                    "promised_date": day(line.date_planned),
                    "status": status,
                    "source_line": line.id,
                    "platform_po_no": po.p2p_platform_number or None,
                    "platform_version": po.p2p_platform_version or None,
                    "mirror_matches": po.p2p_native_digest == po._p2p_native_digest()
                    if po.p2p_platform_number
                    else None,
                }

    def productions(self):
        return self.company_rows(
            "mrp.production",
            [("p2p_proposal", "=", False), ("state", "in", ["confirmed", "progress", "to_close", "done", "cancel"])],
        )

    def production_plan(self):
        for order in self.productions():
            yield {
                "order_no": order.name,
                "product_code": order.product_id.default_code,
                "qty": number(order.product_qty),
                "need_by": day(order.date_finished),
                "location_code": warehouse(order.location_dest_id),
                "reason": order.p2p_reason or None,
                "status": "cancelled" if order.state in {"done", "cancel"} else "open",
            }

    def production_order_line(self):
        rows = []
        for order in self.productions():
            for move in order.move_raw_ids:
                rows.append(
                    {
                        "order_no": order.name,
                        "item_code": move.product_id.default_code,
                        "qty": number(move.product_uom_qty),
                        "unit": unit(move.product_uom),
                        "need_by": day(move.date),
                        "status": "cancelled" if move.state in {"done", "cancel"} else "open",
                    }
                )
        return aggregate(rows, KEYS["production_order_line"], "qty")

    def mrp_results(self):
        for row in self.company_rows("p2p.requirement"):
            cancelled = row.purchase_line_id.order_id.state == "cancel" or row.production_id.state in {"cancel", "done"}
            yield {
                "plan_no": row.plan_no,
                "line_no": row.line_no,
                "item_code": row.product_id.default_code,
                "qty": row.qty,
                "unit": unit(row.uom_id),
                "need_by": day(row.need_by),
                "location_code": row.warehouse_id.p2p_code,
                "basis": "net",
                "status": "cancelled" if cancelled else row.state,
            }

    def planned_orders(self):
        requirements = {(row["plan_no"], row["line_no"]): row for row in self.mrp_results()}
        for evidence in self.company_rows("p2p.requirement"):
            order = evidence.purchase_line_id.order_id or evidence.production_id
            yield {
                **requirements[(evidence.plan_no, evidence.line_no)],
                "proposal_no": order.name or None,
                "proposal_line": str(evidence.purchase_line_id.id) if evidence.purchase_line_id else None,
                "orderpoint_ref": str(evidence.orderpoint_id.id),
            }

    def erp_purchase_requests(self):
        for row in self.company_rows("p2p.request"):
            yield {
                "pr_no": row.pr_no,
                "line_no": row.line_no,
                "item_code": row.product_id.default_code,
                "qty": row.qty,
                "unit": unit(row.uom_id),
                "need_by": day(row.need_by),
                "location_code": row.warehouse_id.p2p_code,
                "department_code": row.department_code or None,
                "basis": row.basis,
                "status": row.state,
            }

    def sales_orders(self):
        rows = []
        for order in self.company_rows("sale.order", [("state", "in", ["sale", "cancel"])]):
            for line in order.order_line.filtered(lambda ln: not ln.display_type):
                base = (
                    decimal(line.product_uom_qty)
                    * decimal(line.product_uom_id.factor)
                    / decimal(line.product_id.uom_id.factor)
                )
                rows.append(
                    {
                        "order_no": order.name,
                        "customer": order.partner_id.ref or order.partner_id.name,
                        "product_code": line.product_id.default_code,
                        "qty": number(base),
                        "need_date": day(order.commitment_date or order.expected_date),
                        "status": "cancelled" if order.state == "cancel" else "open",
                    }
                )
        return aggregate(rows, KEYS["sales_orders"], "qty")

    def demand_plan(self):
        for row in self.company_rows("p2p.forecast"):
            yield {
                "plan_no": row.plan_no,
                "product_code": row.product_id.default_code,
                "qty": row.qty,
                "period": day(row.period)[:7],
                "status": row.status,
            }

    def goods_receipts(self):
        moves = self.company_rows(
            "stock.move",
            [
                ("state", "=", "done"),
                ("picking_id", "!=", False),
                "|",
                ("picking_id.picking_type_id.code", "=", "incoming"),
                ("origin_returned_move_id", "!=", False),
            ],
        )
        by_picking = defaultdict(list)
        for move in moves:
            if move.purchase_line_id or move.origin_returned_move_id.purchase_line_id:
                by_picking[move.picking_id.id].append(move)
        for siblings in by_picking.values():
            if any(move.origin_returned_move_id for move in siblings):
                yield self.receipt_reversal(siblings, by_picking)
            else:
                if len({move.purchase_line_id.id for move in siblings}) != len(siblings):
                    raise FeedProblem("ambiguous")
                yield from (self.receipt_line(move) for move in siblings)

    def receipt_reversal(self, siblings, by_picking):
        originals = [move.origin_returned_move_id for move in siblings]
        if any(not original or original.origin_returned_move_id for original in originals):
            raise FeedProblem("ambiguous")
        pickings = {original.picking_id.id for original in originals}
        if len(pickings) != 1 or set(originals) != set(by_picking[next(iter(pickings))]):
            raise FeedProblem("ambiguous")
        for move, original in zip(siblings, originals, strict=True):
            if move.quantity != original.quantity or move.product_uom != original.product_uom:
                raise FeedProblem("ambiguous")
        return {**self.receipt_line(siblings[0]), "reverses": originals[0].picking_id.name}

    def receipt_line(self, move):
        original = move.origin_returned_move_id
        line = (original or move).purchase_line_id
        qty = decimal(move.quantity) * decimal(move.product_uom.factor) / decimal(line.product_uom_id.factor)
        picking = move.picking_id
        return {
            "erp_receipt_no": picking.name,
            "erp_line": str(move.id),
            "po_no": line.order_id.name,
            "po_line_no": line.p2p_platform_line or line.id,
            "received_on": day(picking.date_done),
            "qty_received": number(qty),
            "qty_rejected": "0",
            "challan": picking.origin or None,
            "serials": ";".join(move.move_line_ids.lot_id.mapped("name"))
            if move.product_id.tracking == "serial"
            else None,
            "source_at": picking.date_done.replace(tzinfo=UTC).isoformat(),
        }

    def bills(self):
        return self.company_rows(
            "account.move",
            [
                ("move_type", "in", ["in_invoice", "in_refund"]),
                ("state", "in", ["posted", "cancel"]),
            ],
        )

    def invoices(self):
        for bill in self.bills():
            orders = bill.invoice_line_ids.purchase_line_id.order_id
            if len(orders) > 1:
                raise FeedProblem("ambiguous")
            yield {
                "supplier_code": bill.partner_id.ref,
                "invoice_no": bill.ref or bill.name,
                "po_no": orders.name or None,
                "invoice_date": day(bill.invoice_date),
                "taxable": number(bill.amount_untaxed),
                "gst": number(bill.amount_tax),
                "total": number(bill.amount_total),
                "currency": bill.currency_id.name,
                "status": "cancelled" if bill.state == "cancel" else bill.payment_state,
            }

    def payment_status(self):
        rows = []
        for bill in self.bills():
            partials, _exchange_moves = bill._get_reconciled_invoices_partials()
            for _partial, amount, other_line in partials:
                payment = other_line.move_id.origin_payment_id
                if payment:
                    rows.append(
                        {
                            "payment_ref": payment.name,
                            "invoice_no": bill.ref or bill.name,
                            "supplier_code": bill.partner_id.ref,
                            "status": bill.payment_state,
                            "amount": number(amount),
                            "currency": bill.currency_id.name,
                            "paid_on": day(payment.date),
                            "as_of": day(payment.date),
                        }
                    )
        return aggregate(rows, KEYS["payment_status"], "amount")
