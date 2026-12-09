"""The buyer's lists load without doing work nobody sees: the menu badges are counted, not read from three full lists;
an awarded RFQ is not compared again; the top bar asks for the places without their stock."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import TODAY, _headers, _logins, _sent_rfq, _three_quotes, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, _request, db, outbox  # noqa: F401 - fixtures

from p2p.main import app
from p2p.orders import quotes
from p2p.platform import sod

client = TestClient(app)


def test_the_buyer_menu_counts_are_the_sizes_of_the_lists_with_a_request_to_source_and_a_quotation_to_award(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given a quotation request whose three suppliers have all quoted, and another approved request nobody has sourced
    buyer = _headers(shop.info["slug"], _logins(shop)["buyer"], "Buyer")
    _, rfq = _sent_rfq(shop, outbox)
    _three_quotes(shop, rfq)
    _request(shop, "R-2", [("A", "3", None, "C1")])

    # When the buyer's menu badges are read
    counts = client.get("/api/buyer-menu-counts", headers=buyer).json()

    # Then each is the size of the list behind it
    rfqs = client.get("/api/rfqs", headers=buyer).json()
    ready = [r["id"] for r in rfqs if r["ready_to_award"]]
    assert ready == [rfq] and counts["ready_to_award"] == 1
    to_source = client.get("/api/requisitions?buying=true", headers=buyer).json()
    assert counts["to_source"] == len([r for r in to_source if r["stage"] == "sourcing"]) >= 1
    orders = client.get("/api/purchase-orders", headers=buyer).json()
    assert counts["late"] == len([o for o in orders if o["delivery"]["overdue"] or o["delivery"]["delayed"]])


def test_an_awarded_quotation_request_lists_what_it_was_awarded_for_without_comparing_its_quotes_again(
    shop: Session,
    outbox: Outbox,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a quotation request awarded to its recommended supplier
    buyer = _headers(shop.info["slug"], _logins(shop)["buyer"], "Buyer")
    _, rfq = _sent_rfq(shop, outbox)
    _three_quotes(shop, rfq)
    quotes.award(shop, rfq, {1: "S1"}, sod.user(7), as_of=TODAY)
    name = shop.execute(text("select coalesce(trade_name, legal_name) from supplier where code = 'S1'")).scalar_one()

    # When the list is read and a comparison would fail the test
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("an awarded request's quotes were compared again")

    monkeypatch.setattr(quotes, "comparison_as_shown", refuse)
    listed = next(r for r in client.get("/api/rfqs", headers=buyer).json() if r["id"] == rfq)

    # Then it shows the supplier and the value the award stored: 5 pieces at the net price of 180
    assert listed["status"] == "awarded"
    assert listed["best_quote"] == {"supplier": name, "total": "900.00"}


def test_the_places_come_without_their_stock_when_the_top_bar_asks_for_only_the_places(
    shop: Session,
) -> None:
    # Given a signed-in buyer
    buyer = _headers(shop.info["slug"], _logins(shop)["buyer"], "Buyer")

    # When the places are read the two ways
    full = client.get("/api/masters/locations", headers=buyer).json()
    light = client.get("/api/masters/locations?stock=false", headers=buyer).json()

    # Then the light list names the same places and leaves the stock figures out
    assert [p["code"] for p in light] == [p["code"] for p in full] != []
    assert all("items" in p and "on_hand_usably" in p for p in full)
    assert not any("items" in p or "on_hand_usably" in p for p in light)
