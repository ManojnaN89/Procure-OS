"""Every version of a request, and the version an approval step was bound to

Revision ID: 0248
Revises: 0247
# chained by the integrator

An approval was given to a request number, not to the lines the approver was shown, and an ERP demand change
could move a need-by on a submitted request without the approval noticing (G8).

`request_version` holds the request as it was when it was submitted: the header and every line with its
allocations, a `digest` of those facts, and how that version ended (`submitted`, `approved`, `returned`,
`rejected`, `superseded`). `request.version` is the version in play; `approval_step.request_version` is the one
that step was handed. Before a step decides, the facts of the request are compared with the version that step
was bound to: a difference is a stale approval, and the request goes back to its requester rather than being
approved on lines the approver never saw.
"""

from alembic import op

revision = "0248"
down_revision = "0247"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create table request_version (
            request_no text not null references request (no) on delete cascade,
            version integer not null check (version > 0),
            status text not null default 'submitted'
                check (status in ('submitted', 'approved', 'returned', 'rejected', 'superseded')),
            round integer not null default 0,
            rule_code text,
            rule_version integer,
            total_value numeric(18,2) not null default 0,
            digest text not null,
            snapshot jsonb not null,
            made_at timestamptz not null default now(),
            made_by text,
            reason text,
            decided_at timestamptz,
            decided_by text,
            primary key (request_no, version)
        )
        """
    )
    op.execute("create index request_version_status on request_version (status, made_at desc)")
    op.execute("alter table request add column version integer not null default 0")
    op.execute("alter table approval_step add column request_version integer")
    # a step that was already opened before this migration has no version: the first decision on it binds the facts
    # as they are then, which is the best we have, and the audit says so.


def downgrade() -> None:
    op.execute("alter table approval_step drop column request_version")
    op.execute("alter table request drop column version")
    op.execute("drop index request_version_status")
    op.execute("drop table request_version")
