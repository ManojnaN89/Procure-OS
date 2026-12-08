"""Quote terms that make up the delivered cost and the price basis, and the coded reason of an award.

All optional on a quote. Insurance and a one-off charge (tooling, pattern) join freight and packing in the delivered
cost; `freight_included` says who pays the freight; a price is firm unless the quote says it is linked to a metal
(`price_metal`, with its base rate per `price_base_uom`). An order carries insurance and one-off charges as its own
charge types. `award.reason_code` is the pick-list reason for choosing a supplier other than the recommended one.
"""

from alembic import op

revision = "0295"
down_revision = "0294"
branch_labels = None
depends_on = None

REASONS = (
    "earlier_delivery", "quality_concern", "cannot_supply_full", "commercial_terms", "other",
)  # fmt: skip


def upgrade() -> None:
    op.execute("""
        alter table quote
            add column insurance numeric(18,2) not null default 0 check (insurance >= 0),
            add column one_off_charge numeric(18,2) not null default 0 check (one_off_charge >= 0),
            add column one_off_label text,
            add column freight_included boolean,
            add column price_basis text not null default 'firm' check (price_basis in ('firm', 'linked')),
            add column price_metal text,
            add column price_base_rate numeric(18,2) check (price_base_rate >= 0),
            add column price_base_uom text,
            add constraint quote_linked_price_names_metal check (price_basis = 'firm' or price_metal is not null)
    """)
    op.execute("""
        alter table supplier_portal_quote_draft
            add column packing_forwarding numeric(18,2) check (packing_forwarding >= 0),
            add column insurance numeric(18,2) check (insurance >= 0),
            add column one_off_charge numeric(18,2) check (one_off_charge >= 0),
            add column one_off_label text,
            add column price_basis text check (price_basis in ('firm', 'linked')),
            add column price_metal text,
            add column price_base_rate numeric(18,2) check (price_base_rate >= 0),
            add column price_base_uom text
    """)
    reasons = ", ".join(f"'{r}'" for r in REASONS)
    op.execute(f"alter table award add column reason_code text check (reason_code in ({reasons}))")  # noqa: S608
    op.execute("alter table po_charge drop constraint po_charge_type_check")
    op.execute(
        "alter table po_charge add constraint po_charge_type_check check (type in "
        "('freight', 'packing_forwarding', 'installation', 'other', 'insurance', 'one_off'))"
    )


def downgrade() -> None:
    op.execute("alter table po_charge drop constraint po_charge_type_check")
    op.execute(
        "alter table po_charge add constraint po_charge_type_check check (type in "
        "('freight', 'packing_forwarding', 'installation', 'other'))"
    )
    op.execute("alter table award drop column reason_code")
    op.execute("""
        alter table supplier_portal_quote_draft
            drop column packing_forwarding, drop column insurance, drop column one_off_charge,
            drop column one_off_label, drop column price_basis, drop column price_metal,
            drop column price_base_rate, drop column price_base_uom
    """)
    op.execute("""
        alter table quote
            drop constraint quote_linked_price_names_metal,
            drop column insurance, drop column one_off_charge, drop column one_off_label,
            drop column freight_included, drop column price_basis, drop column price_metal,
            drop column price_base_rate, drop column price_base_uom
    """)
