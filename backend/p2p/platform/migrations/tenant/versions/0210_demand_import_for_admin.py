"""The ERP administrator loads the ERP's files again

Revision ID: 0210
Revises: 0200

The demand import screen is the ERP administrator's; 0051 left the import with the store only. The store keeps it.
"""

from alembic import op

revision = "0210"
down_revision = "0200"  # chained by the integrator: the flow migrations 0210-0217 follow blocks 9-13's 0160-0200
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("insert into role_permission (role, action) values ('Admin', 'demand.import') on conflict do nothing")


def downgrade() -> None:
    op.execute("delete from role_permission where role = 'Admin' and action = 'demand.import'")
