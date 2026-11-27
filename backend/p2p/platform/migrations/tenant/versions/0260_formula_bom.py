"""A bill of materials is an assembly bill or a formula bill

An assembly bill counts pieces per unit of the parent (one motor body a pump). A formula bill counts the material of one
*batch* of the parent (120 kg maida a 250 kg dough batch) and says how much of that batch the process turns into good
output (`yield_pct`): the rest is baking loss, filling loss or trim. Which one a bill is comes from the row, not from
the business: a food plant, a paint mixer and a chemical works all keep formula bills, and a pump maker and a furniture
workshop keep assembly bills, on the same tables.

`batch_qty` is what one batch holds before the loss, and it is also the step MRP rounds a planned quantity up to (half a
batch cannot be mixed). An assembly bill leaves both columns at their defaults (`assembly`, no batch), so nothing about
the existing bills changes.

Revision ID: 0260
Revises: 0259
"""

from alembic import op

revision = "0260"
down_revision = "0259"  # chained by the integrator
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table bom add column bom_type text not null default 'assembly'")
    op.execute("alter table bom add constraint bom_type check (bom_type in ('assembly', 'formula'))")
    op.execute("alter table bom add column batch_qty numeric(18,4) check (batch_qty > 0)")
    op.execute("alter table bom add column yield_pct numeric(9,4) not null default 100")
    op.execute("alter table bom add constraint bom_yield check (yield_pct > 0 and yield_pct <= 100)")
    op.execute(
        "alter table bom add constraint bom_formula_batch check (bom_type = 'assembly' or batch_qty is not null)"
    )


def downgrade() -> None:
    op.execute("alter table bom drop constraint bom_formula_batch")
    op.execute("alter table bom drop constraint bom_yield")
    op.execute("alter table bom drop column yield_pct")
    op.execute("alter table bom drop column batch_qty")
    op.execute("alter table bom drop constraint bom_type")
    op.execute("alter table bom drop column bom_type")
