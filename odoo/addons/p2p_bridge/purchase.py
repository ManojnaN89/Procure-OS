"""Mirror an approved platform version in the native Purchase app, atomically."""

import hashlib
import json
from datetime import date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from odoo import Command, fields, models
from odoo.exceptions import UserError, ValidationError

from .projection import IST, decimal, number, unit

UTC = ZoneInfo("UTC")


class PurchaseOrder(models.Model):
    _inherit = "purchase.order"

    p2p_tenant = fields.Char(copy=False)
    p2p_platform_number = fields.Char(copy=False)
    p2p_platform_version = fields.Integer(copy=False)
    p2p_digest = fields.Char(copy=False)
    p2p_native_digest = fields.Char(copy=False)
    p2p_destination = fields.Many2one("stock.location", copy=False)
    _p2p_reference = models.Constraint(
        "unique(company_id, p2p_tenant, p2p_platform_number)", "This platform order already has an Odoo mirror."
    )

    def _prepare_picking(self):
        values = super()._prepare_picking()
        if self.p2p_destination:
            values["location_dest_id"] = self.p2p_destination.id
        return values

    def _get_destination_location(self):
        self.ensure_one()
        if self.p2p_destination:
            return self.p2p_destination.id
        return super()._get_destination_location()

    def _p2p_native_digest(self):
        self.ensure_one()
        return digest(
            {
                "vendor": self.partner_id.id,
                "currency": self.currency_id.id,
                "payment_term": self.payment_term_id.id,
                "place": self.p2p_destination.id,
                "picking_type": self.picking_type_id.id,
                "order_date": str(self.date_order),
                "total": number(self.amount_total),
                "lines": sorted(
                    (
                        line.p2p_platform_line,
                        line.product_id.id,
                        line.product_uom_id.id,
                        number(line.product_qty),
                        number(line.price_unit),
                        number(line.discount),
                        sorted(line.tax_ids.ids),
                        str(line.date_planned),
                    )
                    for line in self.order_line
                ),
            }
        )


class PurchaseLine(models.Model):
    _inherit = "purchase.order.line"

    p2p_platform_line = fields.Integer(copy=False)


class MirrorVersion(models.Model):
    _name = "p2p.mirror.version"
    _description = "Confirmed P2P purchase mirror version"

    order_id = fields.Many2one("purchase.order", required=True, ondelete="restrict")
    version = fields.Integer(required=True)
    digest = fields.Char(required=True)
    native_digest = fields.Char(required=True)
    _key = models.Constraint("unique(order_id, version)", "This purchase mirror version was already confirmed.")


class PaymentTerm(models.Model):
    _inherit = "account.payment.term"

    p2p_code = fields.Char(copy=False)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def planned_date(value):
    return datetime.combine(date.fromisoformat(value), time.min, IST).astimezone(UTC).replace(tzinfo=None)


def only(records, label):
    if len(records) != 1:
        raise UserError(f"Set one Odoo mapping for {label}.")
    return records


