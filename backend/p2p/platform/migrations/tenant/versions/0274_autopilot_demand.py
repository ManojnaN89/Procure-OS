"""Version the need check and record the source identity of demand."""

from alembic import context, op

revision = "0274"
down_revision = "0273"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        create table need_check_policy_version (
            revision integer primary key,
            effective_from date not null,
            usage_lookback_days integer not null check (usage_lookback_days > 0),
            unusual_qty_multiplier numeric(12,4) not null check (unusual_qty_multiplier >= 0),
            unusual_price_pct numeric(7,4) not null check (unusual_price_pct between 0 and 100),
            combine_window_days integer not null check (combine_window_days >= 0),
            receiving_buffer_days integer not null check (receiving_buffer_days >= 0),
            actor text not null,
            reason text not null,
            created_at timestamptz not null default now()
        )
    """)
    op.execute("""
        insert into need_check_policy_version
        select 1, date '0001-01-01', 90, 2.00, 15.00,
            coalesce((select nullif(value, '') from org_setting where key = 'combine_window_days'),
                     (select nullif(value, '') from app_setting where key = 'combine_window_days'), '7')::integer,
            coalesce((select nullif(value, '') from org_setting where key = 'receiving_buffer_days'),
                     (select nullif(value, '') from app_setting where key = 'receiving_buffer_days'), '0')::integer,
            'service:migration', 'Initial need-check policy', now()
    """)
    role = context.config.attributes["app_role"]
    app = '"' + str(role).replace('"', '""') + '"'
    op.execute(f"revoke update, delete on need_check_policy_version from {app}")
    op.execute("""
        create table autopilot_demand_line (
            id bigserial primary key,
            source_kind text not null check (source_kind in ('manual', 'plain_words', 'reorder_point',
                'erp_mrp', 'erp_pr', 'joiner_plan', 'unordered_receipt')),
            source_system text not null,
            source_ref text not null,
            source_line text not null,
            intake_group_id text,
            source_revision integer not null default 1,
            item_code text,
            uom text,
            qty numeric not null check (qty >= 0),
            need_by date not null,
            location_code text not null,
            requester text,
            department_code text,
            intended_unit_price numeric,
            status text not null default 'pending',
            first_seen_at timestamptz not null default now(),
            updated_at timestamptz not null default now(),
            case_key text not null,
            disposition text check (disposition in ('reserve_stock', 'automatic_request', 'to_person')),
            recommendation_id bigint references recommendation(id),
            task_id bigint references task(id),
            unique (source_kind, source_system, source_ref, source_line)
        )
    """)
    op.execute("create index autopilot_demand_filter on autopilot_demand_line(source_kind, status, id)")
    op.execute("create index autopilot_demand_group on autopilot_demand_line(intake_group_id, id)")
    op.execute("""
        create table autopilot_demand_link (
            demand_id bigint not null references autopilot_demand_line(id),
            document_type text not null,
            document_ref text not null,
            document_line text not null,
            role text not null check (role in ('origin', 'reservation', 'request', 'exception')),
            qty numeric not null check (qty >= 0),
            source_revision integer not null,
            created_at timestamptz not null default now(),
            primary key (demand_id, document_type, document_ref, document_line, role)
        )
    """)
    op.execute("create index autopilot_demand_document on autopilot_demand_link(document_type, document_ref)")
    op.execute("""
        insert into autopilot_demand_line
            (source_kind, source_system, source_ref, source_line, item_code, uom, qty, need_by,
             location_code, requester, status, case_key, disposition)
        select 'unordered_receipt', 'platform', no, '1', item_code, uom, qty, received_on,
               location_code, received_by, status, 'unordered_receipt:' || no || ':' || '1', 'to_person'
        from unordered_receipt where status in ('pending', 'approved', 'rejected', 'ordered')
    """)
    op.execute("""
        insert into autopilot_demand_link
            (demand_id, document_type, document_ref, document_line, role, qty, source_revision)
        select id, source_kind, source_ref, source_line, 'origin', qty, source_revision
        from autopilot_demand_line where source_kind = 'unordered_receipt'
    """)

    op.execute("""
        create temporary table demand_0274_backfill on commit drop as
        select q.id as requirement_id, q.qty, q.unit, q.base_qty, q.need_by, q.location_code, q.department_code,
               q.item_code, q.created_at, m.mr_no, m.line_no as mr_line_no, h.requested_by, m.reserved_qty,
               r.no as pr_no, rl.line_no as pr_line_no, q.source_doc_no, q.line_key, q.source_kind,
               case q.source_kind when 'manual' then 'manual' when 'service' then 'manual'
                    when 'joiner' then 'joiner_plan' when 'erp_pr' then 'erp_pr'
                    when 'replenishment' then 'reorder_point' else 'erp_mrp' end as kind,
               case when q.source_kind in ('manual', 'service', 'replenishment') or q.mrp_run_id is not null
                    then 'platform' else coalesce(nullif(split_part(i.source, 'ERP:', 2), ''), 'erp') end as system,
               case when q.source_kind = 'replenishment' then q.item_code || '@' || q.location_code
                    when q.mrp_run_id is not null then 'local:' || q.location_code else q.source_doc_no end as ref,
               case when q.source_kind = 'replenishment' then q.source_doc_no else q.line_key end as line,
               case when r.no is not null or exists (select 1 from material_request_buy b where b.mr_line_id = m.id)
                    then 'automatic_request' when m.reserved_qty > 0 then 'reserve_stock' end as disposition
        from material_requirement q join demand_import i on i.id = q.import_id
        left join material_request_line m on m.requirement_id = q.id
        left join material_request h on h.no = m.mr_no
        left join request r on r.no = q.source_doc_no and r.status in ('draft', 'submitted', 'approved', 'returned')
        left join request_line rl on rl.request_no = r.no and rl.item_code = q.item_code and rl.status <> 'cancelled'
        where q.status in ('open', 'raised') and (m.id is null or m.status = 'open')
    """)
    op.execute("""
        insert into autopilot_demand_line
            (source_kind, source_system, source_ref, source_line, item_code, uom, qty, need_by,
             location_code, requester, department_code, status, first_seen_at, case_key, disposition)
        select distinct on (kind, system, ref, line)
            kind, system, ref, line, item_code, unit, qty, need_by, location_code,
            coalesce(requested_by, (select requester from request where no = b.pr_no)), department_code,
            case when disposition is null and kind in ('erp_mrp', 'joiner_plan', 'erp_pr') then 'pending'
                 else 'submitted' end,
            created_at, case source_kind when 'production_order' then 'production_order'
                         when 'mrp' then 'mrp_result' else kind end || ':' || ref || ':' || line, disposition
        from demand_0274_backfill b order by kind, system, ref, line, requirement_id desc
    """)
    op.execute("""
        insert into autopilot_demand_link
            (demand_id, document_type, document_ref, document_line, role, qty, source_revision)
        select d.id, k.type, k.ref, k.line, k.role, k.qty, d.source_revision
        from demand_0274_backfill b
        join autopilot_demand_line d on (d.source_kind, d.source_system, d.source_ref, d.source_line)
                                        = (b.kind, b.system, b.ref, b.line)
        cross join lateral (values
            ('requirement', cast(b.requirement_id as text), '1', 'origin', b.base_qty),
            ('material_request', b.mr_no, cast(b.mr_line_no as text), 'origin', b.base_qty),
            ('material_request', b.mr_no, cast(b.mr_line_no as text), 'reservation', b.reserved_qty),
            ('request', b.pr_no, cast(b.pr_line_no as text), 'request', b.base_qty)
        ) k(type, ref, line, role, qty)
        where k.ref is not null and k.line is not null and k.qty > 0
        on conflict do nothing
    """)
    op.execute("""
        insert into autopilot_demand_link
            (demand_id, document_type, document_ref, document_line, role, qty, source_revision)
        select d.demand_id, 'request', b.request_no, cast(b.request_line_no as text), 'request', b.qty, d.source_revision
        from autopilot_demand_link d join material_request_line m
          on d.document_type = 'material_request' and d.document_ref = m.mr_no
            and d.document_line = cast(m.line_no as text) and d.role = 'origin'
        join material_request_buy b on b.mr_line_id = m.id
        on conflict do nothing
    """)

    op.execute("""
        insert into autopilot_demand_link
            (demand_id, document_type, document_ref, document_line, role, qty, source_revision)
        select d.id, 'proposal', cast(r.proposal_id as text), '1', 'exception', d.qty, d.source_revision
        from autopilot_demand_line d join unordered_receipt r on r.no = d.source_ref
        where d.source_kind = 'unordered_receipt' and r.proposal_id is not null
    """)
    op.execute("""
        insert into autopilot_demand_line
            (source_kind, source_system, source_ref, source_line, item_code, uom, qty, need_by,
             location_code, requester, department_code, status, first_seen_at, case_key, disposition)
        select case when r.channel = 'form' then 'manual' else 'plain_words' end, 'platform', r.no,
            cast(l.line_no as text), l.item_code, l.uom, l.qty, coalesce(l.need_by, r.need_by),
            coalesce(l.delivery_location, r.ship_to_location), r.requester, r.department_code, 'submitted',
            r.created_at, 'manual:' || r.no || ':' || l.line_no, 'automatic_request'
        from request r join request_line l on l.request_no = r.no
        where r.channel in ('form', 'chat', 'email') and r.status in ('draft', 'submitted', 'approved', 'returned')
          and l.status <> 'cancelled' and coalesce(l.delivery_location, r.ship_to_location) is not null
          and coalesce(l.need_by, r.need_by) is not null and not exists (
            select 1 from autopilot_demand_link k where k.document_type = 'request' and k.document_ref = r.no
              and k.document_line = cast(l.line_no as text)
          )
        on conflict do nothing
    """)
    op.execute("""
        insert into autopilot_demand_link
            (demand_id, document_type, document_ref, document_line, role, qty, source_revision)
        select d.id, 'request', r.no, cast(l.line_no as text), 'request', coalesce(l.base_qty, l.qty), d.source_revision
        from autopilot_demand_line d join request r on r.no = d.source_ref
        join request_line l on l.request_no = r.no and cast(l.line_no as text) = d.source_line
        where d.source_kind in ('manual', 'plain_words')
        on conflict do nothing
    """)


def downgrade() -> None:
    op.execute("drop table autopilot_demand_link")
    op.execute("drop table autopilot_demand_line")
    op.execute("drop table need_check_policy_version")
