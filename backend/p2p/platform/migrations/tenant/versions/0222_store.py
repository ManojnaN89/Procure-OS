"""Stores: the warehouses a place holds stock in (bins are Phase 2)

Revision ID: 0222
Revises: 0221
# chained by the integrator

`location.is_stock_location` said "stock lives here" and nothing more. A `store` says which store inside a place: one
default per stock location now, more later. The flag keeps working exactly as it did (every reader of it is unchanged);
the store is the thing a receipt, an issue and a count will name when bins arrive.

The store rows follow their place by a trigger, so a location written by the ERP import or by a test gets its store
without knowing about this table.
"""

from alembic import op

revision = "0222"
down_revision = "0221"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table store (
            code text primary key,
            name text not null,
            location_code text not null references location (code) on delete cascade deferrable initially deferred,
            kind text not null default 'warehouse' check (kind in ('warehouse', 'yard', 'consignment')),
            is_default boolean not null default false,
            active boolean not null default true,
            source_owner text not null default 'platform' check (source_owner in ('erp', 'platform')),
            created_at timestamptz not null default now()
        )
        """
    )
    op.execute("create unique index store_default_per_location on store (location_code) where is_default")
    op.execute("create index store_location on store (location_code)")
    op.execute(
        """
        create function p2p_ensure_store() returns trigger
        language plpgsql as $$
        begin
            if coalesce(new.is_stock_location, false) then
                insert into store (code, name, location_code, is_default)
                values ('ST-' || new.code, new.name, new.code, true)
                on conflict (code) do update set name = excluded.name;
            end if;
            return new;
        end $$
        """
    )
    op.execute(
        "create trigger location_store after insert or update on location "
        "for each row execute function p2p_ensure_store()"
    )
    op.execute(
        "insert into store (code, name, location_code, is_default) "
        "select 'ST-' || code, name, code, true from location where is_stock_location on conflict (code) do nothing"
    )


def downgrade() -> None:
    op.execute("drop trigger location_store on location")
    op.execute("drop function p2p_ensure_store()")
    op.execute("drop table store")
