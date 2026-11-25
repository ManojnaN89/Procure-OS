"""A store check line says what the shelf holds that cannot serve its need, and why

A line whose item is kept by batch can look short although stock is on the shelf: the batch expired, or it expires before
the need-by, so no need after today may take it. The proposal keeps that quantity and the sentence the storekeeper reads
apart from the figures it already holds (`usable`, `quarantine`, `blocked`, `free`, `from_stock`, `uncovered`), so the
cover arithmetic itself is unchanged.

Revision ID: 0254
Revises: 0253

# chained by the integrator
"""

from alembic import op

revision = "0254"
down_revision = "0253"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "alter table stock_check_line add column excluded_qty numeric(18,4) not null default 0 "
        "check (excluded_qty >= 0), add column excluded_reason text"
    )


def downgrade() -> None:
    op.execute("alter table stock_check_line drop column excluded_reason, drop column excluded_qty")
