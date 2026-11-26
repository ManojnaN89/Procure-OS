"""The stage of a request line is derived, not stored by whoever remembered to update it

Revision ID: 0250
Revises: 0249
# chained by the integrator

`request_line.status` (`open` / `sourcing` / `ordered` / `cancelled`) and `request.status = 'closed'` were written
by several services, so a missed update showed the wrong stage (G9). The stage is now computed from the facts
that decide it, in one function, and the column is a projection of that function:

  * `cancelled`   a person cancelled the line (`cancelled_at`), or the line arrived cancelled from another system
                  (`state_declared`);
  * `ordered`     a purchase order line for it is not cancelled;
  * `sourcing`    a sourcing decision was made for it, or the line arrived already with a buyer;
  * `open`        otherwise.

A request is `closed` when every line on it is ordered or cancelled, and goes back to `approved` when one of its
lines is freed again (an order cancelled, a supplier's decline). The writers that used to set the stage now say
what happened, not what the stage should be: they set `cancelled_at`, and a stage they ask for on a line that
arrived already decided is kept as `state_declared` so a migrated or receipted line still reads as it did.
"""

from alembic import op

revision = "0250"
down_revision = "0249"
branch_labels = None
depends_on = None

STATE = """
create function p2p_request_line_state(p_request text, p_line integer, p_cancelled timestamptz,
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

# what the stage of one line is now, written only when it changed
SET_STATE = """
create function p2p_set_request_line_state(p_request text, p_line integer) returns void
language plpgsql as $$
declare
    got text;
begin
    select p2p_request_line_state(l.request_no, l.line_no, l.cancelled_at, l.state_declared) into got
      from request_line l where l.request_no = p_request and l.line_no = p_line;
    if got is null then
        return;
    end if;
    update request_line set status = got where request_no = p_request and line_no = p_line and status <> got;
end $$
"""

# a request is closed once every line it has is ordered or cancelled, and open again when one is freed
SET_REQUEST = """
create function p2p_set_request_stage(p_request text) returns void
language plpgsql as $$
declare
    total integer;
    left_open integer;
begin
    select count(*), count(*) filter (where status in ('open', 'sourcing'))
      into total, left_open from request_line where request_no = p_request;
    if total = 0 then
        return;
    end if;
    if left_open = 0 then
        update request set status = 'closed' where no = p_request and status = 'approved';
    else
        update request set status = 'approved' where no = p_request and status = 'closed';
    end if;
end $$
"""

# request_line: the writer's wish becomes a fact, and the stage becomes the projection of the facts
BEFORE_LINE = """
create function p2p_request_line_before() returns trigger
language plpgsql as $$
begin
    -- a person cancelling the line, whichever way the writer said it
    if new.status = 'cancelled' and new.cancelled_at is null then
        new.cancelled_at := now();
    end if;
    -- a line that arrives already decided from another system (a migrated order, a receipt without one)
    if new.state_declared is null and new.status in ('sourcing', 'ordered') then
        new.state_declared := new.status;
    elsif new.status = 'open' then
        new.state_declared := null;
    end if;
    new.status := p2p_request_line_state(new.request_no, new.line_no, new.cancelled_at, new.state_declared);
    return new;
end $$
"""

AFTER_LINE = """
create function p2p_request_line_after() returns trigger
language plpgsql as $$
begin
    perform p2p_set_request_stage(coalesce(new.request_no, old.request_no));
    return null;
end $$
"""

# an order line or a sourcing decision decides the stage of the request line it is for
AFTER_ORDER_LINE = """
create function p2p_po_line_after() returns trigger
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

AFTER_DECISION = """
create function p2p_sourcing_decision_after() returns trigger
language plpgsql as $$
begin
    if tg_op = 'DELETE' then
        perform p2p_set_request_line_state(old.request_no, old.line_no);
    else
        perform p2p_set_request_line_state(new.request_no, new.line_no);
    end if;
    return null;
end $$
"""

BACKFILL = """
update request_line set cancelled_at = coalesce(cancelled_at, now()) where status = 'cancelled';
update request_line set state_declared = status where status = 'ordered'
    and not exists (select 1 from po_line pl where pl.request_no = request_line.request_no
                    and pl.request_line_no = request_line.line_no and pl.status <> 'cancelled');
update request_line set state_declared = 'sourcing' where status = 'sourcing'
    and not exists (select 1 from sourcing_decision d where d.request_no = request_line.request_no
                    and d.line_no = request_line.line_no);
update request_line set status = p2p_request_line_state(request_no, line_no, cancelled_at, state_declared);
"""


def upgrade() -> None:
    op.execute("alter table request_line add column cancelled_at timestamptz")
    op.execute(
        "alter table request_line add column state_declared text check (state_declared in ('sourcing', 'ordered'))"
    )
    for sql in (STATE, SET_STATE, SET_REQUEST, BEFORE_LINE, AFTER_LINE, AFTER_ORDER_LINE, AFTER_DECISION):
        op.execute(sql)
    op.execute(BACKFILL)
    op.execute(
        "create trigger request_line_before before insert or update on request_line "
        "for each row execute function p2p_request_line_before()"
    )
    op.execute(
        "create trigger request_line_after after insert or update of status on request_line "
        "for each row execute function p2p_request_line_after()"
    )
    op.execute(
        "create trigger po_line_stage after insert or update or delete on po_line "
        "for each row execute function p2p_po_line_after()"
    )
    op.execute(
        "create trigger sourcing_decision_stage after insert or update or delete on sourcing_decision "
        "for each row execute function p2p_sourcing_decision_after()"
    )


def downgrade() -> None:
    for name in (
        "sourcing_decision_stage",
        "po_line_stage",
        "request_line_after",
        "request_line_before",
    ):
        table = {
            "sourcing_decision_stage": "sourcing_decision",
            "po_line_stage": "po_line",
        }.get(name, "request_line")
        op.execute(f"drop trigger {name} on {table}")  # noqa: S608 - fixed names
    for fn in (
        "p2p_sourcing_decision_after",
        "p2p_po_line_after",
        "p2p_request_line_after",
        "p2p_request_line_before",
        "p2p_set_request_stage",
        "p2p_set_request_line_state",
        "p2p_request_line_state",
    ):
        if fn == "p2p_request_line_state":
            op.execute(f"drop function {fn}(text, integer, timestamptz, text)")
        elif fn == "p2p_set_request_stage":
            op.execute(f"drop function {fn}(text)")
        elif fn == "p2p_set_request_line_state":
            op.execute(f"drop function {fn}(text, integer)")
        else:
            op.execute(f"drop function {fn}()")  # noqa: S608 - fixed names
    op.execute("alter table request_line drop column state_declared, drop column cancelled_at")
