"""Company AI provider credentials and task routes."""

from alembic import op

revision = "0288"
down_revision = "0287"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table model_call add column provider_attempts jsonb")
    op.execute("""
        create table ai_model_config (
            kind text not null,
            name text not null,
            credential text,
            key_suffix text,
            route jsonb,
            primary key (kind, name),
            check (
                (kind = 'provider' and credential is not null and key_suffix is not null and route is null)
                or (kind = 'route' and credential is null and key_suffix is null and route is not null)
            )
        )
    """)


def downgrade() -> None:
    op.execute("drop table ai_model_config")
    op.execute("alter table model_call drop column provider_attempts")
