"""Run inside the pinned Odoo shell against the dedicated local database."""

import csv
import hashlib
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

from odoo import Command
from odoo.addons.p2p_bridge.projection import KEYS, decimal, number
from odoo.addons.p2p_bridge.purchase import planned_date
from odoo.exceptions import UserError, ValidationError

sys.path.insert(0, "/opt/p2p")


def rows(path):
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def subset(row, names):
    return {name: row[name] for name in names.split() if row.get(name) not in ("", None)}


def truth(value):
    return value in ("true", "1", "yes")


class Seed:
    def __init__(self, env, dataset, company):
        self.company = company
        self.env = env(
            context={
                "allowed_company_ids": [company.id],
                "lang": "en_US",
                "tz": "Asia/Kolkata",
                "tracking_disable": True,
                "mail_create_nolog": True,
                "mail_notify_force_send": False,
            }
        )
        self.dataset = dataset
        self.omissions = []
        self.counts = defaultdict(int)
        self.available = {}

    def read(self, folder, name):
        return rows(self.dataset / folder / f"{name}.csv")

    def ref(self, table, key):
        return self.env["ir.model.data"].search(
            [
                ("module", "=", "p2p_apex_fixture"),
                ("name", "=", self.ref_name(table, key)),
            ]
        )

    def get(self, table, key):
        reference = self.ref(table, key)
        if not reference or not (record := self.env[reference.model].browse(reference.res_id).exists()):
            raise ValueError(f"there is no seeded {table} mapping for {key}")
        return record

    def put(self, table, key, model, values, *, base=None, once=False):
        reference = self.ref(table, key)
        if reference:
            record = self.env[model].browse(reference.res_id).exists()
            if not record:
                raise ValueError(f"the seeded {table} record {key} was removed")
            if not once:
                record.write(values)
        else:
            record = base or self.env[model].create(values)
            if base:
                base.write(values)
            self.env["ir.model.data"].create(
                {
                    "module": "p2p_apex_fixture",
                    "name": self.ref_name(table, key),
                    "model": model,
                    "res_id": record.id,
                    "noupdate": True,
                }
            )
            self.counts[table] += 1
        return record

    def ref_name(self, table, key):
        return hashlib.sha256(repr((self.company.id, table, key)).encode()).hexdigest()

    def each(self, source, records, apply):
        for index, row in enumerate(records, 2):
            try:
                with self.env.cr.savepoint():
                    apply(row)
            except (UserError, ValidationError, ValueError, KeyError) as exc:
                self.omissions.append(f"{source} row {index}: {exc}")

    def scope(self, login, password, tenant):
        if self.company.p2p_tenant and self.company.p2p_tenant != tenant:
            raise ValueError("The dedicated Odoo database is already scoped to a different platform tenant.")
        country, currency = self.env.ref("base.in"), self.env.ref("base.INR")
        company = self.read("master", "company")[0]
        self.company.write(
            {
                "name": company["legal_name"],
                "country_id": country.id,
                "currency_id": currency.id,
                "p2p_tenant": tenant,
                "po_double_validation": "one_step",
            }
        )
        admin = self.env.ref("base.user_admin")
        if admin.login != login:
            admin.write({"login": login})
        admin.write({"password": password})
        self.put(
            "integration",
            tenant,
            "res.users",
            {
                "name": "P2P integration",
                "login": f"connector@{company['email_domain']}",
                "company_id": self.company.id,
                "company_ids": [Command.set(self.company.ids)],
                "group_ids": [Command.set(self.env.ref("p2p_bridge.group_bridge").ids)],
            },
        )
        for entity in KEYS:
            self.put("head", entity, "p2p.feed.head", {"company_id": self.company.id, "entity": entity}, once=True)

    def location(self, row):
        code = row["code"]
        facts = subset(
            row,
            "type gstin address city state_code pincode working_days receiving_hours holiday_scope loc_short region_code",
        )
        facts["is_stock_location"] = True
        if row["type"] not in {"store", "warehouse"}:
            wh_code = row["loc_short"]
            existing = self.env["stock.warehouse"].search(
                [("company_id", "=", self.company.id), ("code", "=", wh_code)]
            )
            if (
                not self.ref("warehouse", code)
                and not existing
                and not self.env["stock.warehouse"].search_count(
                    [
                        ("company_id", "=", self.company.id),
                        ("p2p_code", "!=", False),
                    ]
                )
            ):
                existing = self.env["stock.warehouse"].search([("company_id", "=", self.company.id)], limit=1)
            wh = self.put(
                "warehouse",
                code,
                "stock.warehouse",
                {
                    "name": row["name"],
                    "company_id": self.company.id,
                    "code": wh_code,
                    "p2p_code": code,
                    "p2p_facts": facts,
                    "manufacture_to_resupply": True,
                },
                base=existing,
            )
            wh.lot_stock_id.write({"p2p_code": code})
        else:
            parent = self.get("warehouse", row["plant_code"])
            self.put(
                "store",
                code,
                "stock.location",
                {
                    "name": row["name"],
                    "company_id": self.company.id,
                    "location_id": parent.lot_stock_id.id,
                    "usage": "internal",
                    "p2p_code": code,
                    "p2p_facts": facts,
                    "p2p_exclude_stock": not truth(row.get("is_stock_location")),
                },
            )

    def uoms(self, items, conversions):
        names = {code for row in items for name in ("base_uom", "purchase_uom") if (code := row.get(name))}
        base = self.env.ref("uom.product_uom_unit")
        for code in sorted(names):
            if code == "NOS":
                self.put("unit", code, "uom.uom", {"p2p_code": code}, base=base)
            elif not any(row["from_uom"] == code for row in conversions):
                self.put("unit", code, "uom.uom", {"name": code, "p2p_code": code})
        for row in conversions:
            parent = self.get("unit", row["to_uom"])
            self.put(
                "unit",
                row["from_uom"],
                "uom.uom",
                {
                    "name": row["from_uom"],
                    "p2p_code": row["from_uom"],
                    "relative_uom_id": parent.id,
                    "relative_factor": row["factor"],
                },
            )

    def item(self, row):
        code = row["code"]
        base = self.get("unit", row["base_uom"])
        buy = self.get("unit", row.get("purchase_uom") or row["base_uom"])
        planning = self.available.get(code, {})
        route = self.env.ref(
            "mrp.route_warehouse0_manufacture"
            if planning.get("make_or_buy") == "make"
            else "purchase_stock.route_warehouse0_buy"
        )
        service = row["kind"] == "service"
        facts = subset(row, "description moq default_lead_days")
        facts.update(subset(planning, "lot_size_min low_level_code"))
        self.put(
            "product",
            code,
            "product.product",
            {
                "name": row["name"],
                "default_code": code,
                "company_id": self.company.id,
                "categ_id": self.get("category", row["category_code"]).id,
                "type": "service" if service else "consu",
                "is_storable": not service and truth(row["stocked"]),
                "uom_id": base.id,
                "uom_ids": [Command.set(buy.ids if buy != base else [])],
                "p2p_purchase_uom": buy.id,
                "p2p_facts": facts,
                "standard_price": row["standard_price"] or "0",
                "route_ids": [Command.set(route.ids)],
                "tracking": "serial"
                if truth(row["serialised"])
                else "lot"
                if truth(row["batch_controlled"])
                else "none",
            },
        )

    def vendor(self, row):
        facts = {
            name: value
            for name, value in row.items()
            if name
            not in {
                "code",
                "legal_name",
                "gstin",
                "status",
                "pan_status",
                "registered_by",
                "lower_tds_rate",
                "lower_tds_limit",
                "lower_tds_valid_to",
            }
            and value
        }
        self.put(
            "vendor",
            row["code"],
            "res.partner",
            {
                "name": row["legal_name"],
                "ref": row["code"],
                "vat": row["gstin"],
                "is_company": True,
                "p2p_vendor": True,
                "supplier_rank": 1,
                "company_id": self.company.id,
                "p2p_facts": facts,
            },
        )

    def finance(self):
        def account(row):
            types = {
                "asset": "asset_current",
                "liability": "liability_current",
                "equity": "equity",
                "income": "income",
                "expense": "expense",
            }
            kind = "asset_fixed" if truth(row["is_capex"]) else types.get(row["type"], "expense")
            reference = self.env["account.account"].search(
                [
                    ("company_ids", "in", self.company.ids),
                    ("code", "=", row["code"]),
                ]
            )
            self.put(
                "account",
                row["code"],
                "account.account",
                {
                    "name": row["name"],
                    "code": row["code"],
                    "company_ids": [Command.set(self.company.ids)],
                    "account_type": kind,
                    "p2p_facts": {**subset(row, "type is_capex is_tax_account parent_code")},
                },
                base=reference,
            )

        def terms(row):
            if row["baseline"] != "invoice_date" or decimal(row["advance_pct"]) or decimal(row["discount_pct"]):
                raise ValueError(f"{row['code']} needs an Odoo mapping for its receipt, advance or discount terms")
            self.put(
                "terms",
                row["code"],
                "account.payment.term",
                {
                    "name": row["name"],
                    "p2p_code": row["code"],
                    "company_id": self.company.id,
                    "line_ids": [
                        Command.clear(),
                        Command.create({"value": "percent", "value_amount": "100", "nb_days": row["days"]}),
                    ],
                },
            )

        plan = self.put(
            "analytic_plan",
            "cost_centres",
            "account.analytic.plan",
            {
                "name": "Apex cost centres",
                "p2p_cost_centre": True,
            },
        )
        self.each("gl_account", self.read("master", "gl_account"), account)
        self.each("payment_terms", self.read("master", "payment_terms"), terms)
        self.each(
            "cost_centre",
            self.read("master", "cost_centre"),
            lambda row: self.put(
                "cost_centre",
                row["code"],
                "account.analytic.account",
                {
                    "name": row["name"],
                    "code": row["code"],
                    "plan_id": plan.id,
                    "company_id": self.company.id,
                    "active": truth(row.get("active")),
                    "p2p_department": row["department_code"],
                    "p2p_location": self.get("warehouse", row["location_code"]).id,
                },
            ),
        )
        self.each("budget", self.read("master", "budget"), self.budget)

    def budget(self, row):
        key = tuple(row.get(name, "") for name in KEYS["budgets"])
        self.put(
            "budget",
            key,
            "p2p.budget",
            {
                **{name: row.get(name) or False for name in KEYS["budgets"]},
                "company_id": self.company.id,
                "source_key": json.dumps(key),
                "amount": row["amount"],
                "policy": row["policy"],
            },
        )

    def tax(self, item_rows):
        rates = {
            decimal(row[field]) for row in item_rows for field in ("gst_rate_before", "gst_rate_after") if row[field]
        }
        for rate in sorted(rates - {0}):
            for head in ("cgst", "sgst", "igst"):
                amount = number(rate if head == "igst" else rate / 2)
                self.put(
                    "tax",
                    (head, amount),
                    "account.tax",
                    {
                        "name": f"{head.upper()} {amount}%",
                        "p2p_head": head,
                        "company_id": self.company.id,
                        "type_tax_use": "purchase",
                        "amount_type": "percent",
                        "amount": amount,
                    },
                )

    def agreement(self, row):
        vendor = self.get("vendor", row["supplier_code"])
        self.put(
            "agreement",
            row["code"],
            "purchase.requisition",
            {
                "company_id": self.company.id,
                "vendor_id": vendor.id,
                "requisition_type": "blanket_order",
                "p2p_code": row["code"],
                "date_start": row["valid_from"],
                "date_end": row["valid_to"] or False,
                "p2p_terms": subset(
                    row, "type max_value payment_terms_code delivery_terms freight_terms warranty_months sla_text"
                ),
            },
        )

    def price(self, row):
        product, vendor = self.get("product", row["item_code"]), self.get("vendor", row["supplier_code"])
        agreement = self.get("agreement", row["contract_code"]) if row.get("contract_code") else None
        location = self.get("warehouse", row["location_code"]) if row.get("location_code") else None
        key = tuple(row.get(field, "") for field in KEYS["prices"])
        self.put(
            "price",
            key,
            "product.supplierinfo",
            {
                "company_id": self.company.id,
                "partner_id": vendor.id,
                "product_id": product.id,
                "product_tmpl_id": product.product_tmpl_id.id,
                "product_uom_id": self.get("unit", row["uom"]).id,
                "price": row["price"],
                "min_qty": row["min_qty"],
                "date_start": row["valid_from"] or False,
                "date_end": row["valid_to"] or False,
                "delay": row["lead_days"] or 0,
                "p2p_version": row["version"],
                "p2p_agreement": agreement.id if agreement else False,
                "p2p_location": location.id if location else False,
                "p2p_archived": row["status"] not in {"", "active"},
                "p2p_terms": subset(row, "price_basis freight_included region_code"),
                "currency_id": self.company.currency_id.id,
            },
        )

        if agreement and row["min_qty"] and decimal(row["price"]) > 0:
            self.put(
                "agreement_line",
                key,
                "purchase.requisition.line",
                {
                    "requisition_id": agreement.id,
                    "product_id": product.id,
                    "product_uom_id": self.get("unit", row["uom"]).id,
                    "product_qty": row["min_qty"],
                    "price_unit": row["price"],
                },
                once=True,
            )

    def bom(self, lines):
        first = lines[0]
        parent = self.get("product", first["parent_item_code"])
        key = (first["parent_item_code"], first["version"])
        bom = self.put(
            "bom",
            key,
            "mrp.bom",
            {
                "company_id": self.company.id,
                "product_id": parent.id,
                "product_tmpl_id": parent.product_tmpl_id.id,
                "product_uom_id": parent.uom_id.id,
                "type": "normal",
                "product_qty": first["batch_qty"] or "1",
                "p2p_version": first["version"],
                "p2p_effective": first["effective_from"],
                "p2p_yield": first["yield_pct"],
                "p2p_bom_type": first["bom_type"] or "assembly",
                "active": first["status"] != "obsolete",
            },
        )
        for row in lines:
            component = self.get("product", row["component_item_code"])
            self.put(
                "bom_line",
                (*key, row["line_no"]),
                "mrp.bom.line",
                {
                    "bom_id": bom.id,
                    "product_id": component.id,
                    "product_qty": row["qty_per"],
                    "product_uom_id": self.get("unit", row["uom"] or component.uom_id.p2p_code).id,
                    "p2p_line": row["line_no"],
                    "p2p_scrap": row["scrap_pct"],
                },
            )

    def group(self, entries, *fields):
        groups = defaultdict(list)
        for row in entries:
            groups[tuple(row[field] for field in fields)].append(row)
        return groups.values()

    def masters(self):
        self.each("location", self.read("master", "location"), self.location)
        for row in self.read("master", "category"):
            self.put("category", row["code"], "product.category", {"name": row["name"], "p2p_code": row["code"]})
        items = self.read("master", "item")
        bom = self.read("erp", "bom") or self.read("inputs", "bom")
        self.available = {row["code"]: row for row in self.read("erp", "items")}
        for row in bom:
            parent = row.get("parent_item_code") or row.get("product_code")
            if parent:
                self.available.setdefault(parent, {"make_or_buy": "make"})
        self.uoms(items, self.read("master", "uom_conversion"))
        self.each("items", items, self.item)
        self.each("supplier", self.read("master", "supplier"), self.vendor)
        self.finance()
        self.tax(items)
        self.each("contract", self.read("master", "contract"), self.agreement)
        self.each("price_record", self.read("master", "price_record"), self.price)
        agreements = self.env["purchase.requisition"].search(
            [
                ("company_id", "=", self.company.id),
                ("p2p_code", "!=", False),
                ("state", "=", "draft"),
                ("line_ids", "!=", False),
            ]
        )
        for agreement in agreements:
            self.each("confirm blanket agreement", [agreement], lambda row: row.action_confirm())
        if bom and "parent_item_code" in bom[0]:
            for group in self.group(bom, "parent_item_code", "version"):
                self.each("bom", [group], self.bom)

    def stock(self, row):
        product = self.get("product", row["item_code"])
        destination = self.get("warehouse", row["location_code"]).lot_stock_id
        key = (row["item_code"], row["location_code"], row.get("lot") or "")
        if self.ref("opening_stock", key):
            return
        if product.tracking != "none" and not row.get("lot"):
            raise ValueError(f"{product.default_code} is tracked and the stock row has no lot or serial")
        lot = self.env["stock.lot"]
        if row.get("lot"):
            lot = self.put(
                "lot",
                (product.id, row["lot"]),
                "stock.lot",
                {
                    "name": row["lot"],
                    "product_id": product.id,
                    "company_id": self.company.id,
                },
            )
        qty = row["qty"]
        if row.get("uom") and row["uom"] != product.uom_id.p2p_code:
            qty = number(decimal(qty) * decimal(self.get("unit", row["uom"]).factor) / decimal(product.uom_id.factor))
        quant = (
            self.env["stock.quant"]
            .with_context(inventory_mode=True)
            .create(
                {
                    "product_id": product.id,
                    "location_id": destination.id,
                    "lot_id": lot.id,
                    "inventory_quantity": qty,
                }
            )
        )
        quant.action_apply_inventory()
        self.put("opening_stock", key, "stock.location", {}, base=destination, once=True)

    def order(self, group):
        first = group[0]
        name = first["po_no"]
        if self.ref("po", name):
            return
        wh = self.get("warehouse", first["location_code"])
        vendor = self.get("vendor", first["supplier_code"])
        if any(
            row["location_code"] != first["location_code"] or row["supplier_code"] != first["supplier_code"]
            for row in group
        ):
            raise ValueError(f"{name} disagrees on vendor or destination")
        po = self.put(
            "po",
            name,
            "purchase.order",
            {
                "name": name,
                "partner_id": vendor.id,
                "company_id": self.company.id,
                "currency_id": self.company.currency_id.id,
                "picking_type_id": wh.in_type_id.id,
                "date_order": planned_date(first["promised_date"]),
            },
            once=True,
        )
        for row in group:
            product = self.get("product", row["item_code"])
            self.put(
                "po_line",
                (name, row["item_code"]),
                "purchase.order.line",
                {
                    "order_id": po.id,
                    "product_id": product.id,
                    "name": product.name,
                    "product_qty": row["qty"],
                    "product_uom_id": self.get("unit", row["uom"]).id,
                    "price_unit": row["price"],
                    "date_planned": planned_date(row["promised_date"]),
                    "tax_ids": [Command.clear()],
                },
                once=True,
            )
        po.button_confirm()

    def production(self, row):
        name, need = row["order_no"], row["need_by"]
        if row.get("status") == "cancelled":
            self.get("mo", name).action_cancel()
            return
        wh, product = self.get("warehouse", row["location_code"]), self.get("product", row["product_code"])
        mo = self.put(
            "mo",
            name,
            "mrp.production",
            {
                "name": name,
                "product_id": product.id,
                "product_qty": row["qty"],
                "product_uom_id": product.uom_id.id,
                "company_id": self.company.id,
                "picking_type_id": wh.manu_type_id.id,
                "location_src_id": wh.lot_stock_id.id,
                "location_dest_id": wh.lot_stock_id.id,
                "p2p_reason": row.get("reason"),
                "date_start": planned_date(need),
                "date_deadline": planned_date(need),
            },
        )
        if not mo.bom_id:
            raise ValueError(f"{name} has no native bill of materials")
        if mo.state == "draft":
            mo.action_confirm()

    def forecast(self, row):
        product = self.get("product", row["product_code"])
        self.put(
            "forecast",
            (row["plan_no"], product.id),
            "p2p.forecast",
            {
                "company_id": self.company.id,
                "plan_no": row["plan_no"],
                "product_id": product.id,
                "period": f"{row['period']}-01",
                "qty": row["qty"],
                "status": row.get("status") or "open",
            },
        )

    def component(self, row):
        production = self.get("mo", row["order_no"])
        product = self.get("product", row["item_code"])
        moves = production.move_raw_ids.filtered(lambda move: move.product_id == product)
        if len(moves) != 1:
            raise ValueError(f"{row['order_no']} needs one native component move for {row['item_code']}")
        if row.get("status") == "cancelled":
            if moves.state != "cancel":
                moves._action_cancel()
            return
        if moves.state in {"done", "cancel"}:
            raise ValueError(f"{row['order_no']} has a completed or cancelled move for {row['item_code']}")
        source_unit = self.get("unit", row["unit"]) if row.get("unit") else moves.product_uom
        qty = decimal(row["qty"]) * decimal(source_unit.factor) / decimal(moves.product_uom.factor)
        values = {"product_uom_qty": number(qty)}
        if row.get("need_by"):
            values["date"] = planned_date(row["need_by"])
        moves.write(values)

    def request(self, row):
        product = self.get("product", row["item_code"])
        self.put(
            "request",
            (row["pr_no"], row["line_no"]),
            "p2p.request",
            {
                "company_id": self.company.id,
                "pr_no": row["pr_no"],
                "line_no": row["line_no"],
                "product_id": product.id,
                "uom_id": self.get("unit", row["unit"]).id if row.get("unit") else product.uom_id.id,
                "warehouse_id": self.get("warehouse", row["location_code"]).id,
                "department_code": row.get("department_code"),
                "need_by": row["need_by"],
                "qty": row["qty"],
                "basis": row.get("basis") or "gross",
                "state": row.get("status") or "open",
            },
        )

    def sale(self, group):
        first = group[0]
        name = first["order_no"]
        if first.get("status") == "cancelled":
            self.get("sale", name)._action_cancel()
            return
        customer = self.put(
            "customer",
            first["customer"],
            "res.partner",
            {
                "name": first["customer"],
                "company_id": self.company.id,
            },
            once=True,
        )
        sale = self.put(
            "sale",
            name,
            "sale.order",
            {
                "name": name,
                "company_id": self.company.id,
                "partner_id": customer.id,
                "commitment_date": planned_date(first["need_date"]),
            },
            once=True,
        )
        for row in group:
            if row["need_date"] != first["need_date"] or row["customer"] != first["customer"]:
                raise ValueError(f"{name} disagrees on customer or need date")
            product = self.get("product", row["product_code"])
            self.put(
                "sale_line",
                (name, product.id),
                "sale.order.line",
                {
                    "order_id": sale.id,
                    "product_id": product.id,
                    "product_uom_qty": row["qty"],
                },
            )
        if sale.state == "draft":
            sale.action_confirm()

    def opening(self):
        self.each("stock_on_hand", self.read("erp", "stock_on_hand"), self.stock)
        for group in self.group(self.read("erp", "open_pos"), "po_no"):
            self.each("open_pos", [group], self.order)
        self.each("production_plan", self.read("erp", "production_plan"), self.production)
        for group in self.group(self.read("inputs", "sales_order"), "order_no"):
            self.each("sales_order", [group], self.sale)
        self.each("demand_plan", self.read("inputs", "demand_plan"), self.forecast)
        self.each("erp_pr", self.read("inputs", "erp_pr"), self.request)


