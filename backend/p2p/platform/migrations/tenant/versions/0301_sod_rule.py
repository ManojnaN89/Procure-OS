"""Segregation of duties as versioned data, and the Manager's monthly review (owner, 12 Dec)

Revision ID: 0301
Revises: 0300
# chained by the integrator

* `sod_rule`: which pairs of duties one person may hold on one case, each with a mode and the dates it is in force.
  `block`: never. `needs_independent` (payer pairs): allowed only when another signer of the payment run holds none of
  the item's duties. `allowed_logged`: allowed, each use is an audit row `sod.exception` and a line of the monthly
  review; only approving the request may be so with paying, and the requester with receiving. Two rows of one pair
  never overlap in dates (a trigger refuses it). Every company starts with the platform's rows from 1 Apr 2025; a
  company with history keeps it on the rule it was decided by (every pair blocked) until the day before this migration,
  and the platform's rows start that day (rule 8). A demo company's own rows come from its `company.yaml`.
* `sod_review`: a month the Manager marked reviewed (the evidence an auditor asks for), with who and when.
* `sod.review`: the permission to read and mark the review, given to the Manager.
* `sod_review_new_supplier_days`: a supplier paid within this many days of its creation or of a bank change is listed.
"""

import sqlalchemy as sa
from alembic import op

revision = "0301"
down_revision = "0300"
branch_labels = None
depends_on = None

# The platform's rows (the approved 12 Dec design). Request approval is no conflict with paying: it is logged.
DEFAULTS = (
    ("SOD-01", "requester", "payer", "needs_independent"),
    ("SOD-02", "request_approver", "payer", "allowed_logged"),
    ("SOD-03", "po_maker", "payer", "needs_independent"),
    ("SOD-04", "po_approver", "payer", "needs_independent"),
    ("SOD-05", "receiver", "payer", "needs_independent"),
    ("SOD-06", "service_confirmer", "payer", "needs_independent"),
    ("SOD-07", "invoice_approver", "payer", "needs_independent"),
    ("SOD-08", "advance_requester", "payer", "needs_independent"),
    ("SOD-09", "bank_changer", "payer", "needs_independent"),
    ("SOD-10", "requester", "receiver", "block"),
)


def upgrade() -> None:
    op.execute(
        """
        create table sod_rule (
            id bigserial primary key,
            code text not null,
            version integer not null check (version > 0),
            duty_a text not null,
            duty_b text not null,
            mode text not null check (mode in ('block', 'needs_independent', 'allowed_logged')),
            note text,
            effective_from date not null,
            effective_to date,
            created_by text not null default 'service:system',
            created_at timestamptz not null default now(),
            unique (code, version),
            check (duty_a <> duty_b),
            check (effective_to is null or effective_to >= effective_from),
            check (
                (duty_b = 'payer' and duty_a in ('requester', 'po_maker', 'po_approver', 'receiver',
                    'service_confirmer', 'invoice_approver', 'advance_requester', 'bank_changer')
                    and mode in ('block', 'needs_independent'))
                or (duty_a = 'request_approver' and duty_b = 'payer'
                    and mode in ('block', 'needs_independent', 'allowed_logged'))
                or (duty_a = 'requester' and duty_b = 'receiver' and mode in ('block', 'allowed_logged'))
            )
        )
        """
    )
    op.execute("create index sod_rule_pair on sod_rule (duty_a, duty_b, effective_from)")
    op.execute(
        """
        create function sod_rule_no_overlap() returns trigger language plpgsql as $$
        begin
            if exists (
                select 1 from sod_rule r where r.duty_a = new.duty_a and r.duty_b = new.duty_b and r.id <> new.id
                and daterange(r.effective_from, r.effective_to, '[]')
                    && daterange(new.effective_from, new.effective_to, '[]')
            ) then
                raise exception 'sod_rule: % and % already have a row in force on these dates', new.duty_a, new.duty_b
                    using errcode = 'exclusion_violation';
            end if;
            return new;
        end $$
        """
    )
    op.execute(
        "create trigger sod_rule_no_overlap before insert or update on sod_rule "
        "for each row execute function sod_rule_no_overlap()"
    )
    bind = op.get_bind()
    history = bind.execute(
        sa.text("select exists (select 1 from payment_run) or exists (select 1 from goods_receipt)")
    ).scalar()
    insert = sa.text(
        "insert into sod_rule (code, version, duty_a, duty_b, mode, note, effective_from, effective_to) values "
        "(:code, :v, :a, :b, :mode, :note, coalesce(cast(:f as date), (now() at time zone 'Asia/Kolkata')::date), cast(:t as date))"
    )
    if history:  # what was decided before today stays on the rule it was decided by: every pair blocked
        bind.execute(
            insert,
            [{"code": code, "v": 1, "a": a, "b": b, "mode": "block", "note": "The rule before 12 Dec",
              "f": "2000-01-01", "t": None} for code, a, b, _ in DEFAULTS],
        )  # fmt: skip
        bind.execute(sa.text("update sod_rule set effective_to = (now() at time zone 'Asia/Kolkata')::date - 1"))
    bind.execute(
        insert,
        [{"code": code, "v": 2 if history else 1, "a": a, "b": b, "mode": mode,
          "note": "Platform default (owner, 12 Dec)", "f": None if history else "2025-04-01", "t": None}
         for code, a, b, mode in DEFAULTS],
    )  # fmt: skip
    op.execute(
        """
        create table sod_review (
            month text primary key check (month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
            reviewed_by text not null,
            reviewed_at timestamptz not null default now(),
            note text,
            counts jsonb not null default '{}'::jsonb
        )
        """
    )
    op.execute("insert into role_permission (role, action) values ('Manager', 'sod.review') on conflict do nothing")
    op.execute(
        "insert into org_setting (key, value, description) values ('sod_review_new_supplier_days', '30', "
        "'The monthly segregation review lists a supplier paid within this many days of its creation or of a bank "
        "change') on conflict do nothing"
    )


def downgrade() -> None:
    op.execute("delete from org_setting where key = 'sod_review_new_supplier_days'")
    op.execute("delete from role_permission where action = 'sod.review'")
    op.execute("drop table sod_review")
    op.execute("drop table sod_rule")
    op.execute("drop function sod_rule_no_overlap()")
