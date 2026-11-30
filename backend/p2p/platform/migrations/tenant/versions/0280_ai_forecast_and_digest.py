"""Forecast snapshots and daily digest delivery keys."""

from alembic import context, op

revision = "0280"
down_revision = "0268"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        create table ai_forecast_snapshot (
            id bigserial primary key,
            location_code text not null references location(code),
            item_code text not null references item(code),
            target_month date not null,
            source_series jsonb not null,
            facts jsonb not null,
            basis text not null,
            rule_revision integer not null,
            recommendation_id bigint not null unique references recommendation(id)
        );
        create table ai_digest_delivery (
            recipient integer not null,
            business_date date not null,
            status text not null check (status in ('queued', 'sent', 'failed')),
            outbox_id text not null unique,
            policy_revision integer not null,
            primary key (recipient, business_date)
        );
        alter table product_demand
            add column source text,
            add column location_code text references location(code),
            add column forecast_revision integer,
            add column forecast_recommendation_id bigint references recommendation(id),
            alter column import_id drop not null,
            drop constraint product_demand_qty_check,
            add constraint product_demand_qty_check check (
                qty > 0 or (qty = 0 and source is not distinct from 'forecast')
            ),
            add constraint product_demand_source_check check (
                (source is null and import_id is not null) or
                (source is not distinct from 'forecast' and kind = 'demand_plan' and
                 import_id is null and location_code is not null and
                 forecast_revision is not null and forecast_recommendation_id is not null)
            );
        create unique index product_demand_forecast_key on product_demand (product_code, location_code, period)
            where source = 'forecast'
    """)
    role = context.config.attributes.get("app_role")
    if not role:
        raise RuntimeError("Run migrations through p2p.cli with the app database role")
    quoted_role = '"' + str(role).replace('"', '""') + '"'
    op.execute(f"revoke update, delete on ai_forecast_snapshot from {quoted_role}")


def downgrade() -> None:
    op.execute("""
        delete from product_demand where source = 'forecast';
        alter table product_demand
            drop constraint product_demand_source_check,
            drop constraint product_demand_qty_check,
            add constraint product_demand_qty_check check (qty > 0),
            alter column import_id set not null,
            drop column source,
            drop column location_code,
            drop column forecast_revision,
            drop column forecast_recommendation_id;
        drop table ai_digest_delivery, ai_forecast_snapshot
    """)
