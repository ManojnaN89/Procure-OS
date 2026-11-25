"""Units of measure the ERP sends, converted to ours (WP12 12.4)

An item is kept in one unit (`item.base_uom`) and a client's ERP may send another: litres where we keep millilitres, a
box of twenty where we keep pieces. The factor is data, per item and per pair, so the conversion is reproducible and a
missing one is a refusal with a reason rather than a guessed quantity (the order's line keeps the ERP's unit in `qty` and
our own converted quantity in `base_qty`).

# chained by the integrator
"""

from alembic import op

revision = "0240"
down_revision = "0239"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table item_uom_conversion (
            id bigserial primary key,
            item_code text not null references item (code) on delete cascade,
            from_uom text not null,
            to_uom text not null,
            factor numeric(18,6) not null check (factor > 0),
            note text,
            created_at timestamptz not null default now(),
            unique (item_code, from_uom, to_uom),
            check (from_uom <> to_uom)
        )
        """
    )


def downgrade() -> None:
    op.execute("drop table item_uom_conversion")
