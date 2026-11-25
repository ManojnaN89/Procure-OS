"""The reservation an ERP-owned company is told about (Q2: advisory and posted)

Revision ID: 0235
Revises: 0217

When the ERP owns inventory (`inventory_owner` = erp), the platform still works out what each material request line should
have set aside, but that figure is advice: the shelf is the ERP's. Each piece of advice is handed over, one row per
material request line holding the figure last advised and whether the ERP has taken it. A company whose stock the
platform owns (the default) writes nothing here.
"""

from alembic import op

revision = "0235"
down_revision = "0217"  # chained by the integrator
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table reservation_post (
            mr_line_id bigint primary key references material_request_line (id) on delete cascade,
            mr_no text not null,
            line_no integer not null,
            item_code text not null,
            location_code text not null,
            qty numeric(18,4) not null check (qty >= 0),
            state text not null default 'advised' check (state in ('advised', 'posted', 'failed')),
            external_ref text,
            attempts integer not null default 1 check (attempts > 0),
            advised_by text,
            advised_at timestamptz not null default now(),
            posted_at timestamptz
        )
        """
    )
    # what the connector still has to hand over, which is a short list every time
    op.execute("create index reservation_post_waiting on reservation_post (state) where state = 'advised'")


def downgrade() -> None:
    op.execute("drop index reservation_post_waiting")
    op.execute("drop table reservation_post")
