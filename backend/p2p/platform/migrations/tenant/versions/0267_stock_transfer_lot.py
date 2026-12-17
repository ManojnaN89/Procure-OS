"""Keep the source lot of each batch transferred to another stock location."""

from alembic import op

revision = "0267"
down_revision = "0266"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table stock_lot add column source_lot_id bigint references stock_lot (id)")
    op.execute("create index stock_lot_transfer_source on stock_lot (source_lot_id) where source_lot_id is not null")


def downgrade() -> None:
    op.execute("drop index stock_lot_transfer_source")
    op.execute("alter table stock_lot drop column source_lot_id")
