"""An item can be kept by batch, and a category can require a certificate for each batch

Batch (lot) control is a per-item flag, not a property of a kind of business: a pump maker keeps the castings of a heat
by batch as readily as a food company keeps a filling run. `item.batch_controlled` switches it on for one item; from then
on every receipt of it names the batch and its manufacturing and expiry dates, stock is held by batch
(`stock_lot`, 0253), and a need is covered by the batch that expires first.

`item_category.certificate_required` says that the goods of a category arrive with a certificate (a mill test
certificate, a certificate of analysis, a conformity certificate) that a second person verifies before the batch is
released into usable stock. The certificate itself is a stored document (`platform/files.py`), never a new store.

Revision ID: 0252
Revises: 0250

# chained by the integrator
"""

from alembic import op

revision = "0252"
down_revision = "0250"  # chained by the integrator
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table item add column batch_controlled boolean not null default false")
    op.execute("alter table item_category add column certificate_required boolean not null default false")


def downgrade() -> None:
    op.execute("alter table item_category drop column certificate_required")
    op.execute("alter table item drop column batch_controlled")
