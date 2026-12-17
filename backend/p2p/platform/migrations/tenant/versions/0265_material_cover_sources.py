"""Use the same purchase-order source quantities for dated supply and material-request cover.

Revision ID: 0265
Revises: 0264
"""

from alembic import op

revision = "0265"
down_revision = "0264"
branch_labels = None
depends_on = None

# Cutover orders may still name their single request directly. Never fall back for a cancelled source.
_SOURCE_SUPPLY = """
    create view po_source_supply as
    with sources as (
        select s.po_no, s.po_line_no, s.request_no, s.request_line_no, s.qty, s.received_qty, s.need_by
        from po_line_source s where s.status <> 'cancelled'
        union all
        select l.po_no, l.line_no, l.request_no, l.request_line_no, l.qty, l.received_qty, l.need_by
        from po_line l
        where l.request_no is not null and l.request_line_no is not null
          and not exists (
              select 1 from po_line_source s where s.po_no = l.po_no and s.po_line_no = l.line_no
          )
    ), balances as (
        select s.po_no, s.po_line_no, s.request_no, s.request_line_no, s.qty, s.received_qty,
               coalesce(l.base_qty, l.qty) / l.qty as base_per_unit,
               greatest(s.qty - s.received_qty, 0) as remaining,
               l.short_closed_qty - coalesce(sum(greatest(s.qty - s.received_qty, 0)) over (
                   partition by s.po_no, s.po_line_no
                   order by coalesce(s.need_by, l.need_by), s.request_no, s.request_line_no
                   rows between unbounded preceding and 1 preceding
               ), 0) as closing
        from sources s
        join po_line l on l.po_no = s.po_no and l.line_no = s.po_line_no
        join po p on p.no = s.po_no
        where l.status <> 'cancelled' and p.status <> 'cancelled' and l.qty > 0 and s.qty > 0
    )
    select po_no, po_line_no, request_no, request_line_no, base_per_unit,
           round(qty * base_per_unit, 4) as ordered_base,
           round((received_qty + least(remaining, greatest(closing, 0))) * base_per_unit, 4) as done_base
    from balances
"""

_SOURCE_DONE = """
    select request_no, request_line_no, sum(done_base) as done
    from po_source_supply group by request_no, request_line_no
"""
_LEGACY_DONE = """
    select request_no, request_line_no,
           sum((received_qty + short_closed_qty) * coalesce(base_qty, qty) / qty) as done
    from po_line where status <> 'cancelled' and qty > 0 group by request_no, request_line_no
"""
_COVER = """
    create or replace view material_request_cover as
    with done as ({done}),
    links as (
        select b.mr_line_id, b.qty, coalesce(d.done, 0) as done,
               coalesce(sum(b.qty) over (partition by b.request_no, b.request_line_no order by m.need_by, b.id
                                         rows between unbounded preceding and 1 preceding), 0) as before
        from material_request_buy b
        join material_request_line m on m.id = b.mr_line_id
        join request_line rl on rl.request_no = b.request_no and rl.line_no = b.request_line_no
        join request r on r.no = b.request_no
        left join done d on d.request_no = b.request_no and d.request_line_no = b.request_line_no
        where m.status <> 'cancelled' and rl.status <> 'cancelled' and r.status not in ('cancelled', 'rejected')
    )
    select l.id, l.mr_no, l.line_no, l.item_code, l.location_code, l.uom, l.need_qty, l.reserved_qty, l.issued_qty,
           l.need_by, l.status, coalesce(c.requested, 0) as requested_qty
    from material_request_line l
    left join (
        select mr_line_id, sum(greatest(qty - greatest(done - before, 0), 0)) as requested from links group by mr_line_id
    ) c on c.mr_line_id = l.id
"""


def upgrade() -> None:
    op.execute(_SOURCE_SUPPLY)
    op.execute(_COVER.format(done=_SOURCE_DONE))


def downgrade() -> None:
    op.execute(_COVER.format(done=_LEGACY_DONE))
    op.execute("drop view po_source_supply")
