"""What a deputy stands in for (WP3): approvals, the store check, a draft request - or several.

A delegation used to mean approvals only. A storekeeper on leave also needs the store check confirmed and a draft sent, so
`covers` names the work: 'approvals', 'stock_check', 'draft_requests'. Rows made before this migration are approvals only.

Revision ID: 0226
Revises: 0225
"""

from alembic import op

revision = "0226"
down_revision = "0225"  # chained by the integrator
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table delegation add column covers text[] not null default '{}'")
    op.execute("alter table delegation add column created_at timestamptz not null default now()")
    op.execute("update delegation set covers = array['approvals']")
    op.execute("alter table delegation alter column covers set default array['approvals']")
    # a deputy is found by the person they stand in for on a date: at most one answer per person and day
    op.execute("create index ix_delegation_from on delegation (from_user, start_date)")
    op.execute(
        "alter table delegation add constraint delegation_dates check (end_date is null or end_date >= start_date)"
    )


def downgrade() -> None:
    op.execute("alter table delegation drop constraint delegation_dates")
    op.execute("drop index ix_delegation_from")
    op.execute("alter table delegation drop column created_at")
    op.execute("alter table delegation drop column covers")
