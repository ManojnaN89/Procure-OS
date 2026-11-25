"""Confirming a stock check without a person is a decision of the automation gate, off by default

Revision ID: 0244
Revises: 0243

G12: Phase 2 may let the system confirm an exception-free check; Phase 1 never does. The decision type exists now, in
the gate every other automatic action goes through, and its level is `propose`: a person confirms. An administrator can
switch it later, and even then only a check with no correction and fresh stock is eligible
(`requests/stock_check.confirm_without_person`). Chained by the integrator.
"""

from alembic import op

revision = "0244"
down_revision = "0243"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "insert into autonomy_setting (decision_type, level) values ('stock_check.confirm', 'propose') "
        "on conflict (decision_type) do nothing"
    )


def downgrade() -> None:
    op.execute("delete from autonomy_setting where decision_type = 'stock_check.confirm'")
