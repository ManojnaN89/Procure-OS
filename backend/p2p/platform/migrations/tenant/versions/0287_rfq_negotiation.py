"""RFQ counter-offers and the original-price basis of negotiated awards."""

from alembic import op

revision = "0287"
down_revision = "0286"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        alter table rfq_supplier add column viewed_at timestamptz;
        alter table award add column first_quote_price numeric(18, 2),
            add column negotiation_saving numeric(18, 2);
        create table rfq_counter_offer (
            id bigint generated always as identity primary key,
            rfq_no text not null,
            supplier_code text not null,
            round integer not null check (round > 0),
            base_quote_no text not null references quote(no),
            targets jsonb not null,
            sent_by text not null,
            sent_at timestamptz not null,
            reply_by date not null,
            final_round boolean not null default false,
            note text not null default '',
            response text check (response in ('accept', 'revise', 'decline')),
            responded_at timestamptz,
            response_quote_no text references quote(no),
            response_email_id bigint unique,
            unique (rfq_no, round, supplier_code),
            foreign key (rfq_no, supplier_code) references rfq_supplier(rfq_no, supplier_code)
        );
        insert into org_setting (key, value) values ('rfq_negotiation_rounds', '2') on conflict do nothing;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        delete from org_setting where key = 'rfq_negotiation_rounds';
        drop table rfq_counter_offer;
        alter table award drop column negotiation_saving, drop column first_quote_price;
        alter table rfq_supplier drop column viewed_at;
        """
    )
