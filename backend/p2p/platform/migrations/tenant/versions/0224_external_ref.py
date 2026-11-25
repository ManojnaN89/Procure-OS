"""External ids and who owns each master row (ERP or the platform)

Revision ID: 0224
Revises: 0223
# chained by the integrator

A master row's identity today is its code, which the ERP chose. `external_ref` keeps the ERP's key beside ours, one row
per entity and system, so a renamed code does not lose the link and a second system can be added without a new column
each time.

`source_owner` says who decides the row: `erp` (the client's system sends it, a sync overwrites it) or `platform` (it is
made and changed here). WP1 writes the columns and the read helpers only; the ownership matrix and its enforcement on
sync are WP12's (G10).
"""

from alembic import op

revision = "0224"
down_revision = "0223"
branch_labels = None
depends_on = None

# the masters a client's system may own; org_unit, store and legal_entity already carry the column from 0221-0222
MASTERS = (
    "company",
    "location",
    "department",
    "cost_centre",
    "region",
    "item",
    "item_category",
    "supplier",
    "payment_terms",
    "gl_account",
)


def upgrade() -> None:
    op.execute(
        """
        create table external_ref (
            id bigserial primary key,
            entity text not null,
            internal_id text not null,
            system text not null,
            external_key text not null,
            source_owner text check (source_owner in ('erp', 'platform')),
            first_seen_at timestamptz not null default now(),
            last_seen_at timestamptz,
            unique (entity, system, external_key),
            unique (entity, system, internal_id)
        )
        """
    )
    op.execute("create index external_ref_internal on external_ref (entity, internal_id)")
    # every row starts as the company's own; an ERP sync declares what it owns (WP12 follows the matrix)
    for table in MASTERS:
        op.execute(
            f"alter table {table} add column source_owner text not null default 'platform' "  # noqa: S608
            "check (source_owner in ('erp', 'platform'))"
        )


def downgrade() -> None:
    for table in MASTERS:
        op.execute(f"alter table {table} drop column source_owner")
    op.execute("drop index external_ref_internal")
    op.execute("drop table external_ref")
