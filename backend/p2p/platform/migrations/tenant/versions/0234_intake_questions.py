"""Two more questions the intake agent may ask: which cost centre, and a firm date for words like "next week"

The question waiting for a person says which one it was, so its answer is read the right way. The two new ones join the
four the agent already asked.

Revision ID: 0234
Revises: 0233

# chained by the integrator
"""

from alembic import op

revision = "0234"
down_revision = "0233"
branch_labels = None
depends_on = None

ASKED = "'item', 'qty', 'need_by', 'location', 'firm_date', 'cost_centre'"
OLD = "'item', 'qty', 'need_by', 'location'"


def upgrade() -> None:
    op.execute("alter table intake_pending drop constraint intake_pending_asked_check")
    op.execute(f"alter table intake_pending add constraint intake_pending_asked_check check (asked in ({ASKED}))")


def downgrade() -> None:
    op.execute("delete from intake_pending where asked in ('firm_date', 'cost_centre')")
    op.execute("alter table intake_pending drop constraint intake_pending_asked_check")
    op.execute(f"alter table intake_pending add constraint intake_pending_asked_check check (asked in ({OLD}))")
