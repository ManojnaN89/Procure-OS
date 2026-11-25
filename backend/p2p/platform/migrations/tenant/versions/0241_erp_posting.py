"""Posting a document out to the ERP, once (WP12 12.5)

An order can be handed to the client's ERP as a document. The same document number and version posted twice is one
posting: the key is `idempotency_key` (entity, document number and version under one connection), and a posting that
succeeded answers with the ERP's own document number for ever after — a second submit returns it rather than posting
again. The table refuses a `posted` row without that number, so success cannot be claimed without the ERP's answer.

A failure counts an attempt and waits a longer time each time; after the last attempt it is `failed` and a person is
given the case. A waiting or failed posting holds no lock on the order.

# chained by the integrator
"""

from alembic import op

revision = "0241"
down_revision = "0240"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table erp_posting (
            id bigserial primary key,
            connection_id bigint not null references erp_connection (id),
            entity text not null default 'po',
            document_no text not null,
            version integer not null check (version > 0),
            system text not null default 'erp',
            idempotency_key text not null unique,
            status text not null default 'pending' check (status in ('pending', 'posted', 'failed')),
            attempts integer not null default 0 check (attempts >= 0),
            next_attempt_at timestamptz,
            erp_document_no text,
            last_error text,
            task_id bigint,
            posted_at timestamptz,
            created_at timestamptz not null default now(),
            unique (connection_id, entity, document_no, version),
            check (status <> 'posted' or erp_document_no is not null)
        )
        """
    )
    op.execute("create index erp_posting_due on erp_posting (status, next_attempt_at)")


def downgrade() -> None:
    op.execute("drop index erp_posting_due")
    op.execute("drop table erp_posting")
