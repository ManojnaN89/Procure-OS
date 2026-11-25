"""The store check a storekeeper confirms (D-4)

Revision ID: 0211
Revises: 0210

A check is a proposal with a snapshot of the stock it saw: usable, quarantine, blocked, safety, free, supply in time and
late, what it would set aside and what would still be short. Nothing is reserved and no request is raised until the store
answers it. The request also keeps the person who owns a platform-raised request (the brief's ownerCode).
"""

from alembic import op

revision = "0211"
down_revision = "0210"  # chained by the integrator
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("create sequence stock_check_no")
    op.execute(
        """
        create table stock_check (
            id bigserial primary key,
            no text not null unique,
            mr_no text not null references material_request (no),
            as_of date not null,
            trigger text not null default 'check',
            status text not null default 'proposed',
            confirmed_by text,
            confirmed_at timestamptz,
            correction_reason text,
            rule_version text,
            created_at timestamptz not null default now(),
            check (trigger in ('import', 'change', 'job', 'manual', 'event')),
            check (status in ('proposed', 'confirmed', 'corrected', 'superseded'))
        )
        """
    )
    op.execute("create index stock_check_mr on stock_check (mr_no, status)")
    op.execute(
        """
        create table stock_check_line (
            id bigserial primary key,
            check_id bigint not null references stock_check (id) on delete cascade,
            mr_line_id bigint not null references material_request_line (id) on delete cascade,
            item_code text not null,
            location_code text not null,
            uom text not null,
            need_by date not null,
            need_qty numeric(18,4) not null,
            issued_qty numeric(18,4) not null default 0,
            reserved_qty numeric(18,4) not null default 0,
            usable numeric(18,4) not null default 0,
            quarantine numeric(18,4) not null default 0,
            blocked numeric(18,4) not null default 0,
            safety numeric(18,4) not null default 0,
            free numeric(18,4) not null default 0,
            timely numeric(18,4) not null default 0,
            late numeric(18,4) not null default 0,
            from_stock numeric(18,4) not null default 0,
            uncovered numeric(18,4) not null default 0,
            counted_qty numeric(18,4),
            correction_reason text,
            unique (check_id, mr_line_id)
        )
        """
    )
    # the person who answers for a request the platform raised (the Production Manager for a production order)
    op.execute("alter table request add column owner_code text")


def downgrade() -> None:
    op.execute("alter table request drop column owner_code")
    op.execute("drop table stock_check_line")
    op.execute("drop table stock_check")
    op.execute("drop sequence stock_check_no")
