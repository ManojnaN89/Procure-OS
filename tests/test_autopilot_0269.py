"""Migration 0269 (Autopilot step 3) on a company that has data from before it: control changes still waiting are retired
and can never run, a waiting purchase proposal stays actionable, a waiting bank change becomes a pending candidate with
its original attribution, a waiting activation of a new supplier is retired, and the lowest automatic purchase order
band becomes the buyer's from the rollout day with its limits and scope kept (earlier dates still read the old row).
The audit chains stay whole."""

import json
import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import rules
from p2p.formulas.calendar import pin_today
from p2p.platform import audit, proposals, routing, setting_changes, tenants

ROLLOUT = date(2026, 12, 1)


@pytest.fixture
def company(control_db: str) -> Iterator[str]:
    slug = "m69" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        yield slug
    finally:
        pin_today(None)
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def _to(slug: str, revision: str) -> None:
    engine = tenants.owner_engine(slug)
    try:
        config = tenants._config("tenant", engine.url.render_as_string(hide_password=False))  # noqa: SLF001
        command.downgrade(config, revision)
    finally:
        engine.dispose()


def _propose(db: Session, action: str, payload: dict, by: str = "7") -> int:
    return int(
        db.execute(
            text(
                "insert into proposal (action, summary, payload, proposed_by_type, proposed_by_id, risk, "
                "required_permission, status) values (:a, :a, cast(:p as jsonb), 'user', :b, 'high', 'x', 'pending') "
                "returning id"
            ),
            {"a": action, "p": json.dumps(payload), "b": by},
        ).scalar_one()
    )


def _bands(db: Session, lowest_top: str) -> None:
    db.execute(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
            "spend_type, approver_chain, version, effective_from, location_code) values "
            "('PO-01', 'po', 0, :top, 'ANY', 'ANY', 'ANY', 'auto', 1, '2025-04-01', 'ANY'), "
            "('PO-02', 'po', :next, 999999999, 'ANY', 'ANY', 'ANY', 'purchase_manager', 1, '2025-04-01', 'ANY'), "
            "('REQ-01', 'request', 0, 10000, 'ANY', 'ANY', 'ANY', 'auto', 1, '2025-04-01', 'ANY')"
        ),
        {"top": Decimal(lowest_top), "next": Decimal(lowest_top) + Decimal("0.01")},
    )


@pytest.mark.parametrize("lowest_top", ["100000.00", "90000.00"])  # Apex's, and another company's own limit
def test_the_lowest_automatic_order_band_becomes_the_buyers_from_the_rollout_day(company: str, lowest_top: str) -> None:
    _to(company, "0268")
    with Session(routing.engine_for(company)) as db:
        _bands(db, lowest_top)
        db.commit()
    pin_today(ROLLOUT)

    assert tenants.migrate_tenant(company).ok

    with Session(routing.engine_for(company)) as db:
        top = Decimal(lowest_top)
        now = rules.find_rule(db, "po", top, ROLLOUT)
        before = rules.find_rule(db, "po", top, date(2026, 11, 30))
        above = rules.find_rule(db, "po", top + Decimal("0.01"), ROLLOUT)
        chains = db.execute(
            text(
                "select version, approver_chain, effective_from, effective_to from approval_rule where rule_code = 'PO-01' order by version"
            )
        ).all()
        assert [(v, c) for v, c, _, _ in chains] == [(1, "auto"), (2, "buyer")]
        assert chains[0][3] == date(2026, 11, 30) and chains[1][2] == ROLLOUT and chains[1][3] is None
        assert (now.code, now.version, now.max_value) == ("PO-01", 2, top)
        assert (before.code, before.version) == ("PO-01", 1)  # an older document reads the version it used
        assert above.code == "PO-02"
        request_chain = db.execute(text("select approver_chain from approval_rule where rule_code = 'REQ-01'")).scalar()
        assert request_chain == "auto"  # only the order band changes
        assert db.execute(text("select source, value from approver_role where role = 'buyer'")).one() == (
            "designation",
            "Buyer",
        )
        assert audit.verify_chain(db) is None and audit.verify_chain(db, "setup_change") is None


def test_waiting_proposals_are_retired_or_moved_and_a_purchase_proposal_stays(company: str) -> None:
    _to(company, "0268")
    with Session(routing.engine_for(company)) as db:
        db.execute(
            text(
                "insert into supplier (code, legal_name, status) values ('S1', 'Alpha', 'active'), ('S6', 'Draft', 'draft'), "
                "('S7', 'Gone', 'active')"
            )
        )
        setup = _propose(db, "setup.change", {"kind": "policy", "area": "policy", "key": "budget_policy"})
        purchase = _propose(db, "po.short_close", {"po": "PO-1"})
        bank = _propose(db, "supplier.set_bank", {"supplier": "S1", "account_no": "000022222222", "ifsc": "ICIC0002222", "reason": "Moved"}, by="11")  # fmt: skip
        activation = _propose(db, "supplier.set_status", {"supplier": "S6", "to": "active", "reason": "x"})
        block = _propose(db, "supplier.set_status", {"supplier": "S7", "to": "blocked", "reason": "x"})
        db.commit()

    assert tenants.migrate_tenant(company).ok

    with Session(routing.engine_for(company)) as db:
        status = dict(db.execute(text("select id, status from proposal")).all())
        assert status == {
            setup: "expired",
            purchase: "pending",
            bank: "expired",
            activation: "expired",
            block: "pending",
        }
        note = db.execute(text("select decision_note from proposal where id = :i"), {"i": setup}).scalar()
        assert "retired" in note and "D60" in note
        candidate = db.execute(
            text(
                "select supplier_code, account_no, submitted_by, channel, status, legacy_proposal_id "
                "from supplier_bank_candidate"
            )
        ).one()
        assert candidate == ("S1", "000022222222", "11", "staff", "pending", bank)
        with pytest.raises(proposals.RetiredError):
            proposals.approve(db, setup, 1)
        assert setting_changes.pending(db) == []
        assert (
            db.execute(
                text("select count(*) from audit_event where action = 'proposal.expired' and actor_id = 'system'")
            ).scalar_one()
            == 3
        )
        assert audit.verify_chain(db) is None
