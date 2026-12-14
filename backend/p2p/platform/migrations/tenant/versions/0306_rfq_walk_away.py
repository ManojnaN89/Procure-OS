"""The buyer's lower walk-away on an RFQ item (negotiation, N-a): one row each time it is set, never edited.

The latest row of an RFQ line is the walk-away in force, kept no higher than the best landed offer now; the earlier rows
are its history (who, when and why).

Revision ID: 0306
Revises: 0305
"""

from alembic import op

revision = "0306"
down_revision = "0305"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table rfq_walk_away (
            id bigserial primary key,
            rfq_no text not null,
            rfq_line_no integer not null,
            price numeric(18,2) not null check (price > 0),
            best numeric(18,2) not null,
            reason text not null check (length(btrim(reason)) > 0),
            set_by text not null,
            set_at timestamptz not null default now(),
            foreign key (rfq_no, rfq_line_no) references rfq_line (rfq_no, line_no)
        )
        """
    )
    op.execute("create index rfq_walk_away_line on rfq_walk_away (rfq_no, rfq_line_no, id)")


def downgrade() -> None:
    op.execute("drop table rfq_walk_away")
