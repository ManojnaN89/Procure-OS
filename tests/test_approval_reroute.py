from datetime import date, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from p2p.agents import autopilot_policy
from p2p.approvals import rules
from p2p.formulas.calendar import IST, BusinessCalendar
from p2p.invoices import release
from p2p.orders import autopilot_release, workflow
from p2p.platform import audit, exception_cases, exceptions, notifications, order_api, proposals
from p2p.platform.routing import TenantContext
from p2p.platform.sod import user
from p2p.sourcing import award_approval

TODAY = date(2026, 12, 4)


@pytest.mark.parametrize("end", ["withdrawn", "stale"])
def test_ending_an_award_closes_its_old_approval_tasks(monkeypatch: pytest.MonkeyPatch, end: str) -> None:
    # Given a waiting award with open tasks, including one created before tasks carried decision ids.
    db = MagicMock()
    db.execute.return_value.first.return_value = (24,)
    db.execute.return_value.all.return_value = [(51,), (52,)]
    record = MagicMock()
    monkeypatch.setattr(audit, "record", record)
    monkeypatch.setattr(award_approval, "_waiting_or_refuse", lambda *_: decision)
    decision = {"id": 24, "rfq_no": "RFQ-TEST", "proposed_by": "10", "recommendation_id": None, "proposal_id": None}

    # When it is withdrawn by the buyer or goes stale and is replaced.
    if end == "withdrawn":
        award_approval.withdraw(db, "RFQ-TEST", 10, "Route to the new manager")
    else:
        award_approval.go_stale(db, None, decision, "The selection changed")

    # Then only open tasks for that decision (or legacy tasks for that RFQ) are selected and closed with audit rows.
    calls = [call.args for call in db.execute.call_args_list]
    query, params = next((sql, args) for sql, args in calls if "select id from task" in str(sql))
    assert "status in ('open', 'overdue')" in str(query)
    assert "payload->>'decision_id' = :decision or payload->>'decision_id' is null" in str(query)
    assert params == {"kind": award_approval.TASK, "rfq": "RFQ-TEST", "decision": "24"}
    assert [args["i"] for sql, args in calls if "update task set status = 'done'" in str(sql)] == [51, 52]
    assert [call.args[4] for call in record.call_args_list if call.args[2] == "task.complete"] == [51, 52]
    db.commit.assert_called_once()


def test_buyer_resubmits_an_unchanged_sent_back_order_using_todays_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given a sent-back order at version 2, today's routing puts the buyer and the new manager in separate roles.
    db = MagicMock()
    po = {
        "no": "PO-TEST",
        "status": "draft",
        "version": 2,
        "approval_round": 1,
        "decision_reason": f"{workflow.SENT_BACK}Previous Manager: Review",
        "total": Decimal("100.00"),
        "ship_to_location": "TEST",
        "hold_reason": None,
    }
    monkeypatch.setattr(workflow, "_locked", lambda *_: po)
    monkeypatch.setattr(workflow, "business_today", lambda: TODAY)
    monkeypatch.setattr(autopilot_release, "po_cases", lambda *_: [])
    monkeypatch.setattr(autopilot_release, "lock_cases", lambda *_: None)
    monkeypatch.setattr(autopilot_release, "find", lambda *_: None)
    monkeypatch.setattr(autopilot_policy, "policy_in_force", lambda *_: MagicMock(po_mode="local"))
    monkeypatch.setattr(workflow.budget, "check_order", lambda *_: [])
    monkeypatch.setattr(workflow, "makers", lambda *_: frozenset({"BUYER"}))
    monkeypatch.setattr(workflow, "org_code_of", lambda *_: "SUBMITTER")
    monkeypatch.setattr(workflow, "name_of", lambda _, code: code)
    rule = rules.ApprovalRule("PO-TEST", 3, ("manager",), Decimal("0.00"), Decimal("1000.00"))
    find_rule = MagicMock(return_value=rule)
    resolve = MagicMock(return_value=[rules.Step("manager", "NEW-MANAGER")])
    open_step = MagicMock()
    record = MagicMock()
    monkeypatch.setattr(rules, "find_rule", find_rule)
    monkeypatch.setattr(rules, "resolve_chain", resolve)
    monkeypatch.setattr(workflow.touchless, "decide", lambda *_: False)
    monkeypatch.setattr(workflow, "_open_step", open_step)
    monkeypatch.setattr(audit, "record", record)
    buyer = TenantContext("test-company", 10, "buyer")

    # When the buyer uses the resubmit endpoint without changing the order.
    result = order_api.resubmit_order("PO-TEST", {"version": 2}, db, buyer)

    # Then the same order version enters a new round, with the current rules, a task, and an audit row.
    assert result == {"status": "submitted"}
    find_rule.assert_called_once_with(db, "po", Decimal("100.00"), TODAY)
    assert resolve.call_args.kwargs["exclude"] == {"BUYER", "SUBMITTER"}
    assert resolve.call_args.kwargs["on_date"] == TODAY
    step = next(
        call.args[1] for call in db.execute.call_args_list if "insert into po_approval_step" in str(call.args[0])
    )
    assert (step["r"], step["ver"], step["who"], step["st"]) == (2, 2, "NEW-MANAGER", "pending")
    assert record.call_args.args[2] == "po.submit"
    assert record.call_args.kwargs["rule_version"] == "PO-TEST:v3"
    open_step.assert_called_once_with(db, "test-company", "PO-TEST", Decimal("100.00"), 1, 2)


