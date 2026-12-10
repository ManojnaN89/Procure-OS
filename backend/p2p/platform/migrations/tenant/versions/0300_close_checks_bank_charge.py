"""Bank charges on bank lines, and the period close rule (owner decisions 11 Dec)

Revision ID: 0300
Revises: 0298
# chained by the integrator

* A withdrawal on the bank statement can be recorded as a bank charge: the line keeps the GL account it was booked to
  (the setting `bank_charges_gl` when the person decided), so a later change of the setting rewrites nothing (rule 8).
* A month closes only when every close check is done or Finance accepted it with a written reason: one row per
  accepted check, with who, when and what was open at that moment.
* A check with another person can be reminded once a business day: one row per reminder.
"""

from alembic import op

revision = "0300"
down_revision = "0298"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "alter table bank_statement_line drop constraint bank_statement_line_status_check, "
        "add constraint bank_statement_line_status_check check (status in "
        "('matched', 'waiting', 'open', 'confirmed', 'not_ours', 'bank_charge'))"
    )
    op.execute("alter table bank_statement_line add column gl_code text references gl_account (code)")
    op.execute(
        "insert into org_setting (key, value, description) values ('bank_charges_gl', '', "
        "'The GL account a bank charge on the bank statement is booked to') on conflict do nothing"
    )
    op.execute(
        """
        create table period_close_check (
            period text not null,
            check_key text not null,
            reason text not null check (length(trim(reason)) > 0),
            accepted_by text not null,
            accepted_at timestamptz not null default now(),
            open_count integer,
            open_amount numeric(18,2),
            primary key (period, check_key)
        )
        """
    )
    op.execute(
        """
        create table period_close_reminder (
            id bigserial primary key,
            period text not null,
            check_key text not null,
            reminded_on date not null,
            reminded_user integer not null,
            reminded_by text not null,
            task_id bigint,
            created_at timestamptz not null default now(),
            unique (period, check_key, reminded_on)
        )
        """
    )


def downgrade() -> None:
    op.execute("drop table period_close_reminder")
    op.execute("drop table period_close_check")
    op.execute("delete from org_setting where key = 'bank_charges_gl'")
    op.execute("update bank_statement_line set status = 'not_ours' where status = 'bank_charge'")
    op.execute("alter table bank_statement_line drop column gl_code")
    op.execute(
        "alter table bank_statement_line drop constraint bank_statement_line_status_check, "
        "add constraint bank_statement_line_status_check check (status in "
        "('matched', 'waiting', 'open', 'confirmed', 'not_ours'))"
    )
