"""An MRP run and every line it planned

Revision ID: 0216
Revises: 0215

A run is kept with the parameters it used, who ran it and when, and is superseded (never edited) by the next one. Its
lines are one per item: the level the explosion reached, what it was pegged to, the date the material is needed, the
figures the netting used (gross, usable stock, in-time acknowledged incoming, safety) and what came out (net, planned
quantity, order-by date, make or buy). Money is never stored here: quantities are Decimal(18,4).
"""

from alembic import op

revision = "0216"
down_revision = "0215"  # chained by the integrator
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table mrp_run (
            id bigserial primary key,
            no text not null unique,
            plan_no text,
            run_at timestamptz not null default now(),
            run_by integer,
            parameters jsonb not null default '{}'::jsonb,
            status text not null default 'done' check (status in ('done', 'superseded', 'released')),
            bom_version integer,
            released_at timestamptz,
            note text
        )
        """
    )
    op.execute(
        """
        create table mrp_line (
            id bigserial primary key,
            run_id bigint not null references mrp_run (id) on delete cascade,
            line_no integer not null,
            item_code text not null,
            item_name text,
            level integer not null default 0,
            make_or_buy text not null default 'buy' check (make_or_buy in ('make', 'buy')),
            pegged_parent text,
            pegged_order_no text,
            need_date date not null,
            gross numeric(18,4) not null default 0,
            on_hand numeric(18,4) not null default 0,
            incoming numeric(18,4) not null default 0,
            safety numeric(18,4) not null default 0,
            net numeric(18,4) not null default 0,
            planned_qty numeric(18,4) not null default 0,
            uom text,
            order_by date,
            lead_days integer,
            unique (run_id, item_code)
        )
        """
    )
    op.execute("create index mrp_line_run on mrp_line (run_id, level, item_code)")


def downgrade() -> None:
    op.execute("drop table mrp_line")
    op.execute("drop table mrp_run")
