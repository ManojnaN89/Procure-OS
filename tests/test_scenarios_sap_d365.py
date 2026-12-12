"""Scenario tests: P2P behaviour of SAP S/4HANA and Dynamics 365 that this platform copies (plan sheet 'SAP-D365 Benchmark').

Each test is named after a scenario and written as given / when / then. A scenario whose feature is not built yet is an
expected failure that fails only because the feature is missing (ImportError or AttributeError). It is strict: the day
the feature exists the test starts to pass, pytest reports it as a failure, and the marker must be removed. Until then
the test is the written specification of the feature. Scenarios 3, 5, 6 and 13 run for real. Scenario 4 is not built:
a small request approves itself on its value, budget and price (tests/test_request_approval_limit.py), but there is no
policy flag or watch list. The other scenarios are covered by the tests of their step (replenishment, buying route,
sourcing, comparison, supplier selection, orders, invoices, payment formulas), two of them in this platform's own way:
a request covered by stock or open orders is flagged, not reduced (scenario 2, the need check), and every supplier price
change waits for the buyer, none is accepted by itself (scenario 12, the owner's rule; tests/test_supplier_confirmation.py).
"""

import uuid
from collections.abc import Iterator
from datetime import datetime
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST
from p2p.formulas.receipt import ReceiptStatus, receipt_status
from p2p.platform import permissions, routing, sod, tasks, tenants, users, worker
from p2p.platform.sod import Actor
from p2p.rules import engine as rules

pytestmark = pytest.mark.scenario


def not_built(step: str, feature: str) -> pytest.MarkDecorator:
    return pytest.mark.xfail(raises=(ImportError, AttributeError), strict=True, reason=f"{feature} is built in {step}")


@pytest.fixture
def db(control_db: str) -> Iterator[Session]:
    slug = "t" + uuid.uuid4().hex[:8]
    tenants.create_tenant(slug, load_reference=False)
    with Session(routing.engine_for(slug)) as session:
        session.info["slug"] = slug
        yield session
    routing.clear_engine_cache()


# 3. Approval ---------------------------------------------------------------------------------


def test_scenario_03_approval_is_routed_by_value_band_from_a_decision_table(db: Session) -> None:
    # given a published approval table: up to 50,000 manager, up to 5 lakh department head, above that the CFO
    from test_rules_engine import approval_table

    actor = Actor("user", "1")
    rules.save_draft(db, "approval", approval_table(), actor)
    rules.publish(db, "approval", actor)

    # when requests of 40,000, 60,000 and 6 lakh are evaluated
    routes = [
        rules.evaluate(db, "approval", {"value": v}, actor, case_ref="REQ-1").result["approver"]
        for v in (40000, 60000, 600000)
    ]

    # then each goes to the right approver, and the rule version that decided is on record
    assert routes == ["manager", "dept_head", "cfo"]
    assert db.execute(text("select count(*) from rule_evaluation where version = 1")).scalar_one() == 3


@not_built("P1", "auto-approval (FR29)")
def test_scenario_04_auto_approval_needs_every_condition_to_hold() -> None:
    from p2p.approvals.auto import can_auto_approve

    # given a catalogue item of 8,000 within the 10,000 cap with budget available and no flags,
    base = dict(
        value=Decimal(8000),
        cap=Decimal(10000),
        budget_available=True,
        catalogue_item=True,
        policy_flag=False,
        split_flag=False,
        watch_list=False,
    )
    assert can_auto_approve(**base)
    # when any one condition fails, then a person must approve
    for failing in (
        {"value": Decimal(10001)},
        {"budget_available": False},
        {"catalogue_item": False},
        {"policy_flag": True},
        {"split_flag": True},
        {"watch_list": True},
    ):
        assert not can_auto_approve(**{**base, **failing})


def test_scenario_05_a_user_cannot_approve_what_they_requested(db: Session) -> None:
    # given a requester who also has approval rights and a limit
    slug = db.info["slug"]
    uid = users.create_user(slug, f"a{uuid.uuid4().hex[:6]}@example.com", "correct horse battery", "Both", "Approver")
    users.set_limit(slug, uid, "request", Decimal("1000000"))

    # when they try to approve their own request, then it is refused
    with pytest.raises(permissions.PermissionDenied, match="requester"):
        permissions.authorize_approval(
            db,
            uid,
            action="request.approve",
            document="request",
            value=Decimal(5000),
            duty="approver",
            case_actors={"requester": sod.user(uid)},
        )


def test_scenario_06_an_approval_not_done_in_time_escalates_to_the_next_person(db: Session) -> None:
    # given a task for the first approver with an 8 working-hour SLA, raised Friday 5 pm, escalating to a second person
    slug = db.info["slug"]
    first, second = (
        users.create_user(slug, f"s{i}{uuid.uuid4().hex[:5]}@example.com", "correct horse battery", f"A{i}", "Approver")
        for i in (1, 2)
    )
    tid = tasks.create_task(
        db,
        slug,
        kind="approve",
        title="Approve REQ-1",
        assignee=first,
        sla_hours=8,
        escalation_chain=[second],
        now=datetime(2026, 11, 6, 17, 0, tzinfo=IST),
    )

    # when Monday 4 pm has passed without a decision
    worker.run_once(now=datetime(2026, 11, 9, 16, 1, tzinfo=IST))

    # then the task is with the second person
    db.expire_all()
    assert db.execute(text("select assignee from task where id = :i"), {"i": tid}).scalar_one() == second


# 8. Receipt ----------------------------------------------------------------------------------


def test_scenario_13_receiving_more_than_ordered_beyond_the_tolerance_is_blocked() -> None:
    # given an order of 100 with a 5% over-delivery tolerance
    # when 105 have been received in total, then it is accepted; one more unit beyond is blocked
    assert receipt_status(100, 105, over_pct=5) is ReceiptStatus.COMPLETE
    assert receipt_status(100, 106, over_pct=5) is ReceiptStatus.OVER_BLOCKED
