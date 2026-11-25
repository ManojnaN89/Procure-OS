"""The ERP connection: one row per system we pull from, and one row per pull and per record it touched

Revision ID: 0215
Revises: 0214

The connector is a placeholder (`simulated` until a client's API is written): what it must look like on screen â€” system,
status, schedule, when it last synced â€” and what a sync leaves behind: a run, and one record per thing the ERP sent with
whether it was loaded, updated or rejected and why. Counts on the screen are read from those records, never typ ed by
hand. `erp.manage` belongs to the administrator who owns the link.
"""

from alembic import op

revision = "0215"
down_revision = "0214"  # chained by the integrator
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table erp_connection (
            id bigserial primary key,
            name text not null,
            system text not null,
            kind text not null default 'simulated' check (kind in ('simulated', 'api', 'sftp')),
            schedule text not null default 'daily 05:00',
            status text not null default 'connected',
            last_sync_at timestamptz,
            config jsonb not null default '{}'::jsonb,
            created_at timestamptz not null default now()
        )
        """
    )
    op.execute(
        """
        create table erp_sync_run (
            id bigserial primary key,
            connection_id bigint not null references erp_connection (id),
            trigger text not null default 'manual',
            started_at timestamptz not null default now(),
            finished_at timestamptz,
            status text not null default 'running' check (status in ('running', 'done', 'failed')),
            ran_by integer,
            note text
        )
        """
    )
    op.execute(
        """
        create table erp_sync_record (
            id bigserial primary key,
            run_id bigint not null references erp_sync_run (id) on delete cascade,
            entity text not null,
            key text,
            outcome text not null check (outcome in ('loaded', 'updated', 'rejected')),
            reason text
        )
        """
    )
    op.execute("create index erp_sync_record_run on erp_sync_record (run_id, entity)")
    op.execute("insert into role_permission (role, action) values ('Admin', 'erp.manage') on conflict do nothing")


def downgrade() -> None:
    op.execute("delete from role_permission where role = 'Admin' and action = 'erp.manage'")
    op.execute("drop table erp_sync_record")
    op.execute("drop table erp_sync_run")
    op.execute("drop table erp_connection")
