"""Retry timing for purchase-order dispatch mail."""

from alembic import op

revision = "0293"
down_revision = "0292"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table email_message add column po_retry_at timestamptz")
    op.execute("""
        update email_message m set job_kind = 'po_dispatch'
        from autopilot_buying_intent i
        where i.channel = 'mail' and i.po_no is not null and i.intent_ref = m.message_id and m.status = 'queued'
    """)


def downgrade() -> None:
    op.execute("update email_message set job_kind = 'email' where job_kind = 'po_dispatch'")
    op.execute("alter table email_message drop column po_retry_at")
