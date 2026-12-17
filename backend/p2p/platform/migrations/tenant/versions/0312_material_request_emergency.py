"""A material request may be marked emergency (a stopped line), as a purchase request may

The requester's priority on a stocked need is copied to the purchase request the store check raises for its shortfall, so
the buying route can take the emergency route. Until now the check allowed only normal and urgent here.

Revision ID: 0312
Revises: 0311

# chained by the integrator
"""

from alembic import op

revision = "0312"
down_revision = "0311"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table material_request drop constraint material_request_priority_check")
    op.execute(
        "alter table material_request add constraint material_request_priority_check "
        "check (priority in ('normal', 'urgent', 'emergency'))"
    )


def downgrade() -> None:
    op.execute("update material_request set priority = 'urgent' where priority = 'emergency'")
    op.execute("alter table material_request drop constraint material_request_priority_check")
    op.execute(
        "alter table material_request add constraint material_request_priority_check "
        "check (priority in ('normal', 'urgent'))"
    )
