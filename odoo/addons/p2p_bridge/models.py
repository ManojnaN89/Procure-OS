"""Native identifiers and the ERP facts that Community does not carry."""

from odoo import fields, models


class Company(models.Model):
    _inherit = "res.company"

    p2p_tenant = fields.Char(copy=False)
    p2p_snapshot_at = fields.Char(copy=False)
    p2p_post_sequence = fields.Integer(copy=False)


class Warehouse(models.Model):
    _inherit = "stock.warehouse"

    p2p_code = fields.Char(index=True, copy=False)
    p2p_facts = fields.Json(copy=False)


class Location(models.Model):
    _inherit = "stock.location"

    p2p_code = fields.Char(index=True, copy=False)
    p2p_facts = fields.Json(copy=False)
    p2p_exclude_stock = fields.Boolean()


class Partner(models.Model):
    _inherit = "res.partner"

    p2p_vendor = fields.Boolean()
    p2p_facts = fields.Json(copy=False)


class Uom(models.Model):
    _inherit = "uom.uom"

    p2p_code = fields.Char(index=True, copy=False)


class Category(models.Model):
    _inherit = "product.category"

    p2p_code = fields.Char(index=True, copy=False)


class Product(models.Model):
    _inherit = "product.product"

    p2p_facts = fields.Json(copy=False)
    p2p_purchase_uom = fields.Many2one("uom.uom")


class AnalyticPlan(models.Model):
    _inherit = "account.analytic.plan"

    p2p_cost_centre = fields.Boolean()


class AnalyticAccount(models.Model):
    _inherit = "account.analytic.account"

    p2p_department = fields.Char()
    p2p_location = fields.Many2one("stock.warehouse")


class Account(models.Model):
    _inherit = "account.account"

    p2p_facts = fields.Json(copy=False)


class Agreement(models.Model):
    _inherit = "purchase.requisition"

    p2p_code = fields.Char(index=True, copy=False)
    p2p_terms = fields.Json(copy=False)


class SupplierInfo(models.Model):
    _inherit = "product.supplierinfo"

    p2p_agreement = fields.Many2one("purchase.requisition")
    p2p_location = fields.Many2one("stock.warehouse")
    p2p_version = fields.Integer(default=1)
    p2p_terms = fields.Json(copy=False)
    p2p_archived = fields.Boolean()


class Bom(models.Model):
    _inherit = "mrp.bom"

    p2p_version = fields.Integer(default=1)
    p2p_effective = fields.Date()
    p2p_yield = fields.Char()
    p2p_bom_type = fields.Selection([("assembly", "Assembly"), ("formula", "Formula")], default="assembly")


class BomLine(models.Model):
    _inherit = "mrp.bom.line"

    p2p_line = fields.Integer()
    p2p_scrap = fields.Char()


class Production(models.Model):
    _inherit = "mrp.production"

    p2p_proposal = fields.Boolean(copy=False)
    p2p_reason = fields.Char()


class Tax(models.Model):
    _inherit = "account.tax"

    p2p_head = fields.Selection([("cgst", "CGST"), ("sgst", "SGST"), ("igst", "IGST")])


class Budget(models.Model):
    _name = "p2p.budget"
    _description = "ERP-approved budget authority"

    company_id = fields.Many2one("res.company", required=True)
    source_key = fields.Char(required=True)
    cost_centre_code = fields.Char()
    location_code = fields.Char()
    gl_code = fields.Char()
    project_code = fields.Char()
    period = fields.Char(required=True)
    version = fields.Integer(required=True)
    amount = fields.Char(required=True)
    policy = fields.Char()
    _key = models.Constraint("unique(company_id, source_key)", "The budget key must be unique.")


class Forecast(models.Model):
    _name = "p2p.forecast"
    _description = "Independent ERP forecast"

    company_id = fields.Many2one("res.company", required=True)
    plan_no = fields.Char(required=True)
    product_id = fields.Many2one("product.product", required=True)
    period = fields.Date(required=True)
    qty = fields.Char(required=True)
    status = fields.Char(default="open", required=True)
    _key = models.Constraint("unique(company_id, plan_no, product_id)", "The forecast key must be unique.")


class Requirement(models.Model):
    _name = "p2p.requirement"
    _description = "Native scheduler procurement and linked proposal"

    company_id = fields.Many2one("res.company", required=True)
    plan_no = fields.Char(required=True)
    line_no = fields.Integer(required=True)
    orderpoint_id = fields.Many2one("stock.warehouse.orderpoint", required=True)
    product_id = fields.Many2one("product.product", required=True)
    uom_id = fields.Many2one("uom.uom", required=True)
    warehouse_id = fields.Many2one("stock.warehouse", required=True)
    need_by = fields.Date(required=True)
    qty = fields.Char(required=True)
    state = fields.Selection([("open", "Open"), ("cancelled", "Cancelled")], default="open", required=True)
    purchase_line_id = fields.Many2one("purchase.order.line", ondelete="restrict")
    production_id = fields.Many2one("mrp.production", ondelete="restrict")
    _key = models.Constraint("unique(company_id, plan_no, line_no)", "The scheduler requirement key must be unique.")


class Request(models.Model):
    _name = "p2p.request"
    _description = "ERP purchase request"

    company_id = fields.Many2one("res.company", required=True)
    pr_no = fields.Char(required=True)
    line_no = fields.Integer(required=True)
    product_id = fields.Many2one("product.product", required=True)
    uom_id = fields.Many2one("uom.uom", required=True)
    warehouse_id = fields.Many2one("stock.warehouse", required=True)
    department_code = fields.Char()
    need_by = fields.Date(required=True)
    qty = fields.Char(required=True)
    basis = fields.Selection([("net", "Net"), ("gross", "Gross")], required=True)
    state = fields.Selection([("open", "Open"), ("cancelled", "Cancelled")], default="open", required=True)
    _key = models.Constraint("unique(company_id, pr_no, line_no)", "The request key must be unique.")
