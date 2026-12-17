"""Who wrote a debit note: ours (money owed back to us) or the supplier's (it raises what we owe).

`invoice.issuer` is `supplier` for invoices and credit notes; every debit note on file so far was ours.
"""

from alembic import op

revision = "0294"
down_revision = "0293"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table invoice add column issuer text not null default 'supplier'")
    op.execute("update invoice set issuer = 'company' where type = 'debit_note'")
    op.execute(
        "alter table invoice add constraint invoice_issuer_check check (issuer in ('supplier', 'company') "
        "and (issuer = 'supplier' or type = 'debit_note'))"
    )


def downgrade() -> None:
    op.execute("alter table invoice drop column issuer")
