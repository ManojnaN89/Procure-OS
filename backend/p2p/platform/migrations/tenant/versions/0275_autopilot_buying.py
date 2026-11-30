"""Versioned RFQ timing and version-bound Autopilot buying evidence."""

from alembic import context, op

revision = "0275"
down_revision = "0268"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        create table autopilot_rfq_policy_version (
            revision integer primary key check (revision > 0),
            effective_from date not null,
            created_at timestamptz not null default now(),
            created_by text not null,
            reason text not null check (btrim(reason) <> ''),
            default_rfq_response_days integer not null check (default_rfq_response_days >= 0),
            rfq_reminder_after_days integer not null check (rfq_reminder_after_days >= 0),
            rfq_max_reminders integer not null check (rfq_max_reminders >= 0)
        )
    """)
    op.execute("""
        insert into autopilot_rfq_policy_version (
            revision, effective_from, created_by, reason,
            default_rfq_response_days, rfq_reminder_after_days, rfq_max_reminders
        ) values (
            1, '0001-01-01', 'service:migration', 'Carry forward company RFQ settings',
            coalesce((select nullif(value, '')::integer from org_setting where key = 'default_rfq_response_days'), 5),
            coalesce((select nullif(value, '')::integer from org_setting where key = 'rfq_reminder_after_days'), 2),
            coalesce((select nullif(value, '')::integer from app_setting where key = 'rfq_max_reminders'), 2)
        )
    """)
    op.execute("""
        alter table rfq add column autopilot_policy_revision integer references autopilot_rfq_policy_version,
                        add column autopilot_cutoff timestamptz,
                        add column autopilot_closed_at timestamptz,
                        add column autopilot_recommendation_id integer references recommendation(id)
    """)
    op.execute("""
        create table autopilot_po_release (
            po_no text not null references po(no),
            version integer not null,
            case_keys text[] not null,
            basis jsonb not null,
            policy_revision integer not null,
            drafted_at timestamptz not null,
            available_at timestamptz not null,
            state text not null check (state in (
                'held', 'releasing', 'sent', 'awaiting_approval', 'stopped', 'undone'
            )),
            capacity_ref bigint,
            reason_code text,
            task_id bigint references task(id),
            undo_actor text,
            undo_at timestamptz,
            undo_reason text,
            external_at timestamptz,
            external_channel text,
            primary key (po_no, version)
        )
    """)
    op.execute("""
        create table autopilot_buying_intent (
            channel text not null,
            intent_ref text not null,
            case_keys text[] not null,
            po_no text,
            version integer,
            log_id bigint,
            claimed_at timestamptz,
            primary key (channel, intent_ref),
            foreign key (po_no, version) references autopilot_po_release(po_no, version)
        )
    """)
    op.execute("create index autopilot_buying_intent_cases on autopilot_buying_intent using gin (case_keys)")
    op.execute("""
        create unique index autopilot_buying_po_channel on autopilot_buying_intent (po_no, version, channel)
        where po_no is not null
    """)
    op.execute("""
        create table autopilot_quote_ingress (
            rfq_no text not null references rfq(no),
            supplier_code text not null,
            source text not null,
            source_ref text not null,
            result jsonb not null,
            primary key (rfq_no, supplier_code, source, source_ref)
        )
    """)
    role = context.config.attributes.get("app_role")
    if not role:
        raise RuntimeError("run migrations through p2p.cli: it names the app's database login")
    quoted_role = '"' + str(role).replace('"', '""') + '"'
    op.execute(f"revoke update, delete on autopilot_rfq_policy_version, autopilot_quote_ingress from {quoted_role}")


def downgrade() -> None:
    op.drop_table("autopilot_quote_ingress")
    op.drop_table("autopilot_buying_intent")
    op.drop_table("autopilot_po_release")
    op.drop_column("rfq", "autopilot_recommendation_id")
    op.drop_column("rfq", "autopilot_closed_at")
    op.drop_column("rfq", "autopilot_cutoff")
    op.drop_column("rfq", "autopilot_policy_revision")
    op.drop_table("autopilot_rfq_policy_version")
