"""External IDs: what the ERP calls a thing, and which of our rows it is (WP12 12.1, G10)

Revision ID: 0237
Revises: 0217

Our own codes are the primary keys (`item.code`, `po.no`), and a client's ERP has its own keys beside them. One row says
"the ERP's key K, in system S, is our row R of entity E", so a later sync resolves the same thing to the same row instead
of guessing from a code: one key names one row within a system, which is what makes identity reproducible, and one row
may keep several keys (an order's own number here, then the number the ERP gave it). `external_label` keeps the name the
ERP sent, for a person reading a conflict.

# chained by the integrator
"""

from alembic import op

revision = "0237"
down_revision = "0217"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table external_ref (
            id bigserial primary key,
            entity text not null,
            internal_id text not null,
            system text not null,
            external_key text not null,
            external_label text,
            created_at timestamptz not null default now(),
            last_seen_at timestamptz not null default now(),
            unique (system, entity, external_key)
        )
        """
    )
    op.execute("create index external_ref_internal on external_ref (entity, internal_id)")


def downgrade() -> None:
    op.execute("drop index external_ref_internal")
    op.execute("drop table external_ref")