class Mirror:
    def __init__(self, env, tenant, number, version, document):
        if (
            not isinstance(tenant, str)
            or not tenant
            or not isinstance(number, str)
            or not number.strip()
            or type(version) is not int
            or version < 1
            or not isinstance(document, dict)
        ):
            raise UserError("The platform order needs an approved version and reference.")
        self.env = env
        self.company = env.company
        self.tenant = tenant
        self.number = number
        self.version = version
        self.document = document
        self.signature = digest(document)

    def _order(self):
        return self.env["purchase.order"].search(
            [
                ("company_id", "=", self.company.id),
                ("p2p_tenant", "=", self.tenant),
                ("p2p_platform_number", "=", self.number),
            ]
        )

    def _status(self, order):
        if not order:
            return {"status": "absent"}
        if order.state != "purchase" or order.p2p_native_digest != order._p2p_native_digest():
            return {"status": "conflict"}
        if order.p2p_platform_version == self.version:
            if order.p2p_digest != self.signature:
                return {"status": "conflict"}
            return {"status": "matched", "number": order.name}
        if order.p2p_platform_version > self.version:
            return {"status": "conflict"}
        if order.invoice_ids or order.picking_ids.filtered(lambda picking: picking.state == "done"):
            return {"status": "unsafe"}
        return {"status": "absent"}

    def lookup(self):
        return self._status(self._order())

    def _header(self):
        doc, env = self.document, self.env
        partner = only(
            env["res.partner"].search(
                [
                    ("company_id", "in", [self.company.id, False]),
                    ("p2p_vendor", "=", True),
                    ("ref", "=", doc.get("supplier_code")),
                ]
            ),
            "the supplier",
        )
        location = only(
            env["stock.location"].search(
                [
                    ("company_id", "=", self.company.id),
                    ("p2p_code", "=", doc.get("ship_to_location")),
                    ("usage", "=", "internal"),
                    ("p2p_exclude_stock", "=", False),
                ]
            ),
            "the receiving destination",
        )
        if not location.warehouse_id or not location.warehouse_id.in_type_id:
            raise UserError("The receiving location needs an incoming operation.")
        if self.company.currency_id.name != doc.get("currency"):
            raise UserError("The order currency must match the Odoo company's currency.")
        term = env["account.payment.term"]
        if doc.get("payment_terms_code"):
            term = only(
                term.search(
                    [
                        ("p2p_code", "=", doc["payment_terms_code"]),
                        ("company_id", "in", [False, self.company.id]),
                    ]
                ),
                "the payment terms",
            )
        return {
            "company_id": self.company.id,
            "partner_id": partner.id,
            "currency_id": self.company.currency_id.id,
            "payment_term_id": term.id,
            "origin": self.number,
            "partner_ref": self.number,
            "picking_type_id": location.warehouse_id.in_type_id.id,
            "p2p_destination": location.id,
            "date_order": planned_date(doc["ordered_on"]),
        }

    def _line(self, row):
        product = only(
            self.env["product.product"].search(
                [
                    ("company_id", "in", [self.company.id, False]),
                    ("default_code", "=", row["item_code"]),
                    ("purchase_ok", "=", True),
                ]
            ),
            "the purchase item",
        )
        units = product.uom_id | product.p2p_purchase_uom | product.uom_ids
        uom = only(units.filtered(lambda candidate: unit(candidate) == row["uom"]), "the order unit")
        taxes = self.env["account.tax"]
        rate = decimal(row["gst_rate"])
        if rate < 0:
            raise UserError("The purchase order tax rate is invalid.")
        heads = [head for head in ("cgst", "sgst", "igst") if decimal(row.get(head) or "0") > 0]
        if rate and not heads:
            raise UserError("The purchase order needs explicit GST heads.")
        for head in heads:
            head_rate = rate if head == "igst" else rate / 2
            taxes |= only(
                self.env["account.tax"].search(
                    [
                        ("company_id", "=", self.company.id),
                        ("type_tax_use", "=", "purchase"),
                        ("amount_type", "=", "percent"),
                        ("p2p_head", "=", head),
                        ("amount", "=", str(head_rate)),
                    ]
                ),
                "the GST head and rate",
            )
        qty, price = decimal(row["qty"]), decimal(row["unit_price"])
        if not qty.is_finite() or not price.is_finite() or qty <= 0 or price < 0:
            raise UserError("The purchase order quantity or price is invalid.")
        return {
            "product_id": product.id,
            "product_uom_id": uom.id,
            "name": row.get("description") or product.name,
            "product_qty": number(qty),
            "price_unit": number(price),
            "discount": "0",
            "date_planned": planned_date(row["need_by"]),
            "tax_ids": [Command.set(taxes.ids)],
            "p2p_platform_line": row["line_no"],
        }

    def _verify(self, order, header, lines):
        fields_to_check = ("partner_id", "currency_id", "payment_term_id", "picking_type_id", "p2p_destination")
        if (
            order.state != "purchase"
            or any((order[field].id or False) != (header[field] or False) for field in fields_to_check)
            or decimal(order.amount_total).quantize(Decimal("0.01")) != decimal(self.document["total"])
            or len(order.order_line) != len(lines)
        ):
            raise ValidationError("Odoo could not confirm the approved purchase order totals or destination.")
        for line in order.order_line:
            sent = lines[line.p2p_platform_line]
            if (
                line.product_id.id != sent["product_id"]
                or line.product_uom_id.id != sent["product_uom_id"]
                or decimal(line.product_qty) != decimal(sent["product_qty"])
                or decimal(line.price_unit) != decimal(sent["price_unit"])
                or line.date_planned != sent["date_planned"]
                or set(line.tax_ids.ids) != set(sent["tax_ids"][0][2])
            ):
                raise ValidationError("Odoo did not preserve an approved purchase order line.")

    def write(self):
        # Serialize first creates and amendments under repeatable read, including retries after a lost response.
        self.company.write({"p2p_post_sequence": self.company.p2p_post_sequence + 1})
        order = self._order()
        result = self._status(order)
        if result["status"] != "absent":
            return result
        header = self._header()
        if self.document.get("charges"):
            raise UserError("Map the approved charges before sending this purchase order to Odoo.")
        source_lines = self.document["lines"]
        lines = {row["line_no"]: self._line(row) for row in source_lines}
        if (
            not lines
            or len(lines) != len(source_lines)
            or len({ln["product_id"] for ln in lines.values()}) != len(lines)
        ):
            raise UserError("Odoo needs distinct items and stable line numbers to identify receipts.")
        context = {"tracking_disable": True, "mail_create_nolog": True, "mail_notify_force_send": False}
        if order:
            order = order.with_context(**context)
            order.button_cancel()
            order.button_draft()
            existing = {line.p2p_platform_line: line for line in order.order_line}
            commands = [Command.delete(line.id) for key, line in existing.items() if key not in lines]
            commands.extend(
                Command.update(existing[key].id, values) if key in existing else Command.create(values)
                for key, values in lines.items()
            )
            order.write({**header, "order_line": commands})
        else:
            order = (
                self.env["purchase.order"]
                .with_context(**context)
                .create(
                    {
                        **header,
                        "order_line": [Command.create(values) for values in lines.values()],
                        "p2p_tenant": self.tenant,
                        "p2p_platform_number": self.number,
                    }
                )
            )
        order.button_confirm()
        self._verify(order, header, lines)
        order.write(
            {
                "p2p_platform_version": self.version,
                "p2p_digest": self.signature,
                "p2p_native_digest": order._p2p_native_digest(),
            }
        )
        self.env["p2p.mirror.version"].create(
            {
                "order_id": order.id,
                "version": self.version,
                "digest": self.signature,
                "native_digest": order.p2p_native_digest,
            }
        )
        return {"status": "matched", "number": order.name}
