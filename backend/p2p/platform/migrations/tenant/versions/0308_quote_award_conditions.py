"""Two optional conditions a supplier puts on a quote: the least order it will supply (the goods value before GST) and
"all items or none". The award plan (`formulas/selection.py` `plan_award`) never breaks them.

Revision ID: 0308
Revises: 0307
"""

from alembic import op

revision = "0308"
down_revision = "0307"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        alter table quote
            add column min_order_value numeric(18,2) check (min_order_value >= 0),
            add column all_or_none boolean not null default false
        """
    )


def downgrade() -> None:
    op.execute("alter table quote drop column min_order_value, drop column all_or_none")
