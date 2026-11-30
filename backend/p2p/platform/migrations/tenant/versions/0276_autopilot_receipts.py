"""Version the supplier follow-up policy and record dispatch and receipt identities."""

from alembic import context, op

revision = "0276"
down_revision = "0275"
branch_labels = None
depends_on = None

TIMERS = {
    "supplier_ack_due_days": 2,
    "supplier_chase_days": 3,
    "supplier_chase_max": 3,
    "delivery_reminder_before_days": 2,
    "delivery_overdue_after_days": 1,
    "delivery_overdue_every_days": 3,
    "delivery_overdue_max": 3,
}


def upgrade() -> None:
    fields = ", ".join(
        f"{key} integer not null check ({key} >= {1 if key in ('supplier_chase_days', 'delivery_overdue_every_days') else 0})"
        for key in TIMERS
    )
    op.execute(
        f"""create table autopilot_delivery_policy_version (
            revision integer primary key, effective_from date not null,
            actor text not null, created_at timestamptz not null default now(), reason text not null,
            {fields}
        )"""
    )
    values = ", ".join(
        f"coalesce((select nullif(value, '')::integer from org_setting where key = '{key}'), {default})"  # noqa: S608
        for key, default in TIMERS.items()
    )
    op.execute(
        f"""insert into autopilot_delivery_policy_version
            (revision, effective_from, actor, reason, {", ".join(TIMERS)})
            select 1, date '0001-01-01', 'migration', 'Existing delivery policy', {values}"""
    )
    op.execute(
        "alter table supplier_chase add column ordinal integer, add column policy_revision integer, add column message_id text"
    )
    op.execute(
        """update supplier_chase c set po_version = coalesce(
             (select max(v.version) from po_version v where v.po_no = c.po_no and v.sent_at <= c.sent_at),
             (select p.version from po p where p.no = c.po_no)) where po_version is null"""
    )
    op.execute(
        """update supplier_chase c set ordinal = numbered.ordinal
           from (select id, row_number() over (partition by po_no, po_version, kind order by sent_at, id) as ordinal
                 from supplier_chase where po_version is not null) numbered where c.id = numbered.id"""
    )
    op.execute(
        "create unique index supplier_chase_version_ordinal "
        "on supplier_chase (po_no, po_version, ordinal) where kind = 'ack'"
    )
    op.execute(
        "alter table delivery_reminder add column po_version integer, add column policy_revision integer, add column message_id text, add column legacy_chase_id bigint"
    )
    op.execute(
        """update delivery_reminder r set po_version = coalesce(
             (select max(v.version) from po_version v where v.po_no = r.po_no and v.sent_at <= r.sent_at),
             (select p.version from po p where p.no = r.po_no))"""
    )
    op.execute("alter table delivery_reminder alter column po_version set not null")
    op.execute("alter table delivery_reminder drop constraint delivery_reminder_po_no_kind_promised_date_number_key")
    op.execute("alter table delivery_reminder add unique (po_no, po_version, promised_date, kind, number)")
    op.execute("""
        insert into delivery_reminder (po_no, po_version, promised_date, kind, number, sent_at, legacy_chase_id)
        select history.po_no, history.po_version, history.due_on, 'overdue',
               history.ordinal + coalesce((
                   select max(r.number) from delivery_reminder r where r.po_no = history.po_no
                     and r.po_version = history.po_version and r.promised_date = history.due_on and r.kind = 'overdue'
               ), 0), history.sent_at, history.id
        from (
            select dates.*, row_number() over (partition by po_no, po_version, due_on order by sent_at, id) as ordinal
            from (
                select distinct c.id, c.po_no, c.po_version, c.sent_at, coalesce(l.promised_date, l.need_by) as due_on
                from supplier_chase c join po_line l on l.po_no = c.po_no
                where c.kind = 'balance' and coalesce(l.promised_date, l.need_by) < (c.sent_at at time zone 'Asia/Kolkata')::date
            ) dates
        ) history
        on conflict do nothing
    """)
    op.execute(
        "alter table dispatch_note add column po_version integer, add column source_ref text, add column result jsonb"
    )
    op.execute("alter table dispatch_note drop constraint dispatch_note_source_check")
    op.execute("alter table dispatch_note add check (source in ('link', 'email', 'mail', 'portal', 'replay'))")
    op.execute("alter table dispatch_note_line add column accepted_at_dispatch numeric(18,4) not null default 0")
    op.execute(
        """update dispatch_note n set po_version = coalesce(
             (select max(v.version) from po_version v where v.po_no = n.po_no and v.sent_at <= n.created_at),
             (select p.version from po p where p.no = n.po_no))"""
    )
    op.execute("alter table dispatch_note alter column po_version set not null")
    op.execute("alter table dispatch_note add unique (po_no, po_version, source, source_ref)")
    op.execute(
        """create table autopilot_supplier_answer (
            po_no text not null references po(no), po_version integer not null,
            source text not null, source_ref text not null, result jsonb not null,
            primary key (po_no, po_version, source, source_ref)
        )"""
    )
    op.execute(
        """create table autopilot_receipt_state (
            case_key text not null, source_id bigint not null references po_line_source(id) on delete cascade,
            po_no text not null, po_version integer not null, po_line_no integer not null,
            demand_id bigint not null, demand_required numeric(18,4) not null,
            required numeric(18,4) not null, accepted numeric(18,4) not null,
            pending_inspection numeric(18,4) not null, rejected numeric(18,4) not null,
            remaining numeric(18,4) not null, status text not null, open_reason text,
            receipt_refs jsonb not null, updated_at timestamptz not null,
            completed_at timestamptz, last_event_key text not null,
            primary key (case_key, source_id)
        )"""
    )
    op.execute("create index autopilot_receipt_state_po on autopilot_receipt_state (po_no)")
    op.execute(
        """create table autopilot_receipt_event (
            event_key text primary key, po_no text not null references po(no),
            receipt_ref text not null, result jsonb not null, stopped boolean not null,
            recorded_at timestamptz not null default now()
        )"""
    )
    op.execute("create index autopilot_receipt_event_by_po on autopilot_receipt_event (po_no, recorded_at desc)")
    op.execute(
        "insert into role_permission (role, action) "
        "values ('Store', 'receipt.reconcile'), ('Admin', 'receipt.reconcile') "
        "on conflict do nothing"
    )
    role = context.config.attributes["app_role"]
    app = '"' + str(role).replace('"', '""') + '"'
    op.execute(
        "revoke update, delete on autopilot_delivery_policy_version, autopilot_supplier_answer, "
        f"autopilot_receipt_event from {app}"
    )


