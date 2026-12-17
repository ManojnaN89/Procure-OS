"""The allocations on an order line, and what is used of a budget counted per allocation

Revision ID: 0249
Revises: 0248
# chained by the integrator

An order line is made from a request line, so it carries that line's allocations (its own copy, at the order's
price and quantity: a later change to the request must not move an order that is already placed).
`budget_actual.allocation_seq` says which part of the order line a receipt or a payment was booked against.

The view `budget_use` counted a request line as one charge and an order line as one charge. A split line has no
single cost centre, so both parts are now counted per allocation: a line with allocations gives one row for each
of them, at that part's cost centre, GL account and amount; a line without allocations is counted as before.
Actual rows are already per part (a receipt writes one row for each allocation).
"""

from alembic import op

revision = "0249"
down_revision = "0248"
branch_labels = None
depends_on = None

VIEW = """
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
union all
select 'request', l.request_no, l.line_no, null, null, l.gl_code::text, l.cost_centre_code, r.department_code,
       coalesce(l.delivery_location, r.ship_to_location),
       coalesce((select c.location_code from cost_centre c where c.code = l.cost_centre_code),
                l.delivery_location, r.ship_to_location),
       null, round(l.qty * coalesce(l.est_price, 0), 2), null::int
from request_line l join request r on r.no = l.request_no
where r.status in ('submitted', 'approved') and l.status in ('open', 'sourcing') and l.gl_code is not null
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
  and a.gl_code is not null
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
  and coalesce(l.gl_code, pl.gl_code) is not null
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
where a.gl_code is not null
"""


def upgrade() -> None:
    op.execute(
        """
        create table po_line_allocation (
            po_no text not null,
            line_no integer not null,
            seq integer not null check (seq > 0),
            cost_centre_code text references cost_centre (code),
            gl_code text references gl_account (code),
            project_code text,
            qty numeric(18,4),
            pct numeric(9,4),
            amount numeric(18,2) not null default 0,
            check (num_nonnulls(qty, pct) = 1),
            primary key (po_no, line_no, seq),
            foreign key (po_no, line_no) references po_line (po_no, line_no) on delete cascade
        )
        """
    )
    op.execute("alter table budget_actual add column allocation_seq integer")
    op.execute("drop view budget_use")
    op.execute(VIEW)


def downgrade() -> None:
    op.execute("drop view budget_use")
    op.execute("alter table budget_actual drop column allocation_seq")
    op.execute("drop table po_line_allocation")
    # the view as 0248 left it, with block 10's bills held without an order
    op.execute(
        """
        create view budget_use as
        select 'request'::text as part, l.request_no, l.line_no as request_line_no, null::text as po_no,
               null::int as po_line_no, l.gl_code::text as gl_code, l.cost_centre_code, r.department_code,
               coalesce(l.delivery_location, r.ship_to_location) as charge_location,
               coalesce((select c.location_code from cost_centre c where c.code = l.cost_centre_code),
                        l.delivery_location, r.ship_to_location) as location_code,
               null::text as period, round(l.qty * coalesce(l.est_price, 0), 2) as amount
        from request_line l join request r on r.no = l.request_no
        where r.status in ('submitted', 'approved') and l.status in ('open', 'sourcing') and l.gl_code is not null
        union all
        select 'order', pl.request_no, pl.request_line_no, pl.po_no, pl.line_no,
               coalesce(l.gl_code, pl.gl_code)::text, l.cost_centre_code, r.department_code,
               coalesce(l.delivery_location, r.ship_to_location, p.ship_to_location),
               coalesce((select c.location_code from cost_centre c where c.code = l.cost_centre_code),
                        p.ship_to_location, l.delivery_location, r.ship_to_location),
               null::text,
               greatest(0, round(pl.qty * pl.unit_price, 2)
                   - coalesce((select sum(a.amount) from budget_actual a
                        where a.po_no = pl.po_no and a.po_line_no = pl.line_no), 0))
        from po_line pl join po p on p.no = pl.po_no
        left join request_line l on l.request_no = pl.request_no and l.line_no = pl.request_line_no
        left join request r on r.no = pl.request_no
        where pl.status not in ('cancelled', 'closed') and p.status not in ('cancelled', 'rejected', 'closed')
          and coalesce(l.gl_code, pl.gl_code) is not null
        union all
        select 'order', null::text, null::int, null::text, null::int, il.gl_code::text, il.cost_centre_code,
               cc.department_code, il.location_code, il.location_code, null::text, il.taxable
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
               a.period, a.amount
        from budget_actual a
        left join request_line l on l.request_no = a.request_no and l.line_no = a.request_line_no
        left join request r on r.no = a.request_no
        where a.gl_code is not null
        """
    )
