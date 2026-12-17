"""Consolidation at sourcing (WP10, A11.1): the proposal a buyer confirms, and the request lines it holds

A `consolidation_proposal` is one group of approved request lines with the same item, place, supplier and unit, and the
whole comparison table (options A, B, C, D and X with every figure and reason) that the engine worked out. It keeps the
rule version *and* the values it used, the figures, the assumptions and the risks, so a re-run is reproducible and the
buyer sees exactly what was priced (rule 8). `saving` is the recommendation's saving on the comparison total, a
management figure that never reaches the order (rule 2: the engine, not a model, computes it).

A `consolidation_line` holds one request line while the proposal waits. At most one live hold per request line, so two
proposals can never hold the same line; a line released or ordered frees the next proposal (or the ordinary order).

Revision ID: 0258
Revises: 0257

# chained by the integrator
"""

from alembic import op

revision = "0258"
down_revision = "0257"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table consolidation_proposal (
            id bigserial primary key,
            item_code text not null,
            location_code text not null,
            uom text,
            supplier_code text not null,
            legal_entity_code text,
            price_basis text not null check (price_basis in ('price_list', 'contract', 'quote', 'last_paid')),
            price_record_id bigint references price_record (id),
            quote_no text references quote (no),
            status text not null default 'proposed'
                check (status in ('proposed', 'confirmed', 'rejected', 'superseded', 'lapsed')),
            rule_version integer not null,
            settings jsonb not null,
            options jsonb not null,
            recommended text check (recommended in ('A', 'B', 'C', 'D')),
            chosen text check (chosen in ('A', 'B', 'C', 'D')),
            figures jsonb,
            assumptions jsonb,
            risks jsonb,
            saving numeric(18,2),
            explanation text,
            explanation_source text check (explanation_source in ('template', 'ai')),
            recommendation_id bigint references recommendation (id),
            created_at timestamptz not null default now(),
            created_by text not null,
            confirmed_by_user bigint,
            confirmed_at timestamptz,
            decision_reason text,
            superseded_by bigint references consolidation_proposal (id)
        )
        """
    )
    # one live proposal per lane: a second run of the engine, from the worker or the screen, meets the first
    op.execute(
        "create unique index consolidation_one_live on consolidation_proposal "
        "(item_code, location_code, supplier_code) where status = 'proposed'"
    )
    op.execute("create index consolidation_proposal_by_status on consolidation_proposal (status, created_at desc)")
    op.execute(
        """
        create table consolidation_line (
            proposal_id bigint not null references consolidation_proposal (id) on delete cascade,
            request_no text not null,
            request_line_no integer not null,
            qty numeric(18,4) not null check (qty > 0),
            need_by date not null,
            unit_price numeric(18,4),
            est_price numeric(18,4),
            state text not null default 'held' check (state in ('held', 'ordered', 'released')),
            primary key (proposal_id, request_no, request_line_no),
            foreign key (request_no, request_line_no) references request_line (request_no, line_no)
        )
        """
    )
    op.execute(
        "create unique index consolidation_line_one_hold on consolidation_line (request_no, request_line_no) "
        "where state = 'held'"
    )


def downgrade() -> None:
    op.execute("drop table consolidation_line")
    op.execute("drop table consolidation_proposal")
