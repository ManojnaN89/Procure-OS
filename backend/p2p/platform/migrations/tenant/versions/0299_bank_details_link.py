"""Ask a supplier for new bank details after the bank returned a payment (owner, 11 Dec)

Finance asks from the invoice whose last payment came back. The supplier gets a signed link that works once
(`bank_details_link`, one row per link sent, used when the supplier submits); what the supplier enters is an ordinary
pending bank change, so it waits for Finance's call-back check before any payment (`candidate_id`).

Revision ID: 0299
Revises: 0298
"""

from alembic import op

revision = "0299"
down_revision = "0298"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table bank_details_link (
            id bigserial primary key,
            invoice_no text not null references invoice (no),
            payment_no text not null references payment (no),
            supplier_code text not null references supplier (code),
            sent_to text not null,
            asked_by text not null,
            issued_at timestamptz not null default now(),
            expires_at timestamptz not null,
            used_at timestamptz,
            candidate_id bigint references supplier_bank_candidate (id)
        )
        """
    )
    op.execute("create index bank_details_link_invoice on bank_details_link (invoice_no)")


def downgrade() -> None:
    op.execute("drop table bank_details_link")
