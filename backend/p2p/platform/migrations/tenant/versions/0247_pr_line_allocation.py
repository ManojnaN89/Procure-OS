"""A request line's allocations: which cost centres, GL accounts and projects it spends, and the budget per part

Revision ID: 0247
Revises: 0245
# chained by the integrator

A request line was charged to one cost centre and one GL account, so a line that really splits between two
departments (60/40), or between a project and overheads, could not say so, and the budget was checked against
the department's cost centres together (G7).

`pr_line_allocation` holds a line's parts: each says its share as a quantity (in the line's unit) or as a
percentage of the line, never both, and where it is charged (a cost centre, a GL account, a project — at least
one of them). `amount` is the part's share of the line's value in paise; `formulas/allocations.split` is the one
place that shares it out and the last part takes the remainder, so the parts add up to the line exactly.

The invariants are the database's, not a caller's, and they are checked when the transaction commits so that a
service may lower a quantity and re-share the line in the same breath:

  * a line is split by quantity or by percentage, not both;
  * quantities add up to the line and percentages to 100;
  * the parts add up to the line's value to the paisa.

A line with no allocations keeps working exactly as before: it is charged to its own cost centre, as one part of
the whole line.
"""

from alembic import op

revision = "0247"
down_revision = "0245"  # chained by the integrator
branch_labels = None
depends_on = None

CHECK = """
create function p2p_check_pr_allocations(p_request text, p_line integer) returns void
language plpgsql as $$
declare
    n integer;
    by_qty integer;
    by_pct integer;
    got_qty numeric;
    got_pct numeric;
    got_amount numeric;
    line_qty numeric;
    line_value numeric;
begin
    select count(*), count(qty), count(pct), coalesce(sum(qty), 0), coalesce(sum(pct), 0)
      into n, by_qty, by_pct, got_qty, got_pct
      from pr_line_allocation where request_no = p_request and line_no = p_line;
    if n = 0 then
        return;
    end if;
    select qty, round(qty * coalesce(est_price, 0), 2) into line_qty, line_value
      from request_line where request_no = p_request and line_no = p_line;
    if by_qty > 0 and by_pct > 0 then
        raise exception 'request % line %: a line is split by quantity or by percentage, not both', p_request, p_line;
    end if;
    if by_qty > 0 and got_qty <> round(line_qty, 4) then
        raise exception 'request % line %: the allocations add up to %, but the line is for %', p_request, p_line, got_qty, line_qty;
    end if;
    if by_pct > 0 and round(got_pct, 4) <> 100 then
        raise exception 'request % line %: the allocations add up to %, not 100 percent', p_request, p_line, got_pct;
    end if;
    select coalesce(sum(amount), 0) into got_amount
      from pr_line_allocation where request_no = p_request and line_no = p_line;
    if got_amount <> line_value then
        raise exception 'request % line %: the allocations add up to %, but the line is worth %', p_request, p_line, got_amount, line_value;
    end if;
end $$;
"""


def upgrade() -> None:
    op.execute(
        """
        create table pr_line_allocation (
            id bigserial primary key,
            request_no text not null,
            line_no integer not null,
            seq integer not null check (seq > 0),
            cost_centre_code text references cost_centre (code),
            gl_code text references gl_account (code),
            project_code text,
            qty numeric(18,4),
            pct numeric(9,4),
            amount numeric(18,2) not null default 0,
            budget_status text check (budget_status in ('ok', 'warn', 'over', 'unchecked')),
            checked_on date,
            unique (request_no, line_no, seq),
            check (num_nonnulls(qty, pct) = 1),
            check (cost_centre_code is not null or gl_code is not null or project_code is not null),
            foreign key (request_no, line_no) references request_line (request_no, line_no) on delete cascade
        )
        """
    )
    op.execute("create index pr_line_allocation_line on pr_line_allocation (request_no, line_no)")
    op.execute("create index pr_line_allocation_cc on pr_line_allocation (cost_centre_code, gl_code)")
    op.execute(CHECK)
    op.execute(
        """
        create function p2p_allocations_trigger() returns trigger
        language plpgsql as $$
        begin
            if tg_table_name = 'request_line' then
                perform p2p_check_pr_allocations(new.request_no, new.line_no);
            elsif tg_op = 'DELETE' then
                perform p2p_check_pr_allocations(old.request_no, old.line_no);
            else
                perform p2p_check_pr_allocations(new.request_no, new.line_no);
            end if;
            return null;
        end $$
        """
    )
    # checked at the end of the transaction: a service lowers a quantity and re-shares the line in one step
    for table, events in (("pr_line_allocation", "insert or update or delete"), ("request_line", "update")):
        op.execute(
            f"create constraint trigger {table}_allocations_check after {events} on {table} "  # noqa: S608
            "deferrable initially deferred for each row execute function p2p_allocations_trigger()"
        )
    op.execute(
        "insert into role_permission (role, action) values ('Requester', 'request.allocate') on conflict do nothing"
    )


def downgrade() -> None:
    op.execute("delete from role_permission where action = 'request.allocate'")
    op.execute("drop trigger request_line_allocations_check on request_line")
    op.execute("drop trigger pr_line_allocation_allocations_check on pr_line_allocation")
    op.execute("drop function p2p_allocations_trigger()")
    op.execute("drop function p2p_check_pr_allocations(text, integer)")
    op.execute("drop table pr_line_allocation")
