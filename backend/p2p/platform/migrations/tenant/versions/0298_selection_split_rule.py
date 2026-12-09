"""When an award may be split between suppliers is part of the supplier selection rule

Revision ID: 0298
Revises: 0297
# chained by the integrator

One supplier is the default. A line is shared between suppliers only when no one qualifying quote covers it, or when the
best split saves at least `split_min_saving_pct` percent of what the best single supplier would cost (landed cost, as
compared). An award never uses more than `max_suppliers` suppliers. Both are part of the rule's version, so an old
award keeps the numbers it used. Existing versions take the defaults (2.00 percent, 3 suppliers).
"""

from alembic import op

revision = "0298"
down_revision = "0297"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "alter table supplier_selection_rule "
        "add column split_min_saving_pct numeric(5,2) not null default 2.00 "
        "check (split_min_saving_pct >= 0 and split_min_saving_pct <= 100), "
        "add column max_suppliers integer not null default 3 check (max_suppliers >= 1)"
    )


def downgrade() -> None:
    op.execute("alter table supplier_selection_rule drop column split_min_saving_pct, drop column max_suppliers")