@pytest.mark.parametrize(
    ("status", "reason", "version"),
    [
        ("draft", None, 2),
        ("submitted", f"{workflow.SENT_BACK}Manager: Review", 2),
        ("draft", f"{workflow.SENT_BACK}Manager: Review", 1),
    ],
)
def test_buyer_cannot_resubmit_an_order_outside_the_sent_back_state_or_seen_version(
    monkeypatch: pytest.MonkeyPatch, status: str, reason: str | None, version: int
) -> None:
    # Given a regular draft, a submitted order, or a sent-back order at a newer version.
    db = MagicMock()
    monkeypatch.setattr(workflow, "_locked", lambda *_: {"status": status, "decision_reason": reason, "version": 2})
    monkeypatch.setattr(autopilot_release, "po_cases", lambda *_: [])
    monkeypatch.setattr(autopilot_release, "lock_cases", lambda *_: None)

    # When the buyer tries to resubmit, then it is refused before any write.
    with pytest.raises(HTTPException) as error:
        order_api.resubmit_order("PO-TEST", {"version": version}, db, TenantContext("test-company", 10, "buyer"))
    assert error.value.status_code == 409
    db.execute.assert_not_called()
    db.commit.assert_not_called()


@pytest.mark.parametrize(
    ("person", "granted", "refusal"),
    [
        ("OLD-MANAGER", "invoice.approve", None),
        ("NEW-DEPUTY", "invoice.approve", None),
        ("NEW-MANAGER", "invoice.approve", None),
        ("EXPIRED-DEPUTY", "invoice.approve", "active deputy"),
        ("OLD-MANAGER", "", "needs `invoice.approve`"),
        ("RECEIVER", "invoice.approve", "received or inspected"),
        ("MAKER", "invoice.approve", "made the order"),
        ("OLD-MANAGER", "po.create", None),
        ("MAKER", "po.create", "made the order"),
    ],
)
def test_pending_price_release_is_reassigned_only_to_an_eligible_approver(
    monkeypatch: pytest.MonkeyPatch, person: str, granted: str, refusal: str | None
) -> None:
    # Given a pending release naming the old manager, today's rule and delegations name different people.
    db = MagicMock()
    payload = {
        "invoice": "INV-TEST",
        "kind": "price",
        "approver": "OLD-MANAGER",
        "delegate": "EXPIRED-DEPUTY",
        "band": "buyer" if granted == "po.create" else "people",
        "asked_by": "40",
        "variance": "10.00",
    }
    db.execute.return_value.first.side_effect = lambda: None
    db.execute.return_value.mappings.return_value.one.return_value = {"no": "PO-TEST"}
    db.execute.return_value.__iter__.return_value = [("PO-TEST",)]

    def execute(sql: object, _params: object) -> MagicMock:
        result = db.execute.return_value
        if "select entered_by from invoice" in str(sql):
            return MagicMock(first=MagicMock(return_value=("40",)))
        if "select name, designation" in str(sql):
            return MagicMock(first=MagicMock(return_value=("Previous Manager", "Manager")))
        return result

    db.execute.side_effect = execute
    monkeypatch.setattr(release, "business_today", lambda: TODAY)
    monkeypatch.setattr(release, "org_code_of", lambda *_: person)
    monkeypatch.setattr(release, "_receipt_person", lambda *_: person == "RECEIVER")
    monkeypatch.setattr(workflow, "makers", lambda *_: {"MAKER"})
    deputy = MagicMock(return_value={"OLD-MANAGER"} if person in {"NEW-DEPUTY", "RECEIVER", "MAKER"} else set())
    monkeypatch.setattr(release.deputies, "stands_in_for", deputy)
    band = release.Band("people", Decimal("10.00"), Decimal("2.00"), "Current variance rule", None)
    monkeypatch.setattr(release, "variance_band", lambda *_: band)
    current = MagicMock(return_value=rules.Step("manager", "NEW-MANAGER"))
    monkeypatch.setattr(release, "decider", current)
    monkeypatch.setattr(
        exceptions,
        "_rows",
        lambda *_: [
            {
                "no": "INV-TEST",
                "supplier_invoice_no": "SUP-INV-1",
                "supplier": "Test Supplier",
                "received_on": TODAY,
                "block_reason": "Price variance",
                "total": Decimal("510.00"),
                "reasons": ["price_variance"],
                "release": payload,
                "asker": "40",
                "entered_by": "40",
                "required_permission": "po.create" if payload["band"] == "buyer" else "invoice.approve",
            }
        ],
    )
    stuck = next(exceptions._invoices(db))
    monkeypatch.setattr(exception_cases, "_case", lambda *_: (9, "exception", "invoice:INV-TEST", 10, 0, 0, 24, 0, []))
    monkeypatch.setattr(exception_cases, "_calendar", lambda *_: BusinessCalendar())
    monkeypatch.setattr(exception_cases, "_row_for", lambda *_: stuck)
    monkeypatch.setattr(exception_cases, "_manager_chain", lambda *_: [])
    monkeypatch.setattr(exception_cases, "_granted", lambda *_: {granted} if granted else set())
    monkeypatch.setattr(exception_cases, "org_code_of", lambda *_: person)
    monkeypatch.setattr(exception_cases, "name_of", lambda _, code: code)
    monkeypatch.setattr(notifications, "notify", MagicMock())
    record = MagicMock()
    monkeypatch.setattr(audit, "record", record)
    now = datetime(2026, 12, 4, 10, tzinfo=IST)

    # When the case is reassigned, then it follows the same permission and segregation checks as the release.
    if refusal is None:
        assert exception_cases.reassign(db, "test-company", 9, 20, "Manager changed", 10, now)["assignee"] == person
        assert record.call_args.args[2] == "case.reassign"
        proposals.GUARDS[release.ACTION](db, payload, user(20))
        if person == "NEW-DEPUTY":
            assert deputy.call_args.kwargs == {"cover": release.deputies.APPROVALS, "on": TODAY}
        elif person == "NEW-MANAGER":
            assert current.call_args.args[-1] == TODAY
    else:
        with pytest.raises(exception_cases.CaseError, match=refusal):
            exception_cases.reassign(db, "test-company", 9, 20, "Manager changed", 10, now)
        record.assert_not_called()
        db.commit.assert_not_called()
