"""Keep commercial terms on each supplier portal quote draft revision."""

from alembic import op

revision = "0291"
down_revision = "0290"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        alter table supplier_portal_quote_draft
            add column payment_days integer check (payment_days >= 0),
            add column freight_included boolean,
            add column freight numeric(18,2) check (freight >= 0),
            add column warranty_months integer check (warranty_months >= 0)
    """)


def downgrade() -> None:
    op.execute("""
        alter table supplier_portal_quote_draft
            drop column payment_days, drop column freight_included, drop column freight, drop column warranty_months
    """)
