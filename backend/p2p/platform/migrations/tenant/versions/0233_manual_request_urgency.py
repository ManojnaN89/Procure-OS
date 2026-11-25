"""A material request keeps what the requester said about urgency and why

A person's manual request is not a purchase request, so nothing else holds the words they gave: their reason, and whether
they said it was urgent. The purchase request the store check raises for the shortfall of a manual request takes both from
here, so what the requester said survives the store's check.

Revision ID: 0233
Revises: 0232

# chained by the integrator
"""

from alembic import op

revision = "0233"
down_revision = "0232"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "alter table material_request add column priority text not null default 'normal' "
        "check (priority in ('normal', 'urgent'))"
    )
    op.execute("alter table material_request add column reason text")


def downgrade() -> None:
    op.execute("alter table material_request drop column reason")
    op.execute("alter table material_request drop column priority")
