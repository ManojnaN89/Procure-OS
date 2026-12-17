"""Versioned AI capability controls and the scoped activity feed."""

import json

from alembic import context, op
from sqlalchemy import text

from p2p.agents.ai_policy_defaults import BASELINE

revision = "0279"
down_revision = "0281"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        create table ai_capability_policy_version (
            capability text not null,
            effective_from date not null,
            revision integer not null,
            enabled boolean not null,
            parameters jsonb not null,
            reason text not null,
            created_at timestamptz not null,
            created_by text not null,
            primary key (capability, revision)
        );
        create index ai_capability_effective on ai_capability_policy_version
            (capability, effective_from desc, revision desc);
        create table ai_feed_entry (
            id bigserial primary key,
            source_key text not null unique,
            source_kind text not null check (source_kind in ('autopilot', 'agent')),
            capability text not null,
            case_key text not null,
            subject_type text not null,
            subject_ref text not null,
            subject_version text,
            occurred_at timestamptz not null,
            outcome text not null,
            scope_refs jsonb not null,
            why text not null,
            fact_refs jsonb not null,
            recommendation_id bigint references recommendation(id),
            run_id integer references agent_run(id),
            undo_ref text,
            undo_deadline timestamptz
        );
        create index ai_feed_case on ai_feed_entry (case_key, id);
        create index ai_feed_capability on ai_feed_entry (capability, id);
        create table ai_mutation_receipt (
            actor_id integer not null,
            path text not null,
            request_key text not null,
            body_hash text not null,
            response jsonb not null,
            primary key (actor_id, path, request_key)
        )
    """)
    op.get_bind().execute(
        text("""
            insert into ai_capability_policy_version
                (capability, effective_from, revision, enabled, parameters, reason, created_at, created_by)
            values (:key, date '0001-01-01', 0, false, cast(:params as jsonb), 'Initial policy', now(), 'migration')
        """),
        [{"key": key, "params": json.dumps(params)} for key, params in BASELINE.items()],
    )
    role = context.config.attributes.get("app_role")
    if not role:
        raise RuntimeError("Run migrations through p2p.cli with the app database role")
    quoted_role = '"' + str(role).replace('"', '""') + '"'
    op.execute(
        f"revoke update, delete on ai_capability_policy_version, ai_feed_entry, ai_mutation_receipt from {quoted_role}"
    )


def downgrade() -> None:
    op.execute("drop table ai_mutation_receipt, ai_feed_entry, ai_capability_policy_version")
