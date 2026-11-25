"""A stock count a second person approves; only that approval changes the balance

Revision ID: 0243
Revises: 0242

G11: a storekeeper who finds less on the shelf than the books say corrects the check with a reason, and the correction
raises a count proposal. The balance is written only when another person approves it, and then through
`receiving.stock.post_count` (one movement, audited). One proposal waits per item and location. Chained by the
integrator.
"""

from alembic import op

revision = "0243"
down_revision = "0242"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table stock_count_proposal (
            id bigserial primary key,
            check_id bigint references stock_check (id) on delete cascade,
            mr_no text,
            mr_line_id bigint,
            item_code text not null,
            location_code text not null,
            uom text,
            books_qty numeric(18, 4) not null,
            counted_qty numeric(18, 4) not null check (counted_qty >= 0),
            difference numeric(18, 4) not null,
            reason text not null,
            status text not null default 'proposed' check (status in ('proposed', 'approved', 'rejected')),
            proposed_by text not null,
            proposed_at timestamptz not null default now(),
            decided_by text,
            decided_at timestamptz,
            decision_note text
        )
        """
    )
    op.execute(
        "create unique index stock_count_proposal_open on stock_count_proposal (item_code, location_code) "
        "where status = 'proposed'"
    )
    op.execute("create index stock_count_proposal_status on stock_count_proposal (status, proposed_at)")


def downgrade() -> None:
    op.execute("drop table stock_count_proposal")
