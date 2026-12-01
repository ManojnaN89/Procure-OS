"""Keep outgoing email bodies and the recipients who may open them."""

from alembic import context, op

revision = "0285"
down_revision = "0284"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        alter table email_message
            add column inbox_body text,
            add column inbox_is_code boolean not null default false
    """)
    op.execute("""
        create table email_inbox_recipient (
            id bigint generated always as identity primary key,
            email_id integer not null references email_message(id) on delete cascade,
            address text not null,
            user_id bigint,
            supplier_code text,
            contact_id bigint,
            check (num_nonnulls(user_id, contact_id) = 1),
            check ((supplier_code is null) = (contact_id is null))
        )
    """)
    op.execute("create index email_inbox_user on email_inbox_recipient (user_id, email_id) where user_id is not null")
    op.execute("""
        create index email_inbox_supplier on email_inbox_recipient (supplier_code, email_id)
        where supplier_code is not null
    """)
    op.execute("""
        create table email_inbox_read (
            email_id integer not null references email_message(id) on delete cascade,
            principal_kind text not null check (principal_kind in ('staff', 'supplier')),
            principal_id bigint not null,
            read_at timestamptz not null,
            primary key (email_id, principal_kind, principal_id)
        )
    """)
    role = context.config.attributes.get("app_role")
    if not role:
        raise RuntimeError("run migrations through p2p.cli")
    quoted_role = '"' + str(role).replace('"', '""') + '"'
    op.execute(f"revoke update, delete on email_inbox_recipient, email_inbox_read from {quoted_role}")


def downgrade() -> None:
    op.execute("drop table email_inbox_read")
    op.execute("drop table email_inbox_recipient")
    op.execute("alter table email_message drop column inbox_is_code, drop column inbox_body")
