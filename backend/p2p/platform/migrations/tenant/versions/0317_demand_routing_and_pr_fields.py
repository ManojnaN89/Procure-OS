"""Demand to purchase request: sales orders routed by how an item is fulfilled, subcontracting, and the fields a
purchase request line needs (audit of 17 Dec 2026)

1. `item.make_or_buy` gains `subcontract` (an outside firm makes it), with `subcontractor_code` (the supplier who makes
   it) and `subcontract_lead_days`.
2. `product_demand.route`: what a sales order line became (`make`, `buy`, `subcontract`), set when it is routed.
3. `production_order.source`: `erp` (loaded) or `sales_order` (made here from a sales order line of a make item), with
   the sales order it came from. `import_id` may be empty for an order made here.
4. `material_requirement` and `material_request` take source kind `sales_order` and requirement kind `subcontract`.
5. `material_request_buy.excess_qty` and `excess_reason`: what a minimum order or pack size bought above the shortage.
6. `request_line.order_by`: the latest day the line can be ordered and still arrive by its need-by (supplier lead time
   on the working calendar).
7. `task.priority`: `normal` or `high` (a demand change on an order already with a supplier is high).

Revision ID: 0317
Revises: 0316
"""

from alembic import op

revision = "0317"
down_revision = "0316"
branch_labels = None
depends_on = None


def _check(table: str, name: str, condition: str) -> None:
    op.execute(f"alter table {table} drop constraint if exists {name}")
    op.execute(f"alter table {table} add constraint {name} check ({condition})")


def upgrade() -> None:
    # earlier steps of the same upgrade can leave deferred trigger events, and Postgres refuses to alter those tables
    op.execute("set constraints all immediate")
    _check("item", "item_make_or_buy", "make_or_buy in ('make', 'buy', 'subcontract')")
    op.execute("alter table item add column subcontractor_code text references supplier(code)")
    op.execute("alter table item add column subcontract_lead_days integer check (subcontract_lead_days >= 0)")

    op.execute("alter table product_demand add column route text check (route in ('make', 'buy', 'subcontract'))")

    op.execute(
        "alter table production_order add column source text not null default 'erp' "
        "check (source in ('erp', 'sales_order'))"
    )
    op.execute("alter table production_order add column sales_order_no text")
    op.execute("alter table production_order alter column import_id drop not null")

    _check(
        "material_requirement",
        "material_requirement_source_kind_check",
        "source_kind in ('production_order', 'mrp', 'joiner', 'manual', 'service', 'replenishment', 'erp_pr', "
        "'sales_order')",
    )
    _check(
        "material_requirement",
        "material_requirement_requirement_kind_check",
        "requirement_kind in ('stock', 'non_stock', 'service', 'replenishment', 'subcontract')",
    )
    _check(
        "material_request",
        "material_request_source_kind_check",
        "source_kind in ('production_order', 'joiner', 'mrp', 'manual', 'replenishment', 'erp_pr', 'sales_order')",
    )

    op.execute(
        "alter table material_request_buy add column excess_qty numeric(18, 4) not null default 0 "
        "check (excess_qty >= 0)"
    )
    op.execute(
        "alter table material_request_buy add column excess_reason text check (excess_reason in ('moq', 'pack'))"
    )

    op.execute("alter table request_line add column order_by date")

    op.execute(
        "alter table task add column priority text not null default 'normal' check (priority in ('normal', 'high'))"
    )


def downgrade() -> None:
    op.execute("alter table task drop column priority")
    op.execute("alter table request_line drop column order_by")
    op.execute("alter table material_request_buy drop column excess_reason")
    op.execute("alter table material_request_buy drop column excess_qty")
    _check(
        "material_request",
        "material_request_source_kind_check",
        "source_kind in ('production_order', 'joiner', 'mrp', 'manual', 'replenishment', 'erp_pr')",
    )
    _check(
        "material_requirement",
        "material_requirement_requirement_kind_check",
        "requirement_kind in ('stock', 'non_stock', 'service', 'replenishment')",
    )
    _check(
        "material_requirement",
        "material_requirement_source_kind_check",
        "source_kind in ('production_order', 'mrp', 'joiner', 'manual', 'service', 'replenishment', 'erp_pr')",
    )
    op.execute("delete from production_order where source = 'sales_order'")
    op.execute("alter table production_order alter column import_id set not null")
    op.execute("alter table production_order drop column sales_order_no")
    op.execute("alter table production_order drop column source")
    op.execute("alter table product_demand drop column route")
    op.execute("update item set make_or_buy = 'buy' where make_or_buy = 'subcontract'")
    op.execute("alter table item drop column subcontract_lead_days")
    op.execute("alter table item drop column subcontractor_code")
    _check("item", "item_make_or_buy", "make_or_buy in ('make', 'buy')")
