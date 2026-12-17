"""Version tenant ERP schedules and freshness thresholds."""

from alembic import context, op

revision = "0273"
down_revision = "0272"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        create table erp_sync_policy_version (
            connection_id bigint not null references erp_connection (id),
            revision integer not null,
            effective_from date not null,
            cadence text not null check (cadence in ('daily', 'hourly')),
            local_time time not null,
            time_zone text not null,
            actor text not null,
            reason text not null,
            recorded_at timestamptz not null default now(),
            primary key (connection_id, revision)
        );
        create table erp_freshness_policy_version (
            connection_id bigint references erp_connection (id),
            entity text not null,
            revision integer not null,
            effective_from date not null,
            threshold_hours numeric not null check (threshold_hours > 0),
            actor text not null,
            reason text not null,
            recorded_at timestamptz not null default now(),
            unique nulls not distinct (connection_id, entity, revision)
        );
        insert into erp_freshness_policy_version
            (entity, revision, effective_from, threshold_hours, actor, reason)
        select entity, 1, date '0001-01-01', threshold_hours, 'system', 'Existing explicit threshold'
        from erp_freshness
        where updated_at is not null and (
            threshold_hours <> case entity when 'item_master' then 168 when 'bom' then 168
                when 'production_plan' then 48 else 24 end
            or exists (select 1 from audit_event a where a.action = 'erp.freshness' and a.entity_id = erp_freshness.entity)
        );
        insert into erp_sync_policy_version
            (connection_id, revision, effective_from, cadence, local_time, time_zone, actor, reason)
        select id, 1, date '0001-01-01', split_part(schedule, ' ', 1),
            split_part(schedule, ' ', 2)::time, 'Asia/Kolkata', 'system', 'Existing connection schedule'
        from erp_connection where schedule ~ '^(daily|hourly) ([01][0-9]|2[0-3]):[0-5][0-9]$';
    """)

    role = context.config.attributes.get("app_role")
    if not role:
        raise RuntimeError("run migrations through p2p.cli to supply the app login")
    quoted = '"' + str(role).replace('"', '""') + '"'
    op.execute(f"revoke update, delete on erp_sync_policy_version, erp_freshness_policy_version from {quoted}")


def downgrade() -> None:
    op.execute("drop table erp_freshness_policy_version, erp_sync_policy_version")