def downgrade() -> None:
    op.execute("delete from role_permission where action = 'receipt.reconcile'")
    op.execute("drop table autopilot_receipt_event, autopilot_receipt_state, autopilot_supplier_answer")
    op.execute("alter table dispatch_note_line drop column accepted_at_dispatch")
    op.execute("alter table dispatch_note drop constraint dispatch_note_source_check")
    op.execute("update dispatch_note set source = 'email' where source = 'mail'")
    op.execute("delete from dispatch_note where source not in ('link', 'email')")
    op.execute("alter table dispatch_note add check (source in ('link', 'email'))")
    op.execute("alter table dispatch_note drop column po_version, drop column source_ref, drop column result")
    op.execute("delete from delivery_reminder where legacy_chase_id is not null")
    op.execute(
        """delete from delivery_reminder r using delivery_reminder newer
           where r.po_no = newer.po_no and r.kind = newer.kind and r.promised_date = newer.promised_date
           and r.number = newer.number and r.id < newer.id"""
    )
    op.execute(
        "alter table delivery_reminder drop column po_version, drop column policy_revision, drop column message_id, drop column legacy_chase_id"
    )
    op.execute("alter table delivery_reminder add unique (po_no, kind, promised_date, number)")
    op.execute("drop index supplier_chase_version_ordinal")
    op.execute("alter table supplier_chase drop column ordinal, drop column policy_revision, drop column message_id")
    op.execute("drop table autopilot_delivery_policy_version")
