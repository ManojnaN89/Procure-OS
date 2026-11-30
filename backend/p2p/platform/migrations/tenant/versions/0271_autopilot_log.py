"""Autopilot decision evidence and daily PO capacity."""

from alembic import context, op

revision = "0271"
down_revision = "0270"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        create table autopilot_log (
            id bigint generated always as identity primary key,
            case_key text not null,
            action text not null,
            task_id bigint references task(id),
            attempt_key text not null,
            subject_type text not null,
            subject_ref text not null,
            subject_version text,
            location_code text,
            occurred_at timestamptz not null,
            business_date date not null,
            actor text not null,
            policy_revision integer not null,
            related_rule_versions jsonb not null,
            decision text not null check (decision in ('allow', 'stop', 'trial', 'external', 'disabled')),
            checks jsonb not null,
            reason_code text not null,
            reason_text text not null,
            assignee_id bigint,
            next_action jsonb,
            recommendation_id bigint references recommendation(id),
            evidence jsonb not null,
            phase text not null,
            unique (action, case_key, attempt_key)
        )
    """)
    op.execute("create index autopilot_log_case on autopilot_log (case_key, id)")
    op.execute("create index autopilot_log_task on autopilot_log (task_id, id) where task_id is not null")
    op.execute("create index autopilot_log_subject on autopilot_log (action, subject_type, subject_ref, id desc)")
    op.execute("""
        create table autopilot_day_usage (
            business_date date primary key,
            count integer not null default 0 check (count >= 0),
            taxable numeric(18, 2) not null default 0 check (taxable >= 0)
        )
    """)
    op.execute("""
        create table autopilot_po_capacity (
            po_no text not null,
            version integer not null,
            business_date date not null references autopilot_day_usage(business_date),
            taxable numeric(18, 2) not null check (taxable >= 0),
            state text not null check (state in ('reserved', 'committed', 'released')),
            primary key (po_no, version)
        )
    """)
    role = context.config.attributes.get("app_role")
    if not role:
        raise RuntimeError("run migrations through p2p.cli: it names the app's database login")
    quoted_role = '"' + str(role).replace('"', '""') + '"'
    op.execute(f"revoke update, delete on autopilot_log from {quoted_role}")


def downgrade() -> None:
    op.drop_table("autopilot_po_capacity")
    op.drop_table("autopilot_day_usage")
    op.drop_table("autopilot_log")
