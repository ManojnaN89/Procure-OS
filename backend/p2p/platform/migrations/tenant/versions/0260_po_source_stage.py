"""A request line's derived stage follows every order source, including a consolidated one (WP10, A11.4)

A consolidated `po_line` has no request of its own: its `po_line_source` rows name the request lines it serves. The
stage projection added in 0250 still looked only at `po_line.request_no`, so those sources stayed at `sourcing` after
confirmation and could be ordered again. The same function now reads the source table, and source writes keep the
projection in step. Legacy order lines keep their own link and the existing trigger.

Revision ID: 0260
Revises: 0259

# chained by the integrator
"""

from alembic import op
from sqlalchemy import text

revision = "0260"
down_revision = "0259"
branch_labels = None
depends_on = None

STATE = """
create or replace function p2p_request_line_state(p_request text, p_line integer, p_cancelled timestamptz,
        p_declared text) returns text
language sql stable as $$
    select case
        when p_cancelled is not null then 'cancelled'
        when exists (select 1 from po_line_source s where s.request_no = p_request
                     and s.request_line_no = p_line and s.status <> 'cancelled') then 'ordered'
        when exists (select 1 from po_line pl where pl.request_no = p_request
                     and pl.request_line_no = p_line and pl.status <> 'cancelled') then 'ordered'
        when p_declared in ('sourcing', 'ordered') then p_declared
        when exists (select 1 from sourcing_decision d where d.request_no = p_request and d.line_no = p_line) then 'sourcing'
        else 'open'
    end
$$
"""

SOURCE_AFTER = """
create function p2p_po_line_source_after() returns trigger
language plpgsql as $$
begin
    if tg_op = 'DELETE' then
        perform p2p_set_request_line_state(old.request_no, old.request_line_no);
    else
        perform p2p_set_request_line_state(new.request_no, new.request_line_no);
    end if;
    if tg_op = 'UPDATE' and (new.request_no, new.request_line_no) <> (old.request_no, old.request_line_no) then
        perform p2p_set_request_line_state(old.request_no, old.request_line_no);
    end if;
    return null;
end $$
"""


def upgrade() -> None:
    op.execute(STATE)
    op.execute(SOURCE_AFTER)
    op.execute(
        "create trigger po_line_source_stage after insert or update or delete on po_line_source "
        "for each row execute function p2p_po_line_source_after()"
    )
    op.execute(
        "update request_line l set status = p2p_request_line_state(l.request_no, l.line_no, l.cancelled_at, "
        "l.state_declared) where exists (select 1 from po_line_source s where s.request_no = l.request_no "
        "and s.request_line_no = l.line_no and s.status <> 'cancelled')"
    )


def downgrade() -> None:
    consolidated = (
        op.get_bind()
        .execute(
            text(
                "select exists (select 1 from po_line_source s join po_line l on l.po_no = s.po_no "
                "and l.line_no = s.po_line_no where l.request_no is null)"
            )
        )
        .scalar_one()
    )
    if consolidated:
        raise RuntimeError("cannot downgrade 0260 while a consolidated purchase order exists")
    op.execute("drop trigger po_line_source_stage on po_line_source")
    op.execute("drop function p2p_po_line_source_after()")
    op.execute(
        """
        create or replace function p2p_request_line_state(p_request text, p_line integer, p_cancelled timestamptz,
                p_declared text) returns text
        language sql stable as $$
            select case
                when p_cancelled is not null then 'cancelled'
                when exists (select 1 from po_line pl where pl.request_no = p_request
                             and pl.request_line_no = p_line and pl.status <> 'cancelled') then 'ordered'
                when p_declared in ('sourcing', 'ordered') then p_declared
                when exists (select 1 from sourcing_decision d where d.request_no = p_request
                             and d.line_no = p_line) then 'sourcing'
                else 'open'
            end
        $$
        """
    )
