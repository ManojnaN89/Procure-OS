"""Small decisions below the Manager, as versioned company data (owner, 12 Dec)

Revision ID: 0304
Revises: 0303
# chained by the integrator

* `small_decision_rule`: one row per kind and version with its limits (`limits`, numbers written as text), the dates it
  is in force and who made it. Kinds: award_other, late_quote, budget_topup, price_rise, po_split. A kind with no row in
  force keeps the old behaviour (the Manager decides), so a company opts in by having rows. Two rows of one kind never
  overlap in dates (a trigger refuses it).
* `sod.review_manager`: the permission to review the Manager's own exceptions, given to the Admin.
* `sod_review.scope`: the Admin reviews the Manager's own exceptions as a list of its own, marked reviewed apart from
  the Manager's (`reviewers`: the main list, `manager`: the Manager's own exceptions).
* `budget.approve_large`: the permission to decide a budget top-up above Finance's limit, given to the Manager.
* `budget.approve_small`: the permission to decide a top-up above the automatic limit up to Finance's, given to Finance.
* `award.decide_late` (no default holder; a company gives it to its Operations role): deciding a late quote with stock
  cover beyond the buyer's days or value.
"""

from alembic import op

revision = "0304"
down_revision = "0303"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table small_decision_rule (
            id bigserial primary key,
            kind text not null check (kind in ('award_other', 'late_quote', 'budget_topup', 'price_rise', 'po_split')),
            code text not null,
            version integer not null check (version > 0),
            limits jsonb not null,
            note text,
            effective_from date not null,
            effective_to date,
            created_by text not null default 'service:system',
            created_at timestamptz not null default now(),
            unique (kind, version),
            check (effective_to is null or effective_to >= effective_from)
        )
        """
    )
    op.execute(
        """
        create function small_decision_rule_no_overlap() returns trigger language plpgsql as $$
        begin
            if exists (
                select 1 from small_decision_rule r where r.kind = new.kind and r.id <> new.id
                and daterange(r.effective_from, r.effective_to, '[]')
                    && daterange(new.effective_from, new.effective_to, '[]')
            ) then
                raise exception 'small_decision_rule: % already has a row in force on these dates', new.kind
                    using errcode = 'exclusion_violation';
            end if;
            return new;
        end $$
        """
    )
    op.execute(
        "create trigger small_decision_rule_no_overlap before insert or update on small_decision_rule "
        "for each row execute function small_decision_rule_no_overlap()"
    )
    op.execute("alter table sod_review add column scope text not null default 'reviewers'")
    op.execute("alter table sod_review drop constraint sod_review_pkey")
    op.execute("alter table sod_review add primary key (month, scope)")
    op.execute(
        "insert into role_permission (role, action) values ('Admin', 'sod.review_manager'), "
        "('Manager', 'budget.approve_large'), ('Finance', 'budget.approve_small') on conflict do nothing"
    )


def downgrade() -> None:
    op.execute("delete from sod_review where scope <> 'reviewers'")
    op.execute("alter table sod_review drop constraint sod_review_pkey")
    op.execute("alter table sod_review drop column scope")
    op.execute("alter table sod_review add primary key (month)")
    op.execute(
        "delete from role_permission where action in ('sod.review_manager', 'budget.approve_large', "
        "'budget.approve_small', 'award.decide_late')"
    )
    op.execute("drop table small_decision_rule")
    op.execute("drop function small_decision_rule_no_overlap()")
