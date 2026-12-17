"""What the purchase order API exposes to delivery roles and to buyers."""

from po_versions_support import buyer, client, sent_order
from sqlalchemy.orm import Session
from test_orders import _headers, shop  # noqa: F401 - pytest fixture
from test_sourcing import Outbox, db, outbox  # noqa: F401 - pytest fixtures

from p2p.platform import permissions, users


def test_store_sees_delivery_facts_and_cannot_fetch_the_commercial_order(shop: Session, outbox: Outbox) -> None:
    # Given a sent order with a contract price and a store receiver without price access.
    no, logins, _ = sent_order(shop, outbox)
    assert not permissions.can_anywhere(shop, logins["store"], "price.view")
    url = f"/api/purchase-orders/{no}"
    store = _headers(shop.info["slug"], logins["store"], "Store")

    # When the store and the buyer open the same order.
    delivery = client.get(url, headers=store)
    commercial = client.get(url, headers=buyer(shop, logins))

    # Then the store gets an explicit delivery-only payload, including its permitted receipt action.
    assert delivery.status_code == commercial.status_code == 200
    data = delivery.json()
    assert data["delivery_view"] is True and data["id"] == no
    assert data["request_no"] and data["ship_to_name"] and data["sent_at"]
    assert data["rfq_no"] is None and data["can_receive"] is True
    (line,) = data["lines"]
    assert (line["qty"], line["received_qty"], line["still_due"]) == ("10", "0", "10")
    assert set(line) == {
        "line_no",
        "item_code",
        "name",
        "uom",
        "qty",
        "received_qty",
        "passed_qty",
        "still_due",
        "due",
        "days_late",
        "past_due",
        "status",
        "open",
        "service",
    }
    assert {
        "amount",
        "total",
        "taxable",
        "cgst",
        "sgst",
        "igst",
        "charges",
        "approval",
        "budget",
        "terms",
        "payment_terms",
        "delivery_terms",
        "contract_code",
        "supplier_recommendations",
        "invoice_progress",
        "service_confirmation",
    }.isdisjoint(data)
    full_order = commercial.json()
    assert full_order["lines"][0]["unit_price"] and full_order["total"]
    assert full_order["record"]["sent_at"] and "settlement" in full_order["invoice_progress"]
    assert "service_confirmation" in full_order and "delivery_view" not in full_order
    for path in ("pdf", "versions", "versions/compare?from=1&to=2", "versions/1/pdf", "controls", "supplier-answer"):
        blocked = client.get(f"{url}/{path}", headers=store)
        assert blocked.status_code == 403 and blocked.json()["permission"] == "price.view"


def test_quality_and_planning_read_the_delivery_order_without_a_receive_action(shop: Session, outbox: Outbox) -> None:
    # Given a sent order and operations users with no purchasing or receiving authority.
    no, _, _ = sent_order(shop, outbox)
    slug = shop.info["slug"]
    for role in ("Quality", "Planner"):
        uid = users.create_user(slug, f"delivery-{role.lower()}@test.example", "correct horse battery", role, role)

        # When each user opens the order by its document number.
        response = client.get(f"/api/purchase-orders/{no}", headers=_headers(slug, uid, role))

        # Then delivery facts are visible and the receipt action is unavailable.
        assert response.status_code == 200
        assert response.json()["delivery_view"] is True
        assert response.json()["can_receive"] is False
