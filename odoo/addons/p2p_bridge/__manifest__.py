{  # noqa: B018 - Odoo reads the manifest as a literal.
    "name": "P2P Community Bridge",
    "version": "19.0.1.0.0",
    "license": "LGPL-3",
    "depends": ["rpc", "stock", "mrp", "sale_stock", "purchase_stock", "purchase_requisition", "account"],
    "data": ["security/groups.xml"],
    "installable": True,
}
