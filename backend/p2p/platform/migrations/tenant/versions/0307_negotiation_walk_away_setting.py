"""Company setting of the Negotiation tab: the walk-away over the last price paid (the most we will pay)

Revision ID: 0307
Revises: 0306
"""

from alembic import op

revision = "0307"
down_revision = "0306"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("insert into org_setting (key, value) values ('negotiation_walk_away_pct', '5') on conflict do nothing")


def downgrade() -> None:
    op.execute("delete from org_setting where key = 'negotiation_walk_away_pct'")
