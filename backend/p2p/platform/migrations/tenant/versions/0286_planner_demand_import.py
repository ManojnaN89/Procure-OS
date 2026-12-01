"""Let production planners load ERP demand."""

from alembic import op

revision = "0286"
down_revision = "0285"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("insert into role_permission (role, action) values ('Planner', 'demand.import') on conflict do nothing")


def downgrade() -> None:
    op.execute("delete from role_permission where role = 'Planner' and action = 'demand.import'")
