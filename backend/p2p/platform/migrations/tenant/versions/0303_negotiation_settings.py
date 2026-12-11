"""Company settings of the Negotiation tab: the tolerance over the last price paid and when a negotiation is suggested

Revision ID: 0303
Revises: 0302
"""

from alembic import op

revision = "0303"
down_revision = "0302"
branch_labels = None
depends_on = None

KEYS = ("negotiation_tolerance_pct", "negotiation_rfq_value", "negotiation_line_value")


def upgrade() -> None:
    op.execute(
        """
        insert into org_setting (key, value) values ('negotiation_tolerance_pct', '2'),
            ('negotiation_rfq_value', '500000'), ('negotiation_line_value', '50000') on conflict do nothing;
        """
    )


def downgrade() -> None:
    op.execute(
        "delete from org_setting where key in ('negotiation_tolerance_pct', 'negotiation_rfq_value', 'negotiation_line_value')"
    )
