"""A bank account changed a few days ago is paid only after Finance has checked it with the supplier (L3-67).

* `supplier_bank_account.changed_on`: the day Finance made a changed account live (a supplier's first account has none).
* `payment.bank_checked_by`, `bank_checked_at`, `bank_check_reason`: Finance's "verified with supplier" tick for one
  payment of a run, with how it was checked.

Revision ID: 0314
Revises: 0312
"""

from alembic import op

revision = "0314"
down_revision = "0312"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table supplier_bank_account add column changed_on date")
    op.execute(
        "alter table payment add column bank_checked_by text, add column bank_checked_at timestamptz, "
        "add column bank_check_reason text"
    )


def downgrade() -> None:
    op.execute(
        "alter table payment drop column bank_checked_by, drop column bank_checked_at, drop column bank_check_reason"
    )
    op.execute("alter table supplier_bank_account drop column changed_on")
