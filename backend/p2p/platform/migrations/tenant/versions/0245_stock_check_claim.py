"""A confirmation claims its check before the work, so a second click cannot interleave (A15)

Revision ID: 0245
Revises: 0244

`stock_check.confirm` used to hold the row lock and then hand over to the reservation, which commits inside that work:
between the two, the row was free and still `proposed`. The status `confirming` is that claim, published before any of
the work, and put back when the confirmation is refused or fails. Chained by the integrator.
"""

from alembic import op

revision = "0245"
down_revision = "0244"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table stock_check drop constraint stock_check_status_check")
    op.execute(
        "alter table stock_check add constraint stock_check_status_check "
        "check (status in ('proposed', 'confirming', 'confirmed', 'corrected', 'superseded'))"
    )


def downgrade() -> None:
    op.execute("update stock_check set status = 'proposed' where status = 'confirming'")
    op.execute("alter table stock_check drop constraint stock_check_status_check")
    op.execute(
        "alter table stock_check add constraint stock_check_status_check "
        "check (status in ('proposed', 'confirmed', 'corrected', 'superseded'))"
    )
