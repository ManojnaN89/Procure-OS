"""The old system's orders say who supplied, what was promised and when it came, so the buying route can use them

A company that starts on the platform with a year of history should get safe reorders from day one (L1-04): the route
reads the last supplier, the days since, the price and the delivery record. `supplier_code` is the order's supplier,
`promised_date` the line's promised date and `received_on` the day its goods first came in (both empty when the old
system did not say).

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
    op.execute(
        "alter table order_history add column supplier_code text, add column promised_date date, "
        "add column received_on date"
    )


def downgrade() -> None:
    op.execute(
        "alter table order_history drop column supplier_code, drop column promised_date, drop column received_on"
    )
