"""Supplier onboarding the Ariba way (owner, 12 Dec): the Buyer invites, the supplier fills a form on a signed link,
the system runs free checks, Finance checks by hand, the Manager approves.

* `supplier_invitation`: one case per invited supplier (who invited, to which address, for which category, where it
  stands). The supplier record (a draft) is made when the supplier submits the form.
* `supplier_registration_link`: one row per emailed link (the first invitation, and each "ask for more"). A link works
  once; a newer link replaces the older ones.
* `supplier_review_check`: the result of each check on a new supplier, from the system (`auto`, rerun after each
  submission) or by Finance (`finance`: a government-site lookup with a screenshot, the bank call-back).
* `supplier_bank_account.holder_name`: the name the supplier gave as the account holder.

Revision ID: 0305
Revises: 0302
"""

from alembic import op

revision = "0305"
down_revision = "0302"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table supplier_invitation (
            id bigserial primary key,
            name text not null,
            email text not null,
            category_code text not null references item_category (code),
            invited_by text not null,
            invited_at timestamptz not null default now(),
            status text not null default 'invited'
                check (status in ('invited', 'received', 'more_requested', 'rejected')),
            supplier_code text references supplier (code),
            submitted_at timestamptz,
            more_message text,
            more_asked_by text,
            more_asked_at timestamptz,
            rejected_by text,
            rejected_at timestamptz,
            reject_reason text
        )
        """
    )
    op.execute("create index supplier_invitation_supplier on supplier_invitation (supplier_code)")
    op.execute(
        """
        create table supplier_registration_link (
            id bigserial primary key,
            invitation_id bigint not null references supplier_invitation (id),
            kind text not null check (kind in ('invite', 'more')),
            sent_to text not null,
            issued_at timestamptz not null default now(),
            expires_at timestamptz not null,
            used_at timestamptz,
            superseded_at timestamptz
        )
        """
    )
    op.execute("create index supplier_registration_link_invitation on supplier_registration_link (invitation_id)")
    op.execute(
        """
        create table supplier_review_check (
            id bigserial primary key,
            supplier_code text not null references supplier (code),
            kind text not null check (kind in ('auto', 'finance')),
            code text not null,
            result text not null check (result in ('passed', 'flag', 'done')),
            found text not null default '',
            goes_to text,
            evidence_document_id bigint references document (id),
            done_by text,
            done_at timestamptz not null default now(),
            unique (supplier_code, kind, code)
        )
        """
    )
    op.execute("alter table supplier_bank_account add column holder_name text")


def downgrade() -> None:
    op.execute("alter table supplier_bank_account drop column holder_name")
    op.execute("drop table supplier_review_check")
    op.execute("drop table supplier_registration_link")
    op.execute("drop table supplier_invitation")
