"""Freshness per entity: when each thing last came from the ERP, and how old is too old (WP12 12.3, G10)

A stock figure can be old and still be confirmed, and an order can be made touchless on a plan the ERP has not sent since
yesterday. One row per entity the ERP sends: when it last arrived, and the company's own threshold in hours. No synced
time means the entity is not tracked (nothing to be stale about); a tracked entity past its threshold is stale and the
automatic steps that read it pause.

Defaults: stock and open orders daily (24 h), the production plan every two days (48 h), the item master and the bills of
materials weekly (168 h) — masters change on a schedule, a shelf does not.

# chained by the integrator
"""

from alembic import op

revision = "0239"
down_revision = "0238"
branch_labels = None
depends_on = None

DEFAULTS = {"item_master": 168, "bom": 168, "stock": 24, "open_po": 24, "production_plan": 48}


def upgrade() -> None:
    op.execute(
        """
        create table erp_freshness (
            entity text primary key,
            last_synced_at timestamptz,
            last_run_id bigint references erp_sync_run (id),
            threshold_hours numeric(9,2) not null check (threshold_hours > 0),
            updated_at timestamptz not null default now()
        )
        """
    )
    for entity, hours in DEFAULTS.items():
        op.execute(
            f"insert into erp_freshness (entity, threshold_hours) values ('{entity}', {hours}) "  # noqa: S608
            "on conflict do nothing"
        )


def downgrade() -> None:
    op.execute("drop table erp_freshness")
