"""The RFQ lines each invited supplier is asked for. Empty means every line, so RFQs already sent stay as they were."""

from alembic import op

revision = "0292"
down_revision = "0291"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table rfq_supplier add column line_nos integer[]")


def downgrade() -> None:
    op.execute("alter table rfq_supplier drop column line_nos")
