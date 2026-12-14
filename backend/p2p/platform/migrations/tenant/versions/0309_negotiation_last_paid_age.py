"""Company setting of the Negotiation tab: the age after which the last price paid is flagged as old

Revision ID: 0309
Revises: 0307
"""

from alembic import op

revision = "0309"
down_revision = "0307"  # 0308 is another lane's: at the merge this is rechained to it
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "insert into org_setting (key, value) values ('negotiation_last_paid_max_days', '90') on conflict do nothing"
    )


def downgrade() -> None:
    op.execute("delete from org_setting where key = 'negotiation_last_paid_max_days'")
