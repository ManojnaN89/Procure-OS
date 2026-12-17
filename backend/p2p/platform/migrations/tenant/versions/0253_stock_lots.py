"""Stock held by batch: the batch of a receipt line, its dates, and what is left of it here

A `stock_lot` is one batch of one item at one place, as it arrived on one receipt line: the batch number the supplier
used, the manufacturing date and the expiry date. `stock_movement.lot_id` says which batch a movement moved, so what is
left of a batch is the sum of its movements, exactly as `stock_level` sums an item's; `stock_batch_level` shows it per
batch and quality. Every movement of an item that is not kept by batch has no batch, and the stock that no batch accounts
for (an opening balance, a count, a hold taken by hand) stays in the item's total: `receiving/batches.py` keeps the two
in step.

`goods_receipt` lines keep what was typed for the batch (`batch_no`, `mfg_date`, `expiry_date`) beside `lot_id`, so a
receipt reads as it was posted.

A batch waits for its inspection like any goods that need one (`status`): `received` came in and is usable at once,
`quarantine` waits for the inspection, `released` is what an inspection let through. `released_by` and `released_at` name
the person who released it (never the receiver, block 9's separation), and the certificate a category requires is a stored
document (`certificate_document_id`) with the number it carries and who verified it.

Revision ID: 0253
Revises: 0252

# chained by the integrator
"""

from alembic import op

revision = "0253"
down_revision = "0252"
branch_labels = None
depends_on = None

BATCH_LEVEL = """
    create view stock_batch_level as
    select l.id as lot_id, l.item_code, l.location_code, l.batch_no, l.mfg_date, l.expiry_date, l.status,
           l.gr_no, l.gr_line_no, l.released_by, l.released_at,
           l.certificate_no, l.certificate_document_id, l.certificate_verified_by, l.certificate_verified_at,
           l.created_at,
           coalesce(sum(case when s.type in ('receipt', 'transfer_in', 'adjust', 'requalify') then s.qty else -s.qty end)
                    filter (where s.quality = 'usable'), 0) as on_hand
    from stock_lot l
    left join stock_opening o on o.item_code = l.item_code and o.location_code = l.location_code
    left join stock_movement s on s.lot_id = l.id and (o.as_of is null or s.date >= o.as_of)
    -- a receipt reversed whole no longer holds its batch: its units are out of the books, so the batch is not stock
    where l.gr_no is null
       or exists (select 1 from goods_receipt g where g.no = l.gr_no and g.status = 'posted')
    group by l.id
"""


def upgrade() -> None:
    op.execute(
        """
        create table stock_lot (
            id bigserial primary key,
            item_code text not null references item (code),
            location_code text not null references location (code),
            batch_no text not null,
            mfg_date date,
            expiry_date date,
            gr_no text references goods_receipt (no),
            gr_line_no integer,
            status text not null default 'received' check (status in ('received', 'quarantine', 'released')),
            released_by text,
            released_at timestamptz,
            certificate_no text,
            certificate_document_id bigint references document (id),
            certificate_verified_by text,
            certificate_verified_at timestamptz,
            created_at timestamptz not null default now(),
            check (expiry_date is null or mfg_date is null or expiry_date >= mfg_date)
        )
        """
    )
    op.execute("create unique index stock_lot_receipt on stock_lot (gr_no, gr_line_no) where gr_no is not null")
    op.execute("create index stock_lot_place on stock_lot (item_code, location_code)")
    op.execute("alter table stock_movement add column lot_id bigint references stock_lot (id)")
    op.execute("create index stock_movement_lot on stock_movement (lot_id)")
    op.execute(
        "alter table gr_line add column batch_no text, add column mfg_date date, add column expiry_date date, "
        "add column lot_id bigint references stock_lot (id)"
    )
    op.execute(BATCH_LEVEL)


def downgrade() -> None:
    op.execute("drop view stock_batch_level")
    op.execute(
        "alter table gr_line drop column lot_id, drop column expiry_date, drop column mfg_date, drop column batch_no"
    )
    op.execute("drop index stock_movement_lot")
    op.execute("alter table stock_movement drop column lot_id")
    op.execute("drop index stock_lot_place")
    op.execute("drop index stock_lot_receipt")
    op.execute("drop table stock_lot")