def main(env):
    login, password, tenant = (
        os.environ.get(name) for name in ("ODOO_SEED_LOGIN", "ODOO_SEED_PASSWORD", "ODOO_TENANT")
    )
    if env.cr.dbname != "p2p_odoo" or not (login and password and tenant) or not login.endswith(".example"):
        raise SystemExit("Use the dedicated Odoo database and set the synthetic owner login, password and tenant.")
    action = os.environ.get("ODOO_PREPARE") or "seed"
    replay = action in {"replay", "opening"}
    dataset = Path("/opt/datasets/apex-replay-v1" if replay else "/opt/datasets/apex-v1")
    if not (dataset / "manifest.json").is_file():
        raise SystemExit(f"Generate {dataset.name} before seeding Odoo.")
    seed = Seed(env, dataset, env.ref("base.main_company"))
    if action == "seed":
        if seed.company.p2p_snapshot_at:
            raise SystemExit("Use a separate dedicated database for the live demo and replay.")
        seed.scope(login, password, tenant)
        seed.masters()
        seed.opening()
    elif action in {"opening", "replay"}:
        from replay import prepare

        prepare(seed, action, login, password, tenant)
    elif action == "plan":
        from scheduler import run

        run(seed, os.environ.get("ODOO_PLAN"))
    elif action == "key":
        integration = seed.get("integration", tenant)
        print(
            integration.env["res.users.apikeys"]
            .with_user(integration)
            .sudo()
            ._generate(
                "rpc",
                "P2P local integration",
                None,
            )
        )
    else:
        raise SystemExit("Choose seed, opening, replay, plan or key for ODOO_PREPARE.")
    env.cr.commit()
    print(json.dumps({"created": seed.counts, "omissions": seed.omissions}, indent=2))


main(env)  # noqa: F821 - the Odoo shell supplies its owner's environment
