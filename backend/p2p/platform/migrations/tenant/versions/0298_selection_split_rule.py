"""When an award may be split between suppliers is part of the supplier selection rule

Revision ID: 0298
Revises: 0297
# chained by the integrator

One supplier is the default. A line is shared between suppliers only when no one qualifying quote covers it, or when the
best split saves at least `split_min_saving_pct` percent of what the best single supplier would cost (landed cost, as
compared). An award never uses more than `max_suppliers` suppliers. Both are part of the rule's version.

Versions made before this one keep their meaning (rule 8): they are given 0.00 percent and 8 suppliers, which is the
earlier test (split whenever it saves more than it adds in freight, among the eight cheapest offers). The owner's new
numbers (2.00 percent, 3 suppliers) are a new version, made by the company or by the demo reset.
"""

from alembic import op

revision = "0298"
down_revision = "0297"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "alter table supplier_selection_rule "
        "add column split_min_saving_pct numeric(5,2) not null default 0.00 "
        "check (split_min_saving_pct >= 0 and split_min_saving_pct <= 100), "
        "add column max_suppliers integer not null default 8 check (max_suppliers >= 1)"
    )
    # existing rows now carry the old meaning; a new version always says both numbers
    op.execute(
        "alter table supplier_selection_rule alter column split_min_saving_pct drop default, "
        "alter column max_suppliers drop default"
    )


def downgrade() -> None:
    op.execute("alter table supplier_selection_rule drop column split_min_saving_pct, drop column max_suppliers")
