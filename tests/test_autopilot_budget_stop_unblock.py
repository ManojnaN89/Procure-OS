"""An order the Autopilot stopped for a budget that ran short goes on once Finance adds budget and retries the stop."""

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_autopilot_policy import NOW, TODAY
from test_orders import shop as shop  # noqa: F401
from test_sourcing import _price, _request
from test_sourcing import db as db  # noqa: F401
from test_sourcing import outbox as outbox  # noqa: F401

from p2p.agents import autopilot
from p2p.approvals import budget, budget_periods
from p2p.approvals import workflow as approval
from p2p.main import app
from p2p.platform import exception_cases, exceptions, permissions, proposals, users, worker
from p2p.platform.tokens import create_access_token
from p2p.sourcing.autopilot_buying import advance_buying

api = TestClient(app)
D = Decimal
PERIOD = TODAY.strftime("%Y-%m")


def _short_budget_order(shop, *, exempt: bool = False):
    """An approved request whose budget is cut before the order is drafted at a higher price: the Autopilot stops it."""
    slug = shop.info["slug"]
    finance = users.create_user(
        slug, f"fin{shop.info['sfx']}@x.example", "synthetic password", "Finance One", "Finance"
    )
    second = users.create_user(
        slug, f"fin2{shop.info['sfx']}@x.example", "synthetic password", "Finance Two", "Finance"
    )
    shop.execute(text("update autopilot_policy_version set enabled = true where revision = 1"))
    shop.execute(text("update supplier set state_code = '29', gstin = '29AAAAA0000A1Z2' where code = 'S1'"))
    _price(shop, "S1", "A", "1100.0000")
    request = _request(shop, "PR-BS-1", [("A", "10", None, "C1")], status="draft", total="10000.00")
    shop.execute(text("insert into gl_account (code, name) values ('AP-GL', 'Materials')"))
    shop.execute(
        text(
            "insert into cost_centre (code, name, location_code, active) values ('AP-CC', 'Production', 'WH-BLR', true)"
        )
    )
    shop.execute(
        text(
            "insert into budget (cost_centre_code, gl_code, period, amount, version, policy) "
            "values ('AP-CC', 'AP-GL', :p, 100000, 1, 'block')"
        ),
        {"p": PERIOD},
    )
    shop.execute(
        text(
            "update request_line set est_price = 1000, gl_code = 'AP-GL', cost_centre_code = 'AP-CC' where request_no = :n"
        ),
        {"n": request},
    )
    if exempt:
        shop.execute(
            text("update request set source_ref = 'replenishment:2026-11-06:t1' where no = :n"), {"n": request}
        )
    approval.submit(shop, slug, request, autopilot.ACTOR, today=TODAY)
    shop.execute(text("update budget set amount = 10500 where cost_centre_code = 'AP-CC'"))  # cut after the approval
    progress = advance_buying(shop, slug, request, now=NOW, attempt_key=request)
    shop.commit()
    assert len(progress.po_nos) == 1, progress
    return progress.po_nos[0], finance, second


def _headers(shop, who, role):
    return {"Authorization": f"Bearer {create_access_token(who, shop.info['slug'], role)}"}


def _stop(shop, no):
    return shop.execute(
        text("select id, assignee from task where kind = 'autopilot_stop' and payload#>>'{subject,ref}' = :n"),
        {"n": no},
    ).one()


def test_finance_adds_budget_and_retries_the_stop_and_the_order_goes_on(shop, outbox):  # noqa: F811
    # Given an order stopped at its draft because the budget ran short, handed to Finance
    no, finance, second = _short_budget_order(shop)
    stop = _stop(shop, no)
    assert stop.assignee == finance
    assert (
        shop.execute(text("select state from autopilot_po_release where po_no = :n"), {"n": no}).scalar() == "stopped"
    )
    (short,) = budget.check_order(shop, no, TODAY)
    assert short.check.available is not None and short.check.available < short.check.requested
    # When Finance reads the Exceptions screen, the stop is theirs and its next step is to add budget
    rows = api.get("/api/exceptions", headers=_headers(shop, finance, "Finance"), params={"mine": "true"}).json()[
        "rows"
    ]
    (row,) = [r for r in rows if r["kind"] == "autopilot_stop"]
    assert row["ref"] == no and row["mine"] and row["action_link"] == "#/close?adjust=true"
    # And Finance proposes the top-up that the screen points to; another Finance person approves it (no self-approval)
    proposal = budget_periods.propose_adjustment(
        shop,
        finance,
        {
            "kind": "supplement",
            "cost_centre_code": "AP-CC",
            "gl_code": "AP-GL",
            "amount": "50000",
            "period": PERIOD,
            "reason": "Order stopped for budget",
        },
    )
    shop.commit()
    with pytest.raises(permissions.PermissionDenied):
        proposals.approve(shop, proposal, finance)
    shop.rollback()
    proposals.approve(shop, proposal, second)
    shop.commit()
    # Then the order's own budget check now has room
    (check,) = budget.check_order(shop, no, TODAY)
    assert check.check.available is not None and check.check.available >= check.check.requested
    # When Finance retries the stop from the case, then the worker moves the order on again (held for its release)
    path = f"/api/autopilot/stops/{row['task_id']}/retry"
    reply = api.post(
        path,
        headers=_headers(shop, finance, "Finance"),
        json={"log_id": row["case"]["retry_log_id"], "reason": "Added"},
    )
    assert reply.status_code == 202, reply.text
    worker.run_once(tenant=shop.info["slug"])
    shop.expire_all()
    assert shop.execute(text("select state from autopilot_po_release where po_no = :n"), {"n": no}).scalar() == "held"
    # And the task is no longer on the screen: the stop is finished
    assert not [
        r for r in exceptions.everything(shop, TODAY, exception_cases._calendar(shop)) if r["kind"] == "autopilot_stop"
    ]  # noqa: SLF001


def test_a_replenishment_order_has_no_budget_check_whatever_its_cost_centre(shop):  # noqa: F811
    # Given an order made from a reorder-point request whose line has a cost centre, and the same without one
    no, _finance, _second = _short_budget_order(shop, exempt=True)
    request = shop.execute(text("select request_no from po_request where po_no = :n"), {"n": no}).scalar()
    # When its budget is checked at the order's price, then nothing is checked: the cost centre is not what matters
    assert budget.unbudgeted(shop, request)
    assert budget.check_order(shop, no, TODAY) == []
    shop.execute(text("update request_line set cost_centre_code = null where request_no = :n"), {"n": request})
    assert budget.check_order(shop, no, TODAY) == []
