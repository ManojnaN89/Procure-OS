"""A material request says which cost centre and account its money is charged to

A manual request is raised by a person, not by a production order, so the account it spends from is not on the order: it is
the department's cost centre at the place (or the one the person chose) and the item's account (or the one they chose). The
purchase request the store check raises for what is short takes them from here, so a stock request reaches the budget under
the cost centre it was raised for, not under the whole department's.

Revision ID: 0232
Revises: 0231

# chained by the integrator
"""

from alembic import op

revision = "0232"
down_revision = "0231"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table material_request add column cost_centre_code text")
    op.execute("alter table material_request add column gl_code text")


def downgrade() -> None:
    op.execute("alter table material_request drop column gl_code")
    op.execute("alter table material_request drop column cost_centre_code")
