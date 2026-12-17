"""A credit or debit note's line may stand on its own (block 12 §12.7, Y10).

Revision ID: 0218
Revises: 0217

Block 10's check let an invoice line be an order line or a bill line (category, cost centre and GL). A supplier's
unlinked credit note has neither: it carries its own description, quantity, price and tax. `free_line` marks that kind
of line, so the two kinds still checked stay checked.
"""

from alembic import op

revision = "0218"
down_revision = "0217"  # chained by the integrator
branch_labels = None
depends_on = None

OLD = """
alter table invoice_line add constraint invoice_line_order_or_bill check (
    (po_no is not null and po_line_no is not null)
    or (po_no is null and po_line_no is null and category_code is not null
        and cost_centre_code is not null and gl_code is not null))
"""

NEW = """
alter table invoice_line add constraint invoice_line_order_or_bill check (
    (po_no is not null and po_line_no is not null)
    or (po_no is null and po_line_no is null and category_code is not null
        and cost_centre_code is not null and gl_code is not null)
    or (po_no is null and po_line_no is null and free_line))
"""


def upgrade() -> None:
    op.execute("alter table invoice_line add column free_line boolean not null default false")
    op.execute("alter table invoice_line drop constraint invoice_line_order_or_bill")
    op.execute(NEW)


def downgrade() -> None:
    op.execute("delete from invoice_line where free_line")
    op.execute("alter table invoice_line drop constraint invoice_line_order_or_bill")
    op.execute(OLD)
    op.execute("alter table invoice_line drop column free_line")
