"""The buyer's Combine card: approved lines of two requisitions for one item become one RFQ, or one order when a
contract covers the item (POST /api/buying/combine). Nothing is made twice."""

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import TODAY, _headers, _logins, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, _price, _request, db, outbox  # noqa: F401 - fixtures

from p2p.main import app

client = TestClient(app)
LINES = [{"request_no": "PR-1", "line_no": 1}, {"request_no": "PR-2", "line_no": 1}]


def _buyer(db: Session) -> dict[str, str]:
    if "buyer_id" not in db.info:  # the logins are made once per company
        db.info["buyer_id"] = _logins(db)["buyer"]
    return _headers(db.info["slug"], db.info["buyer_id"], "Buyer")


def _card(db: Session) -> dict[str, Any] | None:
    board = client.get("/api/workspace/board/buyer", headers=_buyer(db)).json()
    return next((r for r in board["recommendations"] if r.get("kind") == "combine"), None)


def _count(db: Session, sql: str) -> int:
    return int(db.execute(text(sql)).scalar_one())


def test_one_click_makes_one_rfq_with_both_requisitions_lines_and_a_second_click_makes_nothing(shop: Session) -> None:
    # Given two approved requisitions for the same item, bought by quotation, neither sourced
    _request(shop, "PR-1", [("B", "5", None, "C1")])
    _request(shop, "PR-2", [("B", "7", None, "C1")])
    card = _card(shop)
    assert card and card["how"] == "rfq" and card["action"] == "Create one RFQ"

    # When the buyer confirms the card's action
    first = client.post("/api/buying/combine", json={"how": "rfq", "lines": LINES}, headers=_buyer(shop))

    # Then one draft RFQ holds a line of each requisition, it is audited, and nothing went to a supplier
    assert first.status_code == 200, first.text
    (rfq_no,) = first.json()["rfqs"]
    assert (_count(shop, "select count(*) from rfq"), _count(shop, "select count(*) from rfq_line")) == (1, 2)
    assert shop.execute(text("select status, type from rfq where no = :n"), {"n": rfq_no}).one() == (
        "draft",
        "combined",
    )
    assert shop.execute(
        text("select request_no, request_line_no from rfq_line where rfq_no = :n order by request_no"), {"n": rfq_no}
    ).all() == [("PR-1", 1), ("PR-2", 1)]
    assert _count(shop, f"select count(*) from audit_event where action = 'rfq.create' and entity_id = '{rfq_no}'") == 1
    assert _count(shop, "select count(*) from sourcing_decision where rfq_no is not null") == 2
    assert _card(shop) is None  # the card is gone: both lines are sourced

    # When the same dialog is confirmed again
    second = client.post("/api/buying/combine", json={"how": "rfq", "lines": LINES}, headers=_buyer(shop))

    # Then it is refused and no second RFQ or line appears
    assert second.status_code == 409
    assert (_count(shop, "select count(*) from rfq"), _count(shop, "select count(*) from rfq_line")) == (1, 2)


def test_a_line_not_waiting_to_be_sourced_cannot_be_combined(shop: Session) -> None:
    # Given one requisition still waiting for approval and one approved
    _request(shop, "PR-1", [("B", "5", None, "C1")])
    _request(shop, "PR-2", [("B", "7", None, "C1")], status="submitted")

    # When the buyer asks to combine both
    refused = client.post("/api/buying/combine", json={"how": "rfq", "lines": LINES}, headers=_buyer(shop))

    # Then nothing is made
    assert refused.status_code == 409
    assert _count(shop, "select count(*) from rfq") == 0


def test_two_requisitions_for_a_contract_item_become_one_order(shop: Session, outbox: Outbox) -> None:
    # Given a contract price for the item and two approved requisitions for it, not sourced
    _price(shop, "S1", "A", "100")
    _request(shop, "PR-1", [("A", "10", None, "C1")])
    _request(shop, "PR-2", [("A", "6", None, "C1")])
    card = _card(shop)
    assert card and card["how"] == "po" and card["action"] == "Create one PO"

    # When the buyer confirms
    made = client.post("/api/buying/combine", json={"how": "po", "lines": LINES}, headers=_buyer(shop))

    # Then one order carries both requisitions' quantities, each traced to its own requisition
    assert made.status_code == 200, made.text
    (po,) = made.json()["pos"]
    assert _count(shop, "select count(*) from po") == 1
    assert shop.execute(
        text("select request_no, request_line_no, qty from po_line_source where po_no = :p order by request_no"),
        {"p": po},
    ).all() == [("PR-1", 1, 10), ("PR-2", 1, 6)]
    assert _count(shop, f"select count(*) from audit_event where entity_id = '{po}'") > 0

    # And a second click makes no second order
    again = client.post("/api/buying/combine", json={"how": "po", "lines": LINES}, headers=_buyer(shop))
    assert again.status_code == 409 and _count(shop, "select count(*) from po") == 1
