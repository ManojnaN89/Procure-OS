"""A receipt line records the goods refused at the dock: delivered above the tolerance, left on the vehicle

The store takes in what the order still allows (`qty_received`) and records the rest of what the vehicle brought as
`qty_refused` with a reason. Nothing is counted, stocked or held for it: the goods never entered the store.

Revision ID: 0313
Revises: 0312

# chained by the integrator
"""

from alembic import op

revision = "0313"
down_revision = "0312"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table gr_line add column qty_refused numeric(18,4) not null default 0 check (qty_refused >= 0)")
    op.execute("alter table gr_line add column refused_reason text")


def downgrade() -> None:
    op.execute("alter table gr_line drop column refused_reason")
    op.execute("alter table gr_line drop column qty_refused")
