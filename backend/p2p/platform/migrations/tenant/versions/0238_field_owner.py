"""Who owns a field: the ERP or the platform (WP12 12.2, G10)

One row per field of a master a sync may touch, naming who may change it. The ERP writes only what it owns, the masters
import and the screens only what the platform owns, so neither overwrites the other: an ERP price is not replaced by a
spreadsheet, and a GST rate the administrator keeps is not replaced by the ERP.

The item's fields are seeded as they stand today (`erp/master_sync.py` wrote the twelve the ERP keeps; GST, HSN and the
ABC class were already the administrator's). A field with no row is the platform's: a sync may not write what the matrix
does not grant it.

# chained by the integrator
"""

from alembic import op

revision = "0238"
down_revision = "0236"  # chained by the integrator
branch_labels = None
depends_on = None

ERP = (
    "code",
    "name",
    "description",
    "category_code",
    "kind",
    "base_uom",
    "purchase_uom",
    "moq",
    "standard_price",
    "default_lead_days",
    "make_or_buy",
    "lot_size_min",
    "low_level_code",
)
PLATFORM = (
    "hsn_sac",
    "gst_rate_before",
    "gst_rate_after",
    "gst_rate_alt_before",
    "gst_rate_alt_after",
    "gst_rate_change_date",
    "abc_class",
    "stocked",
    "capex",
    "inspection_required",
    "hazardous",
    "active",
    "default_gl",
    "brand",
    "pack_size",
)


def upgrade() -> None:
    op.execute(
        """
        create table field_owner (
            entity text not null,
            field text not null,
            owner text not null check (owner in ('erp', 'platform')),
            set_by integer,
            set_at timestamptz not null default now(),
            primary key (entity, field)
        )
        """
    )
    for field in ERP:
        op.execute(
            f"insert into field_owner (entity, field, owner) values ('item', '{field}', 'erp') "  # noqa: S608
            "on conflict do nothing"
        )
    for field in PLATFORM:
        op.execute(
            f"insert into field_owner (entity, field, owner) values ('item', '{field}', 'platform') "  # noqa: S608
            "on conflict do nothing"
        )


def downgrade() -> None:
    op.execute("drop table field_owner")
