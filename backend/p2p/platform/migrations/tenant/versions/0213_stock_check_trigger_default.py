"""The stock check's own trigger default is a real trigger

Revision ID: 0213
Revises: 0212

0211 gave `trigger` the default 'check', which its own check constraint refuses; nothing ever relied on it (every write
names its trigger), but a default that cannot be inserted is a trap. Also names the status a confirmed check takes when
the storekeeper corrected a line.
"""

from alembic import op

revision = "0213"
down_revision = "0212"  # chained by the integrator
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table stock_check alter column trigger set default 'manual'")


def downgrade() -> None:
    op.execute("alter table stock_check alter column trigger set default 'check'")
