"""Read-side scenarios for the requests, buying and planning canvases."""

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_material_requests import MO1, Apex, _orders, apex, company  # noqa: F401 - fixtures
from test_orders import _ordered, _quote, _sent_rfq, shop  # noqa: F401 - fixture
from test_shortages import _confirmed
from test_sourcing import Outbox, _sender, db, outbox  # noqa: F401 - fixtures

from p2p.formulas.calendar import business_now, business_today
from p2p.main import app
from p2p.platform.sod import user
from p2p.platform.tokens import create_access_token
from p2p.requests import estimates, material

client = TestClient(app)


def _buyer(shop: Session) -> dict[str, str]:
    token = create_access_token(_sender(shop), shop.info["slug"], "Buyer")
    return {"Authorization": f"Bearer {token}"}


def test_the_form_previews_the_scoped_estimate_without_creating_a_request(apex: Apex) -> None:
    # Given an item with a known tax rate and the request service's price basis
    apex.db.execute(text("update item set gst_rate_before = 18, gst_rate_after = 18 where code = 'RM-01'"))
    apex.db.commit()
    standard = apex.db.execute(text("select standard_price from item where code = 'RM-01'")).scalar_one()
    price = estimates.for_item(apex.db, "RM-01", "NOS", Decimal(5), business_today(), standard, "PLT-CKN")
    assert price is not None

    # When a requester previews five items from their plant
    response = client.get(
        "/api/requisition-form/estimate",
        params={"location": "PLT-CKN", "lines": "RM-01:5"},
        headers=apex.headers("production", "Requester"),
    )

    # Then the price has the service's recorded basis, GST is exact and no requisition was written
    assert response.status_code == 200, response.text
    data = response.json()
    (line,) = data["lines"]
    assert line["basis"] == price.source
    assert Decimal(line["value"]) == 5 * price.price
    assert Decimal(data["gst"]) == (Decimal(line["value"]) * Decimal("0.18")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    assert Decimal(data["total"]) == Decimal(line["value"]) + Decimal(data["gst"])
    assert apex.db.execute(text("select count(*) from request")).scalar_one() == 0
    assert (
        client.get(
            "/api/requisition-form/estimate",
            params={"location": "PLT-CKN", "lines": "RM-01:5"},
            headers=apex.headers("quality", "Quality"),
        ).status_code
        == 403
    )


def test_the_request_register_shows_each_stored_buying_route_and_first_quantity(shop: Session, outbox: Outbox) -> None:
    # Given an approved request sourced partly by contract and partly by quotation
    request, rfq = _sent_rfq(shop, outbox)

    # When the buyer opens the request register
    reply = client.get("/api/requisitions", headers=_buyer(shop))

    # Then the first item's unit and the two independent routes are returned
    assert reply.status_code == 200, reply.text
    row = next(row for row in reply.json() if row["id"] == request)
    assert Decimal(row["first_quantity"]) == 10 and row["first_uom"] == "NOS"
    assert any(route["route"] == "contract" and route["supplier"] == "Alpha Traders" for route in row["buying_routes"])
    assert any(
        route["route"] == "rfq" and route["rfq"] == rfq and route["quotes"] > 0 for route in row["buying_routes"]
    )


def test_the_rfq_register_distinguishes_a_quote_from_an_opened_invitation(shop: Session, outbox: Outbox) -> None:
    # Given one quote and a different supplier who has only viewed the invitation
    _, rfq = _sent_rfq(shop, outbox)
    _quote(shop, rfq, "S1", "200")
    viewed = shop.execute(
        text(
            "update rfq_supplier set viewed_at = now() where rfq_no = :r and supplier_code = "
            "(select min(supplier_code) from rfq_supplier where rfq_no = :r and supplier_code <> 'S1') "
            "returning supplier_code"
        ),
        {"r": rfq},
    ).scalar_one()
    viewed_name = shop.execute(text("select legal_name from supplier where code = :c"), {"c": viewed}).scalar_one()
    shop.commit()

    # When the buyer reads RFQs
    reply = client.get("/api/rfqs", headers=_buyer(shop))

    # Then the reply does not treat opening an invitation as a quote
    assert reply.status_code == 200, reply.text
    row = next(row for row in reply.json() if row["id"] == rfq)
    assert row["quote_count"] == 1
    assert {"supplier": "Alpha Traders", "state": "Quoted"} in row["replies"]
    assert {"supplier": viewed_name, "state": "Viewed"} in row["replies"]
    assert row["counter_offer_pending"] is False


def test_monthly_rfq_activity_counts_each_invited_supplier_once(shop: Session, outbox: Outbox) -> None:
    # Given a sent RFQ and two versions of the same supplier's quote
    _, rfq = _sent_rfq(shop, outbox)
    _quote(shop, rfq, "S1", "200")
    _quote(shop, rfq, "S1", "190")
    shop.execute(
        text("update rfq set sent_at = cast(:on as date)::timestamp at time zone 'Asia/Kolkata' where no = :n"),
        {"on": business_today(), "n": rfq},
    )
    invited = shop.execute(
        text("select count(*) from rfq_supplier where rfq_no = :n and invited_at is not null"), {"n": rfq}
    ).scalar_one()
    shop.commit()

    # When the buyer reads this month's activity
    reply = client.get("/api/rfqs/activity-summary", headers=_buyer(shop))

    # Then quote revisions do not inflate the reply rate and unrecorded savings are absent
    assert reply.status_code == 200, reply.text
    assert reply.json() == {
        "sent": 1,
        "invited": invited,
        "answered": 1,
        "reply_pct": round(Decimal(100) / invited),
        "days_to_award": None,
        "negotiation_saving": None,
    }


def test_the_order_register_and_record_show_receipts_independently_of_the_supplier_answer(
    shop: Session, outbox: Outbox
) -> None:
    # Given an order with an accepted version and a partly received line
    _, _, result = _ordered(shop, outbox)
    (no,) = result.pos
    shop.execute(
        text(
            "update po set status = 'part_received', sent_at = now(), "
            "acknowledged_version = version, acknowledged_at = now() where no = :p"
        ),
        {"p": no},
    )
    shop.execute(text("update po_line set received_qty = 2 where po_no = :p and line_no = 1"), {"p": no})
    shop.execute(text("update item set hsn_sac = '8482' where code = 'A'"))
    shop.commit()

    # When the buyer reads both representations
    register = client.get("/api/purchase-orders", headers=_buyer(shop))
    detail = client.get(f"/api/purchase-orders/{no}", headers=_buyer(shop))

    # Then one version's answer and the actual receipt remain separate
    assert register.status_code == detail.status_code == 200
    row = next(row for row in register.json() if row["id"] == no)
    assert row["answer"]["accepted"] is True
    assert row["delivery"]["part_received"] is True and row["delivery"]["received_lines"] == 0
    assert row["first_item"]["name"] == "Bearing"
    # "N short" comes from the server: a quantity for a one-line order, a line count when there are several
    delivery = row["delivery"]
    assert delivery["short_lines"] == delivery["active_lines"] - delivery["received_lines"]
    assert (delivery["short"] is None) == (delivery["active_lines"] != 1)
    line = next(line for line in detail.json()["lines"] if line["item_code"] == "A")
    assert line["hsn_sac"] == "8482" and Decimal(line["received_qty"]) == 2


def test_the_order_register_only_offers_undo_for_an_open_autopilot_release(shop: Session, outbox: Outbox) -> None:
    # Given a version still in the internal undo window
    _, _, result = _ordered(shop, outbox)
    (no,) = result.pos
    now = business_now()
    shop.execute(
        text(
            "insert into autopilot_po_release (po_no, version, case_keys, basis, policy_revision, drafted_at, available_at, state) "
            "select no, version, array['test:unreleased'], '{}', 1, :now, :until, 'held' from po where no = :n"
        ),
        {"n": no, "now": now, "until": now + timedelta(hours=1)},
    )
    shop.commit()
    headers = _buyer(shop)

    # When the buyer loads the register before and after that record's cutoff
    before = client.get("/api/purchase-orders", headers=headers)
    shop.execute(
        text("update autopilot_po_release set available_at = :past where po_no = :n"),
        {"n": no, "past": now - timedelta(seconds=1)},
    )
    shop.commit()
    after = client.get("/api/purchase-orders", headers=headers)

    # Then the same version remains visible and Undo disappears after cutoff
    assert before.status_code == after.status_code == 200
    open_release = next(row for row in before.json() if row["id"] == no)["autopilot_release"]
    closed_release = next(row for row in after.json() if row["id"] == no)["autopilot_release"]
    assert open_release["version"] == closed_release["version"] == 1
    assert open_release["can_undo"] is True and closed_release["can_undo"] is False


def test_checks_and_material_requests_show_the_production_product_and_quantity(apex: Apex) -> None:
    # Given an ERP production order whose check is waiting
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    material.store_check(apex.db, user(apex.uid("store")), tenant=apex.slug)
    headers = apex.headers("store", "Store")

    # When Stores reads the register and material requests
    checks = client.get("/api/store-checks", headers=headers)
    materials = client.get("/api/material-requests", headers=headers)

    # Then both views use the same named product and production order quantity
    assert checks.status_code == materials.status_code == 200
    check = next(row for row in checks.json() if row["order_no"] == "MO-1")
    row = next(row for row in materials.json()["requests"] if row["no"] == check["mr_no"])
    assert check["product_name"] == row["product_name"]
    assert Decimal(check["product_qty"]) == Decimal(row["product_qty"]) == 50
    assert row["store_check_no"] == check["no"]


def test_plan_readiness_counts_issued_or_reserved_requirements_and_shortages_keep_their_due_date(apex: Apex) -> None:
    # Given five components, one fully covered when the store confirms the check
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    _confirmed(apex)
    headers = apex.headers("store", "Store")

    # When the plan and shortages are read
    plan = client.get("/api/demand/plan-readiness", headers=headers)
    shortages = client.get("/api/shortages", headers=headers)

    # Then readiness is one in five and days left is tied to the business date
    assert plan.status_code == shortages.status_code == 200
    row = next(row for row in plan.json()["rows"] if row["plan_no"] == "MO-1")
    assert (row["ready"], row["items"], row["readiness_pct"]) == (1, 5, 20)
    item = next(row for row in shortages.json() if row["order_no"] == "MO-1" and row["item_code"] == "RM-06")
    assert item["days_left"] == (date.fromisoformat(item["need_by"]) - business_today()).days
    assert item["covered"] is False and item["late_orders"] == []
    assert client.get("/api/demand/plan-readiness", headers=apex.headers("quality", "Quality")).status_code == 403
