"""The legal entity: one per company in Phase 1, and the key every document carries

Revision ID: 0220
Revises: 0218
# chained by the integrator

The company row (0014: name, PAN, CIN, address, currency, financial year) is what a document names as its issuer. It
becomes a table of its own, so a request, quotation request, order, invoice and payment each carry the entity they
belong to and a later phase can add a second one without rewriting every document.

Phase 1 has exactly one entity per company: a unique index on a constant allows one row, and the database keeps it in
step with the company master (a trigger on `company`, so the ERP import and every other writer need no change), and
fills a document's key when its writer did not name one (a trigger per document table, for the same reason).
"""

from alembic import op

revision = "0220"
down_revision = "0218"  # chained by the integrator
branch_labels = None
depends_on = None

DOCUMENTS = ("request", "rfq", "po", "invoice", "payment")


def upgrade() -> None:
    op.execute(
        """
        create table legal_entity (
            code text primary key,
            legal_name text not null,
            pan text,
            cin text,
            gstin text,
            state_code text,
            registered_address text,
            currency text not null default 'INR',
            fy_start_month integer not null default 4,
            active boolean not null default true,
            created_at timestamptz not null default now()
        )
        """
    )
    # Phase 1: one entity per company (Q1). A second row is refused by the database until the phase that needs it.
    op.execute("create unique index legal_entity_only_one on legal_entity ((true))")
    op.execute(
        """
        insert into legal_entity (code, legal_name, pan, cin, registered_address, currency, fy_start_month)
        select code, legal_name, pan, cin, registered_address, coalesce(currency, 'INR'), coalesce(fy_start_month, 4)
        from company limit 1
        """
    )
    # the company master stays the source: the single entity follows it, whichever writer changed it (ERP import, setup)
    op.execute(
        """
        create function p2p_one_legal_entity() returns trigger
        language plpgsql as $$
        declare target text;
        begin
            select code into target from legal_entity limit 1;
            if target is null then
                insert into legal_entity (code, legal_name, pan, cin, registered_address, currency, fy_start_month)
                values (new.code, new.legal_name, new.pan, new.cin, new.registered_address,
                        coalesce(new.currency, 'INR'), coalesce(new.fy_start_month, 4));
            else
                update legal_entity
                   set legal_name = new.legal_name, pan = new.pan, cin = new.cin,
                       registered_address = new.registered_address,
                       currency = coalesce(new.currency, currency),
                       fy_start_month = coalesce(new.fy_start_month, fy_start_month)
                 where code = target;
            end if;
            return new;
        end $$
        """
    )
    op.execute(
        "create trigger company_legal_entity after insert or update on company "
        "for each row execute function p2p_one_legal_entity()"
    )
    # a document belongs to the company's entity even when its writer does not say so (Phase 1 has only one to choose)
    op.execute(
        """
        create function p2p_document_legal_entity() returns trigger
        language plpgsql as $$
        begin
            if new.legal_entity_code is null then
                select code into new.legal_entity_code from legal_entity limit 1;
            end if;
            return new;
        end $$
        """
    )
    for table in DOCUMENTS:
        op.execute(f"alter table {table} add column legal_entity_code text references legal_entity (code)")  # noqa: S608
        op.execute(f"update {table} set legal_entity_code = (select code from legal_entity limit 1)")  # noqa: S608
        op.execute(f"create index {table}_legal_entity on {table} (legal_entity_code)")  # noqa: S608
        op.execute(
            f"create trigger {table}_legal_entity before insert on {table} "
            f"for each row execute function p2p_document_legal_entity()"
        )


def downgrade() -> None:
    for table in DOCUMENTS:
        op.execute(f"drop trigger {table}_legal_entity on {table}")
        op.execute(f"drop index {table}_legal_entity")
        op.execute(f"alter table {table} drop column legal_entity_code")
    op.execute("drop function p2p_document_legal_entity()")
    op.execute("drop trigger company_legal_entity on company")
    op.execute("drop function p2p_one_legal_entity()")
    op.execute("drop table legal_entity")
