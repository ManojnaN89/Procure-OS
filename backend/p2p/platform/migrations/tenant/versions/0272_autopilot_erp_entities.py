"""Expand ERP sync results and keep current external observations."""

from alembic import op

revision = "0272"
down_revision = "0268"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        alter table erp_sync_run drop constraint erp_sync_run_status_check,
            add constraint erp_sync_run_status_check
                check (status in ('running', 'done', 'complete', 'partial', 'failed')),
            add column policy_revision integer,
            add column entities jsonb not null default '{}',
            add column scheduled_for timestamptz,
            add column mrp_completed boolean not null default false;
        create unique index erp_sync_scheduled_slot on erp_sync_run (connection_id, scheduled_for)
            where scheduled_for is not null;
        alter table erp_sync_record drop constraint erp_sync_record_outcome_check,
            add constraint erp_sync_record_outcome_check
                check (outcome in ('loaded', 'updated', 'unchanged', 'rejected', 'ignored')),
            add column row_no integer,
            add column source_at timestamptz,
            add column refusals jsonb not null default '{}';
        create table erp_document_observation (
            external_system text not null,
            entity text not null,
            external_key text not null,
            payload jsonb not null,
            version_hash text not null,
            source_at timestamptz,
            active boolean not null,
            sync_id bigint references erp_sync_run (id),
            accepted_at timestamptz not null default now(),
            primary key (external_system, entity, external_key)
        );
        create table erp_item_supplier_source (
            id bigint generated always as identity primary key,
            item_code text not null references item (code),
            supplier_code text not null references supplier (code),
            location_code text references location (code),
            supplier_item_code text,
            order_uom text not null,
            status text not null,
            external_system text not null,
            external_key text not null,
            unique nulls not distinct (item_code, supplier_code, location_code)
        );
        create table erp_sync_observation (
            connection_id bigint not null references erp_connection (id),
            entity text not null,
            last_synced_at timestamptz not null,
            last_run_id bigint not null references erp_sync_run (id),
            primary key (connection_id, entity)
        );
        insert into erp_sync_observation
            select r.connection_id, f.entity, f.last_synced_at, f.last_run_id
            from erp_freshness f join erp_sync_run r on r.id = f.last_run_id
            where f.last_synced_at is not null;
    """)


def downgrade() -> None:
    op.execute("""
        drop table erp_sync_observation, erp_item_supplier_source, erp_document_observation;
        delete from erp_sync_record where outcome in ('ignored', 'unchanged');
        alter table erp_sync_record drop column row_no, drop column source_at, drop column refusals,
            drop constraint erp_sync_record_outcome_check,
            add constraint erp_sync_record_outcome_check check (outcome in ('loaded', 'updated', 'rejected'));
        update erp_sync_run set status = 'done' where status = 'complete';
        update erp_sync_run set status = 'failed' where status = 'partial';
        alter table erp_sync_run drop column policy_revision, drop column entities,
            drop column scheduled_for, drop column mrp_completed,
            drop constraint erp_sync_run_status_check,
            add constraint erp_sync_run_status_check check (status in ('running', 'done', 'failed'));
    """)
