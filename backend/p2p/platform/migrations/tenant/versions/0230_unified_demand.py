"""One demand model: every requirement says what kind of need it is, has one explicit key, and says who netted it

A requirement is no longer only an ERP production order's component or an MRP result. It carries `requirement_kind`,
which decides how the platform meets it:

- `stock` - the store is asked (a material request, the store check, a purchase request for what is short);
- `non_stock` - bought, but never from stock (a licence, a one-off tool);
- `service` - a service line: the store is never asked and nothing is received;
- `replenishment` - raised to bring stock back up to its level; stock never covers it, an order does.

`demand_key` is the row's business key across sources (`production_order:MO-1:RM-08`), always filled: a writer may name
one explicitly, and a trigger fills the derived key when it does not, so every row - including one a test or an older
code path writes - has a key and the same row can never be loaded twice. `netted_by_erp` says the ERP (or its planning
run) already took stock off this quantity, which is not the same as the platform's own MRP run (`basis = 'net'` with
`mrp_run_id` set): only the file reader sets it.

The sources grow by `manual` (a person's request), `service`, `replenishment` and `erp_pr` (the ERP's own purchase
requisitions), beside `production_order`, `mrp` and `joiner`. A requirement a restock run records is `raised`: the order
it produced is what meets it, so it adds nothing to the open demand the platform nets.

Revision ID: 0230
Revises: 0217

# chained by the integrator
"""

from alembic import op

revision = "0230"
down_revision = "0217"
branch_labels = None
depends_on = None

KINDS = "'production_order', 'mrp', 'joiner', 'manual', 'service', 'replenishment', 'erp_pr'"
OLD_KINDS = "'production_order', 'mrp', 'joiner'"

KEY_FUNCTION = """
    create function material_requirement_key() returns trigger as $$
    begin
        if coalesce(new.demand_key, '') = '' then
            new.demand_key := new.source_kind || ':' || new.source_doc_no || ':' || new.line_key;
        end if;
        return new;
    end
    $$ language plpgsql
"""


def upgrade() -> None:
    op.execute(
        "alter table material_requirement add column requirement_kind text not null default 'stock' "
        "check (requirement_kind in ('stock', 'non_stock', 'service', 'replenishment'))"
    )
    op.execute("alter table material_requirement add column demand_key text not null default ''")
    op.execute("alter table material_requirement add column netted_by_erp boolean not null default false")
    # the rows loaded before: their key from the three columns that identified them, and which of them the ERP netted
    op.execute(
        "update material_requirement set demand_key = source_kind || ':' || source_doc_no || ':' || line_key "
        "where demand_key = ''"
    )
    op.execute(
        "update material_requirement set netted_by_erp = true "
        "where source_kind = 'mrp' and basis = 'net' and mrp_run_id is null"
    )
    op.execute(KEY_FUNCTION)
    op.execute(
        "create trigger material_requirement_demand_key before insert or update of source_kind, source_doc_no, "
        "line_key, demand_key on material_requirement for each row execute function material_requirement_key()"
    )
    op.execute("create unique index material_requirement_demand_key_key on material_requirement (demand_key)")
    op.execute("alter table material_requirement drop constraint material_requirement_source_kind_check")
    op.execute(
        f"alter table material_requirement add constraint material_requirement_source_kind_check check (source_kind in ({KINDS}))"
    )
    op.execute("alter table material_requirement drop constraint material_requirement_status_check")
    op.execute(
        "alter table material_requirement add constraint material_requirement_status_check "
        "check (status in ('open', 'issued', 'cancelled', 'raised'))"
    )


def downgrade() -> None:
    op.execute("delete from material_requirement where source_kind in ('manual', 'service', 'replenishment', 'erp_pr')")
    op.execute("delete from material_requirement where status = 'raised'")
    op.execute("alter table material_requirement drop constraint material_requirement_status_check")
    op.execute(
        "alter table material_requirement add constraint material_requirement_status_check "
        "check (status in ('open', 'issued', 'cancelled'))"
    )
    op.execute("alter table material_requirement drop constraint material_requirement_source_kind_check")
    op.execute(
        "alter table material_requirement add constraint material_requirement_source_kind_check "
        f"check (source_kind in ({OLD_KINDS}))"
    )
    op.execute("drop index material_requirement_demand_key_key")
    op.execute("drop trigger material_requirement_demand_key on material_requirement")
    op.execute("drop function material_requirement_key()")
    op.execute("alter table material_requirement drop column netted_by_erp")
    op.execute("alter table material_requirement drop column demand_key")
    op.execute("alter table material_requirement drop column requirement_kind")
