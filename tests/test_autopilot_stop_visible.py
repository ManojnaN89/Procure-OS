"""A stop the Autopilot hands to a person is theirs on the Exceptions screen and on their home, with a next step that works."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_autopilot_checks import BUDGET, PO, _named_person, decide
from test_autopilot_policy import activate, company, made_company, settings_hook  # noqa: F401

from p2p.agents import autopilot
from p2p.main import app
from p2p.platform import exception_cases

api = TestClient(app)
ROWS = "/api/exceptions"
LOCKED = {**PO, "budget": {**BUDGET, "locked": True}}


@pytest.fixture
def stopped(company):
    """An order the Autopilot stopped for its budget: the task is Finance's."""
    finance = _named_person(company, "FIN", "Finance owner", "Finance")
    other = _named_person(company, "BUY", "Buying owner", "Buyer")
    activate(company)
    result = decide(company, "po.issue", LOCKED)
    assert (result.reason_code, result.assignee_id) == ("no_budget", finance)
    company.finance, company.other_buyer = finance, other
    return result


def _rows(company, user, role, **params):
    reply = api.get(ROWS, headers=company.h(user, role), params=params)
    assert reply.status_code == 200, reply.text
    return [r for r in reply.json()["rows"] if r["kind"] == "autopilot_stop"]


def test_the_budget_owner_sees_the_stop_as_theirs_with_the_way_to_fix_it(company, stopped):
    # Given the order stopped for its budget and handed to Finance
    # When Finance reads the Exceptions screen for what is theirs
    (row,) = _rows(company, company.finance, "Finance", mine="true")
    # Then it is theirs, with the order, its owner, the step that frees it and the retry of that stop
    assert (row["ref"], row["mine"], row["task_id"]) == ("PO-1", True, stopped.task_id)
    assert row["owner_name"] == "Finance owner" and row["owner"] == "Budget owner: Finance owner"
    assert row["next_step"].startswith("Add the missing budget") and row["next_step"].endswith("retry the stop")
    assert (row["action_label"], row["action_link"]) == ("Add budget", "#/close?adjust=true")
    assert row["record_link"] == "#/purchase-orders/PO-1" and row["area"] == "buying"
    assert row["case"]["retry_log_id"] == stopped.log_id


def test_the_budget_owner_sees_the_stop_on_their_home(company, stopped):
    # When Finance's home is built, then the stop is in its queue and opens the case on the Exceptions screen
    board = api.get("/api/workspace/board/finance", headers=company.h(company.finance, "Finance"))
    assert board.status_code == 200, board.text
    queue = [r for r in board.json()["queue"] if "PO-1" in str(r.get("record"))]
    assert len(queue) == 1 and queue[0]["href"].startswith("#/exceptions?kind=autopilot_stop")
    assert f"taskId={stopped.task_id}" in queue[0]["href"]


def test_the_buyer_sees_it_read_only_and_who_owns_it_while_a_stranger_does_not(company, stopped):
    # Given a requester with no part in buying or budgets
    stranger = _named_person(company, "REQ", "Requester", "Requester")
    # When the buyer reads all cases and only theirs
    (seen,) = _rows(company, company.buyer, "Buyer")
    # Then the row is there, not theirs, naming Finance's person; nothing is theirs; the stranger sees nothing
    assert seen["mine"] is False and seen["owner_name"] == "Finance owner" and seen["ref"] == "PO-1"
    assert _rows(company, company.buyer, "Buyer", mine="true") == []
    assert _rows(company, stranger, "Requester") == []
    # And the administrator's overview shows it, read only
    (overview,) = _rows(company, company.admin, "Admin")
    assert overview["mine"] is False


def test_only_the_person_holding_the_stop_may_retry_it_and_a_buyer_may_not(company, stopped):
    # Given the row's own retry id
    (row,) = _rows(company, company.finance, "Finance", mine="true")
    body = {"log_id": row["case"]["retry_log_id"], "reason": "Budget added"}
    path = f"/api/autopilot/stops/{row['task_id']}/retry"
    # When the buyer tries it, then it is not theirs; when Finance does, it is queued once and audited as theirs
    assert api.post(path, headers=company.h(company.buyer, "Buyer"), json=body).status_code == 404
    assert api.post(path, headers=company.h(company.finance, "Finance"), json=body).status_code == 202
    queued = company.db.execute(text("select actor, reason_code from autopilot_log where phase = 'retry_queued'")).all()
    assert [(a, c) for a, c in queued] == [(f"user:{company.finance}", "retry_queued")]


def test_the_hourly_sweep_and_a_reassignment_leave_the_autopilots_own_task_alone(company, stopped):
    # Given the stop's task with its own step (the Autopilot's action) and owner
    before = company.db.execute(
        text("select assignee, step, case_key from task where id = :i"), {"i": stopped.task_id}
    ).one()
    # When the sweep runs, then it opens no second case for the row and does not touch the task
    exception_cases.sweep(company.db, company.slug)
    after = company.db.execute(
        text("select assignee, step, case_key from task where id = :i"), {"i": stopped.task_id}
    ).one()
    assert after == before and before.step == "po.issue"
    assert company.db.execute(text("select count(*) from task where kind = 'exception'")).scalar() == 0
    # And handing it on by the case route is refused: the Autopilot keeps its own rules for who holds a stop
    reply = api.post(
        f"/api/cases/{stopped.task_id}/reassign",
        headers=company.h(company.finance, "Finance"),
        json={"to": company.other_buyer, "reason": "Try"},
    )
    assert reply.status_code == 409 and "Autopilot" in reply.text


def test_a_stop_that_cannot_be_retried_offers_no_retry(company):
    # Given a stop of a step with no retry (the MRP run stays with its planner)
    _named_person(company, "PLAN", "Planner owner", "Planner")
    activate(company)
    stop = decide(company, "po.issue", {**PO, "requires_erp": True, "freshness": []}, attempt="stale")
    assert stop.reason_code == "stale_data" and "mrp.run" not in autopilot.RETRY_HANDLERS
    # When the stop of a step the handlers know is read, then it carries its retry; the unknown one does not
    planner = company.db.execute(text("select assignee from task where id = :i"), {"i": stop.task_id}).scalar()
    (row,) = _rows(company, planner, "Planner", mine="true")
    assert row["case"]["retry_log_id"] == stop.log_id  # po.issue has a handler
    company.db.execute(
        text("update task set payload = jsonb_set(payload, '{action}', '\"mrp.run\"') where id = :i"),
        {"i": stop.task_id},
    )
    company.db.commit()
    (row,) = _rows(company, planner, "Planner", mine="true")
    assert "retry_log_id" not in (row["case"] or {})


def test_a_stop_with_no_budget_row_to_add_to_says_so_instead_of_sending_finance_to_a_budget(company):
    # Given an order stopped for budget although it carries no budget check at all (stock from the plan)
    _named_person(company, "FIN", "Finance owner", "Finance")
    activate(company)
    stop = decide(company, "po.issue", {**PO, "budget": []}, attempt="exempt")
    assert stop.reason_code == "no_budget"
    # When Finance reads the case
    finance = company.db.execute(text("select assignee from task where id = :i"), {"i": stop.task_id}).scalar()
    (row,) = _rows(company, finance, "Finance", mine="true")
    # Then it is theirs and honest about it: no budget to add, so no button to a budget form
    assert row["mine"] is True and row["next_step"].startswith("No budget check applies to this order")
    assert row["action_label"] == "Review stop" and "action_link" not in row
