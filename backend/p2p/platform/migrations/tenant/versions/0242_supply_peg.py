"""The acknowledged incoming a confirmed stock check relies on, and how old the stock it saw was

Revision ID: 0242
Revises: 0241

D-5 (Q11): the store check counts acknowledged incoming that is usable before the need date, and on confirmation it
records which order line it now relies on (`supply_peg`), so MRP and a later check never count the same incoming twice.
The check line keeps the part of its cover that came from that incoming (`from_incoming`) and the day the stock at the
place last moved (`stock_as_of`), which the freshness gate reads. Chained by the integrator.
"""

from alembic import op

revision = "0242"
down_revision = "0241"  # chained by the integrator
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table supply_peg (
            id bigserial primary key,
            po_no text not null,
            po_line_no integer not null,
            item_code text not null,
            location_code text not null,
            mr_no text not null,
            mr_line_id bigint not null references material_request_line (id) on delete cascade,
            qty numeric(18, 4) not null check (qty > 0),
            pegged_by text not null,
            pegged_at date not null,
            created_at timestamptz not null default now(),
            unique (po_no, po_line_no, mr_line_id)
        )
        """
    )
    op.execute("create index supply_peg_order on supply_peg (po_no, po_line_no)")
    op.execute("create index supply_peg_line on supply_peg (mr_line_id)")
    op.execute("alter table stock_check_line add column from_incoming numeric(18, 4) not null default 0")
    op.execute("alter table stock_check_line add column stock_as_of date")


def downgrade() -> None:
    op.execute("alter table stock_check_line drop column stock_as_of")
    op.execute("alter table stock_check_line drop column from_incoming")
    op.execute("drop table supply_peg")
