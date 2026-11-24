"""The ERP administrator loads the ERP's files again

Revision ID: 0210
Revises: 0150

The demand import screen is the ERP administrator's; 0051 left the import with the store only. The store keeps it.
"""

from alembic import op

revision = "0210"
down_revision = "0150"  # chain after 0200 at merge
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "insert into role_permission (role, action) values ('Admin', 'demand.import') on conflict do nothing"
    )


def downgrade() -> None:
    op.execute("delete from role_permission where role = 'Admin' and action = 'demand.import'")
