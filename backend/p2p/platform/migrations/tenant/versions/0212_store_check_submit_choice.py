"""A check remembers whether its request should go for approval once confirmed

Revision ID: 0212
Revises: 0211

A manual check ("send what is short for approval" pressed) and the scenarios ask for the request to be submitted when the
storekeeper confirms; the import, the morning run and a stock event leave it as a draft for its owner, exactly as before
D-4. The confirm step reads the flag; when it is NULL the company setting `store_check_submit` decides.
"""

from alembic import op

revision = "0212"
down_revision = "0211"  # chained by the integrator
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table stock_check add column submit_after boolean")


def downgrade() -> None:
    op.execute("alter table stock_check drop column submit_after")
