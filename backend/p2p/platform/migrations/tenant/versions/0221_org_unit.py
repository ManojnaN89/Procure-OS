"""Organisation units: the tree a company's places, departments and cost centres hang on

Revision ID: 0221
Revises: 0220
# chained by the integrator

`location`, `department` and `cost_centre` are three different things and stay three different things: a place, a set of
people, and a place x people budget holder. The tree is `org_unit`: each row has a kind, an optional parent, and at most
one link to the master row it represents, so a reporting line never has to pretend that a department is a place.

The rows are kept in step with the masters by a trigger, so the ERP import, the setup screens and every test that writes
a location or department get their unit without knowing about this table.

`location.type` is a semantic kind (plant, office, store), enforced here, and never a display label: the company's word
for a place comes from `display_label` (0223).
"""

from alembic import op

revision = "0221"
down_revision = "0220"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table org_unit (
            code text primary key,
            name text not null,
            type text not null,
            parent_code text references org_unit (code) on delete set null deferrable initially deferred,
            location_code text references location (code) on delete cascade deferrable initially deferred,
            department_code text references department (code) on delete cascade deferrable initially deferred,
            cost_centre_code text references cost_centre (code) on delete cascade deferrable initially deferred,
            active boolean not null default true,
            source_owner text not null default 'platform' check (source_owner in ('erp', 'platform')),
            created_at timestamptz not null default now(),
            constraint org_unit_type check (type in ('company', 'division', 'plant', 'office', 'store', 'location',
                                                    'department', 'cost_centre', 'team')),
            constraint org_unit_one_link check (
                (type in ('plant', 'office', 'store', 'location')
                    and location_code is not null and department_code is null and cost_centre_code is null)
                or (type = 'department'
                    and department_code is not null and location_code is null and cost_centre_code is null)
                or (type = 'cost_centre'
                    and cost_centre_code is not null and location_code is null and department_code is null)
                or (type in ('company', 'division', 'team')
                    and location_code is null and department_code is null and cost_centre_code is null)
            ),
            constraint org_unit_not_own_parent check (parent_code is null or parent_code <> code)
        )
        """
    )
    op.execute("create unique index org_unit_location on org_unit (location_code) where location_code is not null")
    op.execute(
        "create unique index org_unit_department on org_unit (department_code) where department_code is not null"
    )
    op.execute(
        "create unique index org_unit_cost_centre on org_unit (cost_centre_code) where cost_centre_code is not null"
    )
    op.execute("create index org_unit_parent on org_unit (parent_code)")
    # older setup databases kept free-text types: the old warehouse kind is a store, and an unknown kind says nothing
    op.execute(
        "update location set type = case when type = 'warehouse' then 'store' "
        "when type in ('plant', 'office', 'store') then type else null end"
    )
    # the kind of a place is one of three things, not free text and not a label (a company may word it as it likes)
    op.execute(
        "alter table location add constraint location_type_kind "
        "check (type is null or type in ('plant', 'office', 'store'))"
    )

    # the company is the root of the tree
    op.execute(
        """
        create function p2p_company_root_unit() returns trigger
        language plpgsql as $$
        begin
            insert into org_unit (code, name, type)
            values ('ORG', coalesce(new.short_name, new.legal_name, new.code), 'company')
            on conflict (code) do update set name = excluded.name;
            return new;
        end $$
        """
    )
    op.execute(
        "create trigger company_root_unit after insert or update on company "
        "for each row execute function p2p_company_root_unit()"
    )
    # a place, a department or a cost centre gets its unit when it is written, whatever wrote it
    op.execute(
        """
        create function p2p_sync_org_unit() returns trigger
        language plpgsql as $$
        declare
            data jsonb := to_jsonb(new);
            unit_code text;
            unit_type text;
            place text;
            dept text;
            cost_centre text;
            root text;
        begin
            if tg_table_name = 'location' then
                unit_code := 'LOC-' || (data ->> 'code');
                unit_type := coalesce(data ->> 'type', 'location');
                place := data ->> 'code';
            elsif tg_table_name = 'department' then
                unit_code := 'DEPT-' || (data ->> 'code');
                unit_type := 'department';
                dept := data ->> 'code';
            else
                unit_code := 'COST-' || (data ->> 'code');
                unit_type := 'cost_centre';
                cost_centre := data ->> 'code';
            end if;
            if exists (select 1 from org_unit where code = unit_code) then
                update org_unit
                   set name = data ->> 'name', type = unit_type,
                       active = coalesce((data ->> 'active')::boolean, true)
                 where code = unit_code;
            else
                select code into root from org_unit where type = 'company' limit 1;
                insert into org_unit (code, name, type, parent_code, location_code, department_code, cost_centre_code)
                values (unit_code, data ->> 'name', unit_type, root, place, dept, cost_centre);
            end if;
            return new;
        end $$
        """
    )
    for table in ("location", "department", "cost_centre"):
        op.execute(
            f"create trigger {table}_org_unit after insert or update on {table} "
            f"for each row execute function p2p_sync_org_unit()"
        )

    # what the company already has gets its units too
    op.execute(
        "insert into org_unit (code, name, type) select 'ORG', coalesce(short_name, legal_name, code), 'company' "
        "from company limit 1 on conflict (code) do nothing"
    )
    op.execute(
        "insert into org_unit (code, name, type, parent_code, location_code) "
        "select 'LOC-' || code, name, coalesce(type, 'location'), 'ORG', code from location "
        "on conflict (code) do nothing"
    )
    op.execute(
        "insert into org_unit (code, name, type, parent_code, department_code) "
        "select 'DEPT-' || code, name, 'department', 'ORG', code from department on conflict (code) do nothing"
    )
    op.execute(
        "insert into org_unit (code, name, type, parent_code, cost_centre_code) "
        "select 'COST-' || code, name, 'cost_centre', 'ORG', code from cost_centre on conflict (code) do nothing"
    )


def downgrade() -> None:
    for table in ("location", "department", "cost_centre"):
        op.execute(f"drop trigger {table}_org_unit on {table}")
    op.execute("drop function p2p_sync_org_unit()")
    op.execute("drop trigger company_root_unit on company")
    op.execute("drop function p2p_company_root_unit()")
    op.execute("alter table location drop constraint location_type_kind")
    op.execute("drop table org_unit")
