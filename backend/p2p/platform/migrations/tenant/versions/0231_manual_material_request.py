"""Material requests from the new demand sources: a person's manual request and the ERP's own requisitions

A material request has so far come from a production order, a joiner plan or an MRP plan. A manual request (a person's
own, from the form or the plain-words intake) has one now too, and an ERP purchase requisition is kept the way the ERP
sent it and gets a material request of its own kind, `erp_pr` (the `order_no` is the ERP's requisition number, not the
platform's). A person's manual request answers no ERP document, so `order_no` is its own number.

The check also allows `manual` and `replenishment` beside them; nothing writes a material request of kind `replenishment`
today: a restock run records its requirement and writes its purchase request directly (the store never covers a restock).

`order_no` is the document the request answers - the ERP's, or the request's own number when no ERP document exists.

Revision ID: 0231
Revises: 0230

# chained by the integrator
"""

from alembic import op

revision = "0231"
down_revision = "0230"
branch_labels = None
depends_on = None

KINDS = "'production_order', 'joiner', 'mrp', 'manual', 'replenishment', 'erp_pr'"
OLD_KINDS = "'production_order', 'joiner', 'mrp'"


def upgrade() -> None:
    op.execute("alter table material_request drop constraint material_request_source_kind_check")
    op.execute(
        "alter table material_request add constraint material_request_source_kind_check "
        f"check (source_kind in ({KINDS}))"
    )
    op.execute("create index material_request_manual on material_request (source_kind, created_at desc)")
    # a manual request is answered by the store, never by a production order: which person raised it is kept
    op.execute("alter table material_request add column requested_by text")


def downgrade() -> None:
    op.execute("alter table material_request drop column requested_by")
    op.execute("drop index material_request_manual")
    op.execute("alter table material_request drop constraint material_request_source_kind_check")
    op.execute(
        "alter table material_request add constraint material_request_source_kind_check "
        f"check (source_kind in ({OLD_KINDS}))"
    )
