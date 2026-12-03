"""Stored document fields and written supplier acceptance."""

from alembic import context, op

revision = "0289"
down_revision = "0288"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table company add column tan text")
    op.execute("""
        alter table po add column cess numeric(18,2) not null default 0,
            add column round_off numeric(18,2) not null default 0,
            add column reverse_charge boolean
    """)
    op.execute("""
        alter table po_line
            add column cgst_rate numeric(6,3) generated always as (case when cgst <> 0 then gst_rate / 2 end) stored,
            add column sgst_rate numeric(6,3) generated always as (case when sgst <> 0 then gst_rate / 2 end) stored,
            add column igst_rate numeric(6,3) generated always as (case when igst <> 0 then gst_rate end) stored,
            add column cess_rate numeric(7,3),
            add column cess numeric(18,2) not null default 0
    """)
    op.execute("alter table po_version add column payment_offer jsonb, add column promised_dates jsonb")
    op.execute("""
        create table po_supplier_acceptance (
            po_no text not null,
            po_version integer not null,
            source text not null check (source in ('link', 'portal')),
            source_ref text not null,
            auth_ref text not null,
            acceptor_name text not null,
            acceptor_designation text not null,
            accepted_at timestamptz not null,
            payment_terms text not null,
            payment_days integer,
            msme_agreement text,
            msme_days integer,
            primary key (po_no, po_version, source, source_ref),
            foreign key (po_no, po_version) references po_version (po_no, version) on delete cascade,
            check ((msme_agreement is null) = (msme_days is null))
        )
    """)
    role = context.config.attributes.get("app_role")
    if not role:
        raise RuntimeError("run migrations through p2p.cli")
    quoted = '"' + str(role).replace('"', '""') + '"'
    op.execute(f"revoke update, delete on po_supplier_acceptance from {quoted}")


def downgrade() -> None:
    op.execute("drop table po_supplier_acceptance")
    op.execute("alter table po_version drop column payment_offer, drop column promised_dates")
    op.execute(
        "alter table po_line drop column cgst_rate, drop column sgst_rate, drop column igst_rate, "
        "drop column cess_rate, drop column cess"
    )
    op.execute("alter table po drop column cess, drop column round_off, drop column reverse_charge")
    op.execute("alter table company drop column tan")
