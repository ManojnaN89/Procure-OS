"""Requisitions for stock from the plan are not charged to a budget

Revision ID: 0297
Revises: 0296
# chained by the integrator

A requisition for stock that the ERP's MRP, the ERP's purchase requisitions or a reorder point asked for follows the
production plan, not a cost centre's budget. `request.budget_exempt` says so (set when the request is submitted, from
`formulas.budget.budget_applies`), and the view `budget_use` leaves out what such a request holds or spends: the request
lines, the order lines made from them (through `po_line_source`, because a consolidated order line has no single request)
and the actuals booked against them. Requests already submitted keep counting until they are submitted again.
"""

import importlib.util
from pathlib import Path

from alembic import op

revision = "0297"
down_revision = "0296"
branch_labels = None
depends_on = None

# an order line is exempt when every request it serves is (a line with no source is counted)
EXEMPT = """coalesce((select bool_and(x.budget_exempt) from po_line_source s join request x on x.no = s.request_no
        where s.po_no = pl.po_no and s.po_line_no = pl.line_no and s.status <> 'cancelled'), false)
        or coalesce(r.budget_exempt, false)"""

VIEW = f"""
create view budget_use as
select 'request'::text as part, l.request_no, l.line_no as request_line_no, null::text as po_no,
       null::int as po_line_no, a.gl_code::text as gl_code, a.cost_centre_code, r.department_code,
       coalesce(l.delivery_location, r.ship_to_location) as charge_location,
       coalesce((select c.location_code from cost_centre c where c.code = a.cost_centre_code),
                l.delivery_location, r.ship_to_location) as location_code,
       null::text as period, a.amount, a.seq as allocation_seq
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
       null, round(l.qty * coalesce(l.est_price, 0), 2), null::int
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
       a.seq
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
       null::int
from po_line pl join po p on p.no = pl.po_no
left join request_line l on l.request_no = pl.request_no and l.line_no = pl.request_line_no
left join request r on r.no = pl.request_no
where pl.status not in ('cancelled', 'closed') and p.status not in ('cancelled', 'rejected', 'closed')
  and coalesce(l.gl_code, pl.gl_code) is not null and not ({EXEMPT})
  and not exists (select 1 from po_line_allocation a where a.po_no = pl.po_no and a.line_no = pl.line_no)
union all
select 'order', null::text, null::int, null::text, null::int, il.gl_code::text, il.cost_centre_code,
       cc.department_code, il.location_code, il.location_code, null::text, il.taxable, null::int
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
       a.period, a.amount, a.allocation_seq
from budget_actual a
left join request_line l on l.request_no = a.request_no and l.line_no = a.request_line_no
left join request r on r.no = a.request_no
where a.gl_code is not null and not coalesce(r.budget_exempt, false)
  and not coalesce((select bool_and(x.budget_exempt) from po_line_source s join request x on x.no = s.request_no
       where s.po_no = a.po_no and s.po_line_no = a.po_line_no and s.status <> 'cancelled'), false)
"""  # noqa: S608 - fixed fragments only


def _view_0249() -> str:
    path = Path(__file__).with_name("0249_po_allocation_and_budget_use.py")
    spec = importlib.util.spec_from_file_location("migration_0249", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return str(module.VIEW)


def upgrade() -> None:
    op.execute("alter table request add column budget_exempt boolean not null default false")
    op.execute("drop view budget_use")
    op.execute(VIEW)


def downgrade() -> None:
    op.execute("drop view budget_use")
    op.execute(_view_0249())
    op.execute("alter table request drop column budget_exempt")
