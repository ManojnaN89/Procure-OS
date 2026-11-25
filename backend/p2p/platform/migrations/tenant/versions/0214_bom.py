"""Bills of materials, and how a planner sees the master data the ERP sends

Revision ID: 0214
Revises: 0213

An item now says whether it is made or bought, its low-level code (the level at which MRP nets it) and the smallest lot it
is bought in; its lead time is the item's own `default_lead_days` (an override on the place still wins). A bill of
materials is a versioned list of components per parent, with the quantity per parent and the scrap it is expected to
lose. `master.view` opens the master-data screens to the people who keep them (the planner reads them, the buyer and the
store read the item and stock); `mrp.run` and `mrp.release` let the planner run MRP and hand the buy lines to the store.
"""

from alembic import op

revision = "0214"
down_revision = "0213"  # chained by the integrator
branch_labels = None
depends_on = None

GRANTS = [
    ("Admin", "master.view"),
    ("Buyer", "master.view"),
    ("Store", "master.view"),
    ("Approver", "master.view"),
    ("Planner", "master.view"),
    ("Admin", "mrp.run"),
    ("Planner", "mrp.run"),
    ("Admin", "mrp.release"),
    ("Planner", "mrp.release"),
]


def upgrade() -> None:
    op.execute("alter table item add column make_or_buy text not null default 'buy'")
    op.execute("alter table item add column low_level_code integer")
    op.execute("alter table item add column lot_size_min numeric(18,4)")
    op.execute("alter table item add constraint item_make_or_buy check (make_or_buy in ('make', 'buy'))")
    op.execute(
        """
        create table bom (
            id bigserial primary key,
            parent_item_code text not null,
            version integer not null default 1,
            effective_from date not null,
            effective_to date,
            status text not null default 'active' check (status in ('draft', 'active', 'obsolete')),
            source text,
            created_at timestamptz not null default now(),
            updated_at timestamptz not null default now(),
            unique (parent_item_code, version)
        )
        """
    )
    op.execute(
        """
        create table bom_line (
            id bigserial primary key,
            bom_id bigint not null references bom (id) on delete cascade,
            line_no integer not null,
            component_item_code text not null,
            qty_per numeric(18,4) not null check (qty_per > 0),
            uom text,
            scrap_pct numeric(9,4) not null default 0 check (scrap_pct >= 0 and scrap_pct < 100),
            unique (bom_id, line_no)
        )
        """
    )
    op.execute("create index bom_line_component on bom_line (component_item_code)")
    for role, action in GRANTS:
        op.execute(f"insert into role_permission (role, action) values ('{role}', '{action}') on conflict do nothing")  # noqa: S608


def downgrade() -> None:
    for role, action in GRANTS:
        op.execute(f"delete from role_permission where role = '{role}' and action = '{action}'")  # noqa: S608
    op.execute("drop table bom_line")
    op.execute("drop table bom")
    op.execute("alter table item drop constraint item_make_or_buy")
    op.execute("alter table item drop column lot_size_min")
    op.execute("alter table item drop column low_level_code")
    op.execute("alter table item drop column make_or_buy")
