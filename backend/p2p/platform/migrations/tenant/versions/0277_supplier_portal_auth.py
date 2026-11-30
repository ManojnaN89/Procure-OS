"""Supplier portal memberships, sessions, rate windows and versioned policy."""

from alembic import context, op

revision = "0277"
down_revision = "0276"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        create table supplier_portal_user (
            id bigint generated always as identity primary key,
            supplier_code text not null references supplier(code) deferrable initially deferred,
            contact_id bigint not null,
            canonical_email text not null,
            enabled boolean not null,
            revision integer not null check (revision > 0),
            created_by bigint not null,
            created_at timestamptz not null,
            unique (supplier_code, canonical_email)
        )
    """)
    op.execute("""
        create table supplier_portal_policy_version (
            revision integer primary key check (revision > 0),
            effective_from date not null,
            policy jsonb not null,
            finance_review_sla_hours integer not null default 24 check (finance_review_sla_hours > 0),
            created_by bigint,
            created_at timestamptz not null default now(),
            reason text not null
        )
    """)
    op.execute("""
        insert into supplier_portal_policy_version (revision, effective_from, policy, reason)
        values (1, '0001-01-01', '{
            "otp_digits": 6, "otp_ttl_seconds": 600, "otp_max_attempts": 5, "resend_seconds": 30,
            "auth_window_seconds": 600, "code_request_limit": 4, "verify_request_limit": 12,
            "session_ttl_seconds": 28800, "upload_limit": 3, "upload_window_seconds": 60,
            "max_upload_bytes": 5000000, "account_suffix_digits": 4, "page_default": 20, "page_max": 100
        }', 'Initial supplier portal policy')
    """)
    op.execute("""
        create table supplier_portal_session (
            id bigint generated always as identity primary key,
            user_id bigint not null references supplier_portal_user(id),
            principal_revision integer not null,
            token_hash text unique not null,
            issued_at timestamptz not null,
            expires_at timestamptz not null,
            revoked_at timestamptz,
            policy_revision integer not null references supplier_portal_policy_version(revision)
        )
    """)
    op.execute("""
        create table supplier_portal_rate_hit (
            bucket text not null,
            hit_at timestamptz not null
        )
    """)
    op.execute("create index supplier_portal_rate_window on supplier_portal_rate_hit (bucket, hit_at)")
    role = context.config.attributes.get("app_role")
    if not role:
        raise RuntimeError("run migrations through p2p.cli")
    quoted_role = '"' + str(role).replace('"', '""') + '"'
    op.execute(f"revoke update, delete on supplier_portal_policy_version, supplier_portal_rate_hit from {quoted_role}")


def downgrade() -> None:
    op.drop_table("supplier_portal_rate_hit")
    op.drop_table("supplier_portal_session")
    op.drop_table("supplier_portal_policy_version")
    op.drop_table("supplier_portal_user")
