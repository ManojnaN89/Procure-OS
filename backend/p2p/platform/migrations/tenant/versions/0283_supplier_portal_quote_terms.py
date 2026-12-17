"""Keep the validity and remarks on each supplier quote draft revision."""

from alembic import op

revision = "0283"
down_revision = "0282"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table supplier_portal_quote_draft add column valid_until date, add column remarks text")
    op.execute(
        "create index supplier_portal_quote_lookup on supplier_portal_quote_draft "
        "(supplier_code, rfq_no, rfq_revision desc, id desc, revision desc)"
    )
    op.execute("alter table quote add column remarks text")


def downgrade() -> None:
    op.execute("alter table quote drop column remarks")
    op.drop_index("supplier_portal_quote_lookup")
    op.execute("alter table supplier_portal_quote_draft drop column valid_until, drop column remarks")
