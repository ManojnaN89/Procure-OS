"""Roles and settings controls (Autopilot step 3, D60-D62)

- A control change applies at once (D60): the maker-checker proposals still waiting are retired with a system reason,
  and each change's email to the director is tracked in `setup_change_notice` (queued, or waiting for a director).
- A supplier's new bank account is a candidate (`supplier_bank_candidate`) that Finance verifies and makes live (D61); a
  bank change still waiting as a proposal becomes a pending candidate with its original attribution and the proposal's
  id kept as evidence. Finance holds `supplier.verify_bank`.
- Activating a new supplier is the purchase manager's own step: an activation still waiting as a proposal is retired
  (blocking and unblocking stay proposals).
- The lowest automatic purchase order band in force becomes the buyer's band from the rollout business date: a new
  version of the same rule with the same limits and scope, the old version closed the day before (earlier decisions
  keep pointing at it).

Revision ID: 0269
Revises: 0268
"""

from datetime import timedelta

import sqlalchemy as sa
from alembic import op

from p2p.formulas.calendar import business_today

revision = "0269"
down_revision = "0268"
branch_labels = None
depends_on = None

RETIRED_SETUP = "retired: control changes apply at once since D60; make the change again if it is still wanted"
RETIRED_ACTIVATION = "retired: the purchase manager activates a new supplier in one step since D61"


def _audit(action: str, entity: str, entity_id: object, after: str, reason: str) -> None:
    op.get_bind().execute(
        sa.text(
            "insert into audit_event (actor_type, actor_id, action, entity, entity_id, after, reason) "
            "values ('service', 'system', :a, :e, :i, cast(:af as jsonb), :r)"
        ),
        {"a": action, "e": entity, "i": str(entity_id), "af": after, "r": reason},
    )


def _expire(pid: int, note: str) -> None:
    op.get_bind().execute(
        sa.text(
            "update proposal set status = 'expired', decided_at = now(), decision_note = :n "
            "where id = :i and status = 'pending'"
        ),
        {"n": note, "i": pid},
    )
    _audit("proposal.expired", "proposal", pid, "null", note)


def upgrade() -> None:
    op.execute(
        """
        create table supplier_bank_candidate (
            id bigserial primary key,
            supplier_code text not null references supplier (code),
            account_no text not null,
            ifsc text not null,
            submitted_by text not null,
            channel text not null check (channel in ('staff', 'portal')),
            evidence_document_id bigint references document (id),
            reason text not null,
            status text not null default 'pending' check (status in ('pending', 'live', 'superseded')),
            submitted_at timestamptz not null default now(),
            decided_at timestamptz,
            decided_by text,
            account_id bigint references supplier_bank_account (id) on delete set null,
            legacy_proposal_id int references proposal (id)
        )
        """
    )
    op.execute(
        "create unique index supplier_bank_candidate_one_pending on supplier_bank_candidate (supplier_code) "
        "where status = 'pending'"
    )
    op.execute(
        """
        create table setup_change_notice (
            change_id bigint primary key,  -- no foreign key: setup_change is insert only and never truncated
            status text not null check (status in ('queued', 'no_director')),
            message_id text,
            director text,
            problem text,
            created_at timestamptz not null default now(),
            updated_at timestamptz not null default now()
        )
        """
    )
    op.execute(
        "insert into role_permission (role, action) values ('Finance', 'supplier.verify_bank') on conflict do nothing"
    )
    bind = op.get_bind()
    # control changes waiting for a second administrator
    for (pid,) in bind.execute(
        sa.text("select id from proposal where action = 'setup.change' and status = 'pending' order by id")
    ).all():
        _expire(int(pid), RETIRED_SETUP)
    # bank changes waiting: a pending candidate each (the latest per supplier), for Finance
    waiting = bind.execute(
        sa.text(
            "select p.id, p.proposed_by_id, p.payload from proposal p join supplier s on s.code = p.payload->>'supplier' "
            "where p.action = 'supplier.set_bank' and p.status = 'pending' order by p.id"
        )
    ).all()
    for pid, by, payload in waiting:
        account, ifsc = str(payload.get("account_no") or ""), str(payload.get("ifsc") or "")
        if not account or not ifsc:
            _expire(int(pid), "retired: the bank details in it were incomplete; enter them again")
            continue
        code = str(payload["supplier"])
        bind.execute(
            sa.text(
                "update supplier_bank_candidate set status = 'superseded', decided_at = now() "
                "where supplier_code = :c and status = 'pending'"
            ),
            {"c": code},
        )
        cid = bind.execute(
            sa.text(
                "insert into supplier_bank_candidate (supplier_code, account_no, ifsc, submitted_by, channel, reason, "
                "status, legacy_proposal_id) values (:c, :a, :i, :u, 'staff', :r, 'pending', :p) returning id"
            ),
            {
                "c": code,
                "a": account,
                "i": ifsc,
                "u": str(by),
                "r": str(payload.get("reason") or "bank change"),
                "p": pid,
            },
        ).scalar_one()
        _expire(int(pid), f"retired: moved to bank candidate {cid}, for Finance to verify and make live (D61)")
    # activations of new suppliers waiting: the purchase manager's step now
    for (pid,) in bind.execute(
        sa.text(
            "select p.id from proposal p join supplier s on s.code = p.payload->>'supplier' "
            "where p.action = 'supplier.set_status' and p.status = 'pending' and p.payload->>'to' = 'active' "
            "and s.status in ('draft', 'prospect') order by p.id"
        )
    ).all():
        _expire(int(pid), RETIRED_ACTIVATION)
    _buyer_band(business_today())


