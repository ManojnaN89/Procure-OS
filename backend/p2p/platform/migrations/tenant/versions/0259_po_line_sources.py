"""Consolidation at sourcing (WP10, A11.1): every request a purchase order line serves, and the trace that keeps it

Today one order line names one request line (`po_line.request_no` / `request_line_no`) and a unique index on them is
what stops a request line being ordered twice. A consolidated order serves several request lines with one line (one
delivery date), so the link moves to its own table:

* `po_line_source` is one row per request line an order line serves, with the quantity it accounts for, what has been
  received and invoiced against it, its need date, and the cost centre and GL the charge belongs to (so a receipt and a
  budget charge can be split per source later, rule 5/WP10 6.2).
* `po_line.request_no` / `request_line_no` stay, nullable, and mean the *earliest-need* source when there is one and
  NULL when a line serves several. `po.request_no` keeps meaning the leading request.
* The `po_request` view is the truth: every request a purchase order serves, derived from the sources.

The "ordered once" guarantee is not lost in the move: `po_line_source_one_order` repeats the key the old index used
(`request_no`, `request_line_no`, `source_ref`, ignoring cancelled rows), so a request line split between suppliers
(0048: one order line per quote) is still allowed and a second order for the same line and the same source is not.

Every existing order line gets exactly one source here, with the quantities, dates and figures it already carries, so
every reader that moves to `po_line_source` sees the history it saw before. The insert is guarded on the order line, so
running it again changes nothing.

`po_line_source` has no foreign key to `request_line`: an order the ERP sent has no request behind it and stands its own
order number where a request number would (`erp/open_orders.py`), so a source that names a request line cannot promise
that the line exists. The order line it belongs to is the reference, and it is checked.

Revision ID: 0259
Revises: 0258

# chained by the integrator
"""

from alembic import op

revision = "0259"
down_revision = "0258"
branch_labels = None
depends_on = None

# one source per order line that has none: the line's own quantities and dates, and the request line's charge target
BACKFILL = """
insert into po_line_source
    (po_no, po_line_no, request_no, request_line_no, qty, received_qty, invoiced_qty, need_by,
     cost_centre_code, gl_code, source_ref, status)
select l.po_no, l.line_no, l.request_no, l.request_line_no, l.qty, l.received_qty, l.invoiced_qty, l.need_by,
       r.cost_centre_code, coalesce(r.gl_code, l.gl_code), l.source_ref, l.status
from po_line l
left join request_line r on r.request_no = l.request_no and r.line_no = l.request_line_no
where not exists (select 1 from po_line_source s where s.po_no = l.po_no and s.po_line_no = l.line_no)
"""

# the index 0048 left on po_line; the same key moves to the sources
PO_LINE_ORDERED_ONCE = (
    "create unique index po_line_request_line on po_line (request_no, request_line_no, source_ref) "
    "where status <> 'cancelled'"
)


def upgrade() -> None:
    op.execute(
        """
        create table po_line_source (
            id bigserial primary key,
            po_no text not null,
            po_line_no integer not null,
            request_no text not null,
            request_line_no integer not null,
            qty numeric(18,4) not null check (qty > 0),
            received_qty numeric(18,4) not null default 0,
            invoiced_qty numeric(18,4) not null default 0,
            need_by date,
            cost_centre_code text,
            gl_code text,
            source_ref text,
            status text not null default 'open'
                check (status in ('open', 'part_received', 'received', 'closed', 'cancelled', 'short_closed')),
            created_at timestamptz not null default now(),
            foreign key (po_no, po_line_no) references po_line (po_no, line_no) on delete cascade,
            unique (po_no, po_line_no, request_no, request_line_no),
            check (received_qty <= qty)
        )
        """
    )
    # a request line is ordered once per source; cancelled rows are kept as history and free the line
    op.execute(
        "create unique index po_line_source_one_order on po_line_source "
        "(request_no, request_line_no, coalesce(source_ref, '')) where status <> 'cancelled'"
    )
    op.execute("create index po_line_source_by_request on po_line_source (request_no, request_line_no)")
    op.execute("alter table po add column consolidation_proposal_id bigint references consolidation_proposal (id)")
    op.execute("alter table po_line alter column request_no drop not null, alter column request_line_no drop not null")
    op.execute("drop index po_line_request_line")
    op.execute(
        """
        create view po_request as
        select po_no, request_no, sum(qty) as qty
        from po_line_source
        where status <> 'cancelled'
        group by po_no, request_no
        """
    )
    op.execute(BACKFILL)


def downgrade() -> None:
    op.execute("drop view po_request")
    op.execute("drop table po_line_source")
    op.execute(PO_LINE_ORDERED_ONCE)
    # refuses rather than lose a consolidated line's missing request: nothing in this revision can have written one
    op.execute("alter table po_line alter column request_line_no set not null, alter column request_no set not null")
    op.execute("alter table po drop column consolidation_proposal_id")
