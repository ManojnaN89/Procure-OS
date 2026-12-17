"""Edges between a sourced request and its approved order: an order approval that waits is chased like a request's, and
a contract that lapsed before ordering never prices the order."""

from datetime import date, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import _logins, _ordered, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, _price, _request, _source, db, outbox  # noqa: F401 - fixtures

from p2p.orders import service, workflow
from p2p.platform import worker

TODAY = date(2026, 11, 6)


def test_an_order_approval_left_waiting_moves_to_the_approvers_manager_after_the_working_days(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    # given an order waiting for the procurement head, whose own manager is the director
    logins = _logins(shop)
    _, _, made = _ordered(shop, outbox)
    (po_no,) = made.waiting
    task = shop.execute(
        text("select id, due_at, escalation_chain from task where payload->>'po_no' = :p"), {"p": po_no}
    ).one()
    assert list(task.escalation_chain) == [logins["director"]]
    reminders = shop.execute(text("select count(*) from audit_event where action = 'po.remind'")).scalar_one()
    assert reminders == 0
    assert workflow.can_act(shop, po_no, logins["director"]) is False
    shop.rollback()  # can_act locks the order row; let the worker take it

    # when the reminder time and then the escalation time pass with no decision
    worker.run_once(now=task.due_at + timedelta(minutes=1))
    shop.rollback()

    # then the approver was reminded once, the task moved to the director, who may now decide it on their behalf
    assert shop.execute(text("select count(*) from audit_event where action = 'po.remind'")).scalar_one() == 1
    assert (
        shop.execute(text("select assignee from task where id = :i"), {"i": task.id}).scalar_one() == logins["director"]
    )
    assert shop.execute(text("select delegate from po_approval_step where po_no = :p"), {"p": po_no}).scalar_one() == (
        "U1"
    )
    assert workflow.can_act(shop, po_no, logins["director"]) is True
    assert workflow.can_act(shop, po_no, logins["procurement"]) is True  # the approver can still decide it
    assert workflow.approve(shop, shop.info["slug"], po_no, logins["director"], "covering") == "approved"


def test_a_contract_line_whose_contract_expired_before_ordering_is_not_ordered_at_the_old_price(
    shop: Session,  # noqa: F811
) -> None:
    # given a line sourced on contract K-ACTIVE at Rs 100
    _price(shop, "S1", "A", "100")
    request = _request(shop, "R-K1", [("A", "10", None, "C1")])
    _source(shop, request, dispatch=False)
    assert shop.execute(
        text("select method from sourcing_decision where request_no = :n"), {"n": request}
    ).scalar() == ("contract")

    # when the contract ends before the order is made
    shop.execute(text("update contract set valid_to = '2026-11-05' where code = 'K-ACTIVE'"))
    shop.commit()
    made = service.order_request(shop, shop.info["slug"], request, as_of=TODAY)

    # then no order is made at the old price, and the line goes back to be sourced again, with the reason
    assert made.pos == [] and shop.execute(text("select count(*) from po_line")).scalar_one() == 0
    assert any("no longer in force" in note and "back to sourcing" in note for note in made.skipped)
    line = shop.execute(text("select status from request_line where request_no = :n"), {"n": request}).scalar_one()
    assert line == "open"
    assert (
        shop.execute(text("select count(*) from sourcing_decision where request_no = :n"), {"n": request}).scalar() == 0
    )
    (event,) = shop.execute(
        text("select before, reason from audit_event where action = 'sourcing.route_back'")
    ).mappings()
    assert event["before"]["contract"] == "K-ACTIVE" and "no longer in force" in event["reason"]

    # and sourced again, it no longer takes the expired contract
    again = _source(shop, request, dispatch=False)
    assert shop.execute(
        text("select method from sourcing_decision where request_no = :n"), {"n": request}
    ).scalar() != ("contract")
    assert again.request_no == request
