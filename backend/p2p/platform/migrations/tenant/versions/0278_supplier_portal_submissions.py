"""Supplier portal quote revisions, private submissions and write receipts."""

from alembic import context, op

revision = "0278"
down_revision = "0277"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table supplier_bank_candidate drop constraint supplier_bank_candidate_status_check")
    op.execute(
        "alter table supplier_bank_candidate add constraint supplier_bank_candidate_status_check "
        "check (status in ('pending', 'live', 'superseded', 'rejected'))"
    )
    op.execute("""
        create table supplier_portal_quote_draft (
            id bigint generated always as identity,
            supplier_code text not null references supplier(code) deferrable initially deferred,
            rfq_no text not null references rfq(no),
            rfq_revision integer not null,
            author bigint not null,
            revision integer not null,
            state text not null check (state in ('needs_review', 'submitted')),
            file_id bigint references document(id),
            lines jsonb not null,
            issues jsonb not null,
            evidence jsonb not null,
            quote_id text references quote(no),
            policy_revision integer not null,
            primary key (id, revision)
        )
    """)
    op.execute("""
        create table supplier_portal_submission (
            id bigint generated always as identity primary key,
            supplier_code text not null references supplier(code) deferrable initially deferred,
            kind text not null check (kind in ('bank', 'document')),
            slot text not null,
            author text not null,
            revision integer not null,
            state text not null check (state in ('pending', 'verified', 'rejected', 'superseded')),
            protected_fields jsonb not null,
            evidence_file_id bigint references document(id),
            bank_candidate_id bigint unique references supplier_bank_candidate(id),
            submitted_at timestamptz not null,
            policy_revision integer not null,
            task_id bigint references task(id),
            decision_by bigint,
            decided_at timestamptz,
            reason text,
            check ((kind = 'bank') = (bank_candidate_id is not null)),
            unique (supplier_code, kind, slot, revision)
        )
    """)
    op.execute("""
        create unique index supplier_portal_current_submission
        on supplier_portal_submission (supplier_code, kind, slot) where state = 'pending'
    """)
    op.execute("""
        create table supplier_portal_write (
            principal text not null,
            route text not null,
            idempotency_key text not null,
            payload_hash text not null,
            result jsonb not null,
            primary key (principal, route, idempotency_key)
        )
    """)
    for table in ("rfq", "po", "invoice"):
        op.execute(f"alter table {table} add column portal_id bigint generated always as identity unique")
    op.execute("alter table quote drop constraint quote_channel_check")
    op.execute("alter table quote add constraint quote_channel_check check (channel in ('entered', 'email', 'portal'))")
    role = context.config.attributes.get("app_role")
    if not role:
        raise RuntimeError("run migrations through p2p.cli")
    quoted_role = '"' + str(role).replace('"', '""') + '"'
    op.execute(f"revoke update, delete on supplier_portal_write, supplier_portal_quote_draft from {quoted_role}")


def downgrade() -> None:
    op.execute("alter table quote drop constraint quote_channel_check")
    op.execute("update quote set channel = 'entered' where channel = 'portal'")
    op.execute("alter table quote add constraint quote_channel_check check (channel in ('entered', 'email'))")
    for table in ("invoice", "po", "rfq"):
        op.execute(f"alter table {table} drop column portal_id")
    op.drop_table("supplier_portal_write")
    op.drop_table("supplier_portal_submission")
    op.execute("alter table supplier_bank_candidate drop constraint supplier_bank_candidate_status_check")
    op.execute("update supplier_bank_candidate set status = 'superseded' where status = 'rejected'")
    op.execute(
        "alter table supplier_bank_candidate add constraint supplier_bank_candidate_status_check "
        "check (status in ('pending', 'live', 'superseded'))"
    )
    op.drop_table("supplier_portal_quote_draft")
