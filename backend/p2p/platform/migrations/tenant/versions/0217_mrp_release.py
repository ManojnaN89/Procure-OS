"""A material requirement made by an MRP run knows which run made it

Revision ID: 0217
Revises: 0216

The requirement already carries the run's number in `source_doc_no`; the link makes the trace a join, so the MRP screen
can say which requests and stock checks a run produced, and a released run is never confused with a re-imported one.
"""

from alembic import op

revision = "0217"
down_revision = "0216"  # chained by the integrator
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table material_requirement add column mrp_run_id bigint references mrp_run (id)")
    op.execute("create index material_requirement_mrp_run on material_requirement (mrp_run_id)")


def downgrade() -> None:
    op.execute("drop index material_requirement_mrp_run")
    op.execute("alter table material_requirement drop column mrp_run_id")
