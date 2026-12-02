"""Client provisioning progress, pending invites, and an insert-only control audit."""

from alembic import context, op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    role = context.config.attributes["app_role"]
    app = '"' + str(role).replace('"', '""') + '"'
    op.execute("""
        create table client_onboarding (
            slug varchar(32) primary key,
            tenant_id integer unique references tenant (id) on delete cascade,
            request jsonb not null,
            stage text not null,
            updated_at timestamptz not null default now()
        )
        """)
    op.execute("""
        create table user_invite (
            user_id integer primary key references app_user (id) on delete cascade,
            digest text,
            expires_at timestamptz,
            accepted_at timestamptz
        )
        """)
    op.execute("""
        create table audit_event (
            id bigint generated always as identity primary key,
            at timestamptz not null default now(),
            actor_type text not null,
            actor_id text not null,
            action text not null,
            entity text not null,
            entity_id text not null,
            before jsonb,
            after jsonb,
            reason text,
            rule_version text,
            model text,
            prompt_version text
        )
        """)
    op.execute(f"grant select, insert, update on client_onboarding, user_invite to {app}")
    op.execute(f"grant select, insert on audit_event to {app}")
    op.execute(f"grant usage, select on sequence audit_event_id_seq to {app}")


def downgrade() -> None:
    for table in ("audit_event", "user_invite", "client_onboarding"):
        op.drop_table(table)
