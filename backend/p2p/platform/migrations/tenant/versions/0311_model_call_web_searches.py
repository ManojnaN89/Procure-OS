"""Web searches made by a model call (billed per search, on top of tokens)

Revision ID: 0311
Revises: 0310
"""

from alembic import op

revision = "0311"
down_revision = "0310"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table model_call add column web_searches integer not null default 0")


def downgrade() -> None:
    op.execute("alter table model_call drop column web_searches")
