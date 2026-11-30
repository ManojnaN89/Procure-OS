"""Versioned company Autopilot policy."""

from alembic import context, op

revision = "0270"
down_revision = "0269"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        create table autopilot_policy_version (
            id bigint generated always as identity primary key,
            effective_from date not null,
            revision integer not null unique check (revision > 0),
            created_at timestamptz not null default now(),
            created_by text not null,
            reason text not null check (length(btrim(reason)) > 0),
            enabled boolean not null,
            trial_mode boolean not null,
            autopilot_limit numeric(18, 2) not null check (autopilot_limit >= 0),
            daily_cap_count integer not null check (daily_cap_count >= 0),
            daily_cap_value numeric(18, 2) not null check (daily_cap_value >= 0),
            undo_minutes integer not null check (undo_minutes >= 0),
            price_check_pct numeric not null check (price_check_pct between 0 and 100),
            duplicate_window_days integer not null check (duplicate_window_days >= 0),
            mrp_mode text not null check (mrp_mode in ('erp', 'local', 'off')),
            request_mode text not null check (request_mode in ('erp', 'local', 'off')),
            po_mode text not null check (po_mode in ('erp', 'local', 'off')),
            receipt_mode text not null check (receipt_mode in ('erp', 'local', 'off')),
            invoice_mode text not null check (invoice_mode in ('erp', 'local', 'off'))
        )
    """)
    op.execute(
        "create index autopilot_policy_effective on autopilot_policy_version (effective_from desc, revision desc)"
    )
    op.execute("""
        insert into autopilot_policy_version (
            effective_from, revision, created_by, reason, enabled, trial_mode, autopilot_limit, daily_cap_count,
            daily_cap_value, undo_minutes, price_check_pct, duplicate_window_days,
            mrp_mode, request_mode, po_mode, receipt_mode, invoice_mode
        ) values (
            '0001-01-01', 1, 'service:migration', 'Initial policy. Enable only after company configuration.',
            false, false, 50000.00, 20, 500000.00, 120, 10, 14, 'erp', 'local', 'local', 'local', 'local'
        )
    """)
    role = context.config.attributes["app_role"]
    app = '"' + str(role).replace('"', '""') + '"'
    op.execute(f"revoke update, delete on autopilot_policy_version from {app}")


def downgrade() -> None:
    op.drop_table("autopilot_policy_version")
