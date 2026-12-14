"""Cost recipe: what moves an item's price, the market moves found for it, and the target a buyer took from it

Revision ID: 0310
Revises: 0307
"""

from alembic import op

revision = "0310"
down_revision = "0307"  # 0308 and 0309 belong to other lanes: chain this to 0309 when they are merged
branch_labels = None
depends_on = None


def upgrade() -> None:
    # One row per version of an item's (or a category's default) recipe. Only a confirmed recipe is ever used; the
    # one in force is the latest confirmed version whose dates cover the day. `drivers` is a list of
    # {name, share, reason}; the shares plus `fixed_share` make 100.
    op.execute(
        """
        create table cost_recipe (
            id bigserial primary key,
            item_code text,
            category_code text,
            version integer not null,
            status text not null check (status in ('proposed', 'confirmed', 'dismissed')),
            source text not null check (source in ('ai', 'person')),
            drivers jsonb not null,
            fixed_share numeric(4,1) not null check (fixed_share >= 0 and fixed_share < 100),
            effective_from date,
            effective_to date,
            reason text,
            model text,
            prompt_version text,
            created_by text,
            created_at timestamptz not null default now(),
            decided_by text,
            decided_at timestamptz,
            check ((item_code is null) <> (category_code is null))
        )
        """
    )
    op.execute(
        "create unique index cost_recipe_version on cost_recipe (coalesce(item_code, ''), coalesce(category_code, ''), version)"
    )
    # A driver's price change since a date, found once and shared by every item with that driver. The key is the
    # driver's name, the ISO week it was looked up in and the first day of the month the change is measured from.
    op.execute(
        """
        create table driver_move (
            id bigserial primary key,
            driver text not null,
            iso_week text not null,
            since date not null,
            status text not null check (status in ('found', 'no_data')),
            change_pct numeric(8,2),
            from_date date,
            to_date date,
            sources jsonb not null default '[]'::jsonb,
            reason text,
            model text,
            prompt_version text,
            checked_at timestamptz not null default now(),
            unique (driver, iso_week, since)
        )
        """
    )
    # The target and walk-away a buyer took from a cost recipe for one RFQ item, with the working and its sources.
    op.execute(
        """
        create table rfq_cost_target (
            id bigserial primary key,
            rfq_no text not null,
            rfq_line_no integer not null,
            recipe_id bigint not null references cost_recipe (id),
            last_paid numeric(18,4) not null,
            last_paid_date date not null,
            move_pct numeric(10,5) not null,
            adjusted numeric(18,6) not null,
            target numeric(18,2) not null,
            walk_away numeric(18,2) not null,
            working text not null,
            sources jsonb not null default '[]'::jsonb,
            applied_by text not null,
            applied_at timestamptz not null default now(),
            foreign key (rfq_no, rfq_line_no) references rfq_line (rfq_no, line_no)
        )
        """
    )
    op.execute("create index rfq_cost_target_line on rfq_cost_target (rfq_no, rfq_line_no, id)")
    op.execute("insert into org_setting (key, value) values ('cost_recipe_aged_days', '90') on conflict do nothing")


def downgrade() -> None:
    op.execute("delete from org_setting where key = 'cost_recipe_aged_days'")
    op.execute("drop table rfq_cost_target")
    op.execute("drop table driver_move")
    op.execute("drop table cost_recipe")
