"""The view budget_use names the bill and the receipt behind a row

Revision ID: 0302
Revises: 0301
# chained by the integrator

The Budgets page lists, per budget, the documents that used it (owner, 12 Dec), and their amounts must add up to the
page's columns. So the one view that counts what is used also says which bill (`invoice_no`: a bill without an order
while it waits or is approved, and an actual booked when a bill is paid) and which goods receipt (`gr_no`: an actual
booked at receipt) each row comes from. The rows and amounts are unchanged; the two columns are added at the end.
"""

import importlib.util
from pathlib import Path

from alembic import op

revision = "0302"
down_revision = "0301"
branch_labels = None
depends_on = None

# an order line is exempt when every request it serves is (a line with no source is counted)
EXEMPT = """coalesce((select bool_and(x.budget_exempt) from po_line_source s join request x on x.no = s.request_no
        where s.po_no = pl.po_no and s.po_line_no = pl.line_no and s.status <> 'cancelled'), false)
        or coalesce(r.budget_exempt, false)"""

VIEW = f"""
create or replace view budget_use as
select 'request'::text as part, l.request_no, l.line_no as request_line_no, null::text as po_no,
       null::int as po_line_no, a.gl_code::text as gl_code, a.cost_centre_code, r.department_code,
       coalesce(l.delivery_location, r.ship_to_location) as charge_location,
       coalesce((select c.location_code from cost_centre c where c.code = a.cost_centre_code),
                l.delivery_location, r.ship_to_location) as location_code,
       null::text as period, a.amount, a.seq as allocation_seq, null::text as invoice_no, null::text as gr_no
from request_line l
join request r on r.no = l.request_no
join pr_line_allocation a on a.request_no = l.request_no and a.line_no = l.line_no
where r.status in ('submitted', 'approved') and l.status in ('open', 'sourcing') and a.gl_code is not null
  and not r.budget_exempt
union all
select 'request', l.request_no, l.line_no, null, null, l.gl_code::text, l.cost_centre_code, r.department_code,
       coalesce(l.delivery_location, r.ship_to_location),
       coalesce((select c.location_code from cost_centre c where c.code = l.cost_centre_code),
                l.delivery_location, r.ship_to_location),
       null, round(l.qty * coalesce(l.est_price, 0), 2), null::int, null::text, null::text
from request_line l join request r on r.no = l.request_no
where r.status in ('submitted', 'approved') and l.status in ('open', 'sourcing') and l.gl_code is not null
  and not r.budget_exempt
  and not exists (select 1 from pr_line_allocation a where a.request_no = l.request_no and a.line_no = l.line_no)
union all
select 'order', pl.request_no, pl.request_line_no, pl.po_no, pl.line_no, a.gl_code::text, a.cost_centre_code,
       r.department_code, coalesce(l.delivery_location, r.ship_to_location, p.ship_to_location),
       coalesce((select c.location_code from cost_centre c where c.code = a.cost_centre_code),
                p.ship_to_location, l.delivery_location, r.ship_to_location),
       null::text,
       greatest(0, a.amount - coalesce((select sum(x.amount) from budget_actual x
            where x.po_no = pl.po_no and x.po_line_no = pl.line_no and x.allocation_seq = a.seq), 0)),
       a.seq, null::text, null::text
from po_line pl
join po p on p.no = pl.po_no
join po_line_allocation a on a.po_no = pl.po_no and a.line_no = pl.line_no
left join request_line l on l.request_no = pl.request_no and l.line_no = pl.request_line_no
left join request r on r.no = pl.request_no
where pl.status not in ('cancelled', 'closed') and p.status not in ('cancelled', 'rejected', 'closed')
  and a.gl_code is not null and not ({EXEMPT})
union all
select 'order', pl.request_no, pl.request_line_no, pl.po_no, pl.line_no,
       coalesce(l.gl_code, pl.gl_code)::text, l.cost_centre_code, r.department_code,
       coalesce(l.delivery_location, r.ship_to_location, p.ship_to_location),
       coalesce((select c.location_code from cost_centre c where c.code = l.cost_centre_code),
                p.ship_to_location, l.delivery_location, r.ship_to_location),
       null::text,
       greatest(0, round(pl.qty * pl.unit_price, 2)
           - coalesce((select sum(a.amount) from budget_actual a
                where a.po_no = pl.po_no and a.po_line_no = pl.line_no), 0)),
       null::int, null::text, null::text
from po_line pl join po p on p.no = pl.po_no
left join request_line l on l.request_no = pl.request_no and l.line_no = pl.request_line_no
left join request r on r.no = pl.request_no
where pl.status not in ('cancelled', 'closed') and p.status not in ('cancelled', 'rejected', 'closed')
  and coalesce(l.gl_code, pl.gl_code) is not null and not ({EXEMPT})
  and not exists (select 1 from po_line_allocation a where a.po_no = pl.po_no and a.line_no = pl.line_no)
union all
select 'order', null::text, null::int, null::text, null::int, il.gl_code::text, il.cost_centre_code,
       cc.department_code, il.location_code, il.location_code, null::text, il.taxable, null::int,
       il.invoice_no::text, null::text
from invoice_line il join invoice i on i.no = il.invoice_no
left join cost_centre cc on cc.code = il.cost_centre_code
where i.kind = 'non_po' and il.po_no is null and il.gl_code is not null
  and i.status in ('awaiting_approval', 'approved', 'part_paid')
union all
select 'spent', a.request_no, a.request_line_no, a.po_no, a.po_line_no, a.gl_code::text,
       coalesce(l.cost_centre_code, a.cost_centre_code), r.department_code,
       coalesce(l.delivery_location, r.ship_to_location, a.location_code),
       coalesce((select c.location_code from cost_centre c
                 where c.code = coalesce(l.cost_centre_code, a.cost_centre_code)),
                a.location_code, l.delivery_location, r.ship_to_location),
       a.period, a.amount, a.allocation_seq, a.invoice_no::text, a.gr_no::text
from budget_actual a
left join request_line l on l.request_no = a.request_no and l.line_no = a.request_line_no
left join request r on r.no = a.request_no
where a.gl_code is not null and not coalesce(r.budget_exempt, false)
  and not coalesce((select bool_and(x.budget_exempt) from po_line_source s join request x on x.no = s.request_no
       where s.po_no = a.po_no and s.po_line_no = a.po_line_no and s.status <> 'cancelled'), false)
"""  # noqa: S608 - fixed fragments only


def _view_0297() -> str:
    path = Path(__file__).with_name("0297_budget_exempt_requests.py")
    spec = importlib.util.spec_from_file_location("migration_0297", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return str(module.VIEW)


def upgrade() -> None:
    op.execute(VIEW)


def downgrade() -> None:
    op.execute("drop view budget_use")
    op.execute(_view_0297())