def _buyer_band(today: object) -> None:
    """The lowest automatic `po` band in force today: a new version naming the buyer, from today."""
    bind = op.get_bind()
    rows = (
        bind.execute(
            sa.text(
                "select * from approval_rule r where document = 'po' and approver_chain = 'auto' "
                "and effective_from <= :d and (effective_to is null or effective_to >= :d) "
                "and min_value = (select min(min_value) from approval_rule x where x.document = 'po' "
                "and x.effective_from <= :d and (x.effective_to is null or x.effective_to >= :d)) order by id"
            ),
            {"d": today},
        )
        .mappings()
        .all()
    )
    if not rows:
        return
    bind.execute(
        sa.text(
            "insert into approver_role (role, source, value) values ('buyer', 'designation', 'Buyer') on conflict do nothing"
        )
    )
    for r in rows:
        bind.execute(
            sa.text("update approval_rule set effective_to = :e where id = :i"),
            {"e": today - timedelta(days=1), "i": r["id"]},  # type: ignore[operator]
        )
        bind.execute(
            sa.text(
                "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
                "spend_type, approver_chain, version, effective_from, effective_to, location_code) values (:rc, 'po', "
                ":lo, :hi, :cat, :dep, :sp, 'buyer', :v, :d, null, :loc)"
            ),
            {
                "rc": r["rule_code"], "lo": r["min_value"], "hi": r["max_value"], "cat": r["category_code"],
                "dep": r["department_code"], "sp": r["spend_type"], "v": _next_version(str(r["rule_code"])), "d": today,
                "loc": r["location_code"],
            },
        )  # fmt: skip
        _audit(
            "approval_rule.version",
            "approval_rule",
            r["rule_code"],
            '{"approver_chain": "buyer", "from": "%s"}' % today,  # noqa: UP031 - a date in JSON text
            "Autopilot step 3: the lowest purchase order band is the buyer's",
        )


def _next_version(rule_code: str) -> int:
    found = (
        op.get_bind()
        .execute(
            sa.text("select coalesce(max(version), 0) + 1 from approval_rule where rule_code = :c"), {"c": rule_code}
        )
        .scalar_one()
    )
    return int(found)


def downgrade() -> None:
    op.execute("drop table setup_change_notice")
    op.execute("drop table supplier_bank_candidate")
