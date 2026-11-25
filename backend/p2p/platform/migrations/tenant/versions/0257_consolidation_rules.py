"""Consolidation at sourcing (WP10, A11.1): the rule that decides it, the freight lane, and two facts about storage

`consolidation_rule` is the versioned, scope-inheriting rule of `forward_buy_rule` (0091): a company row that has every
figure, then a category, an item, or an item at a place that fills what it states and inherits the rest from the next
wider row in force. The four figures decide money (the ordering cost of a purchase order, the holding cost of stock
that arrives early, the saving that makes a merge worth proposing, and when a purchase manager must confirm it), so they
are a version a decision can cite, never code (rule 8). Version 1 of the company row is the design's default
(`p1-consolidation-design.md` 4.1), not yet validated.

`freight_rate` is a lane: what one delivery from a supplier costs, to a place or a region. A row with `per_delivery`
NULL says the freight is *known to be unknown*, which is different from no row at all: the option is then shown with
freight unknown rather than priced at zero. A price record marked `freight_included` still wins over any lane rate.

`item.shelf_life_days` and `item_location.storage_capacity` are physical facts, not ordering policy: how long the item
keeps, and how much of it the place can hold. NULL means no limit. WP15 (batches) reads the shelf life; the
consolidation engine reads both.

Revision ID: 0257
Revises: 0254

# chained by the integrator
"""

from alembic import op

revision = "0257"
down_revision = "0254"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table consolidation_rule (
            id bigserial primary key,
            version integer not null check (version > 0),
            category_code text,
            item_code text,
            location_code text,
            effective_from date not null,
            effective_to date,
            window_days integer check (window_days > 0),
            group_days integer check (group_days >= 0),
            ordering_cost_per_po numeric(18,2) check (ordering_cost_per_po >= 0),
            holding_cost_pct_pa numeric(9,4) check (holding_cost_pct_pa >= 0),
            min_saving_inr numeric(18,2) check (min_saving_inr >= 0),
            manager_above_saving numeric(18,2) check (manager_above_saving >= 0),
            expiry_working_days integer check (expiry_working_days > 0),
            note text,
            entered_by text,
            entered_at timestamptz default now(),
            check (location_code is null or item_code is not null),
            check (category_code is null or item_code is null),
            check (category_code is not null or item_code is not null or (window_days is not null
                and group_days is not null and ordering_cost_per_po is not null and holding_cost_pct_pa is not null
                and min_saving_inr is not null and expiry_working_days is not null))
        )
        """
    )
    op.execute(
        "create unique index consolidation_rule_scope_version on consolidation_rule "
        "(coalesce(category_code, ''), coalesce(item_code, ''), coalesce(location_code, ''), version)"
    )
    # the company row: 21 days of need dates, 5 days to a delivery, 500 an order, 18% a year to hold, no minimum
    # saving, no purchase manager (NULL = the buyer alone, Q-a), a proposal lapses after 2 working days
    op.execute(
        "insert into consolidation_rule (version, effective_from, window_days, group_days, ordering_cost_per_po, "
        "holding_cost_pct_pa, min_saving_inr, manager_above_saving, expiry_working_days, note, entered_by) values "
        "(1, '2000-01-01', 21, 5, 500.00, 18.0000, 0.00, null, 2, "
        "'Recommended default, needs validation (WP10, 4.1)', 'system')"
    )
    op.execute(
        """
        create table freight_rate (
            id bigserial primary key,
            supplier_code text not null references supplier (code),
            location_code text references location (code),
            region_code text references region (code),
            per_delivery numeric(18,2) check (per_delivery >= 0),
            valid_from date not null,
            valid_to date,
            source text not null default 'manual' check (source in ('manual', 'quote', 'contract')),
            note text,
            entered_by text,
            entered_at timestamptz default now(),
            check (location_code is null or region_code is null),
            check (valid_to is null or valid_to >= valid_from)
        )
        """
    )
    op.execute("create index freight_rate_by_supplier on freight_rate (supplier_code, valid_from desc)")
    op.execute("alter table item add column shelf_life_days integer check (shelf_life_days >= 0)")
    op.execute("alter table item_location add column storage_capacity numeric(18,4) check (storage_capacity >= 0)")


def downgrade() -> None:
    op.execute("alter table item_location drop column storage_capacity")
    op.execute("alter table item drop column shelf_life_days")
    op.execute("drop table freight_rate")
    op.execute("drop table consolidation_rule")
