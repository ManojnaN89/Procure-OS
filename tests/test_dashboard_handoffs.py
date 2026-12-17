"""The dashboard and receiving panels use the business calendar and the API's handoff."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import shop  # noqa: F401 - fixture
from test_receiving import _receive, _sent, client, store  # noqa: F401 - fixture
from test_sourcing import _headers, db, outbox  # noqa: F401 - fixtures
from test_workspace import _people, _roles

from p2p.platform import ui_api
from p2p.receiving import goods


def test_waiting_ages_begin_at_submission_and_follow_the_delivery_calendar(
    store: Session,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    requester = _roles(store)["Requester"]
    person = _people(store)["Requester"]
    store.execute(text("update location set working_days = 'Mon-Fri' where code = 'WH-BLR'"))
    store.execute(
        text("""
            insert into request (no, requester, ship_to_location, type, channel, status, created_at, submitted_at)
            values ('R-DASH-DRAFT', :person, 'WH-BLR', 'goods', 'planning', 'draft', '2026-11-01', null),
                ('R-DASH-FRIDAY', :person, 'WH-BLR', 'goods', 'planning', 'submitted', '2026-11-01', '2026-11-06T09:00:00+05:30'),
                ('R-DASH-APPROVED', :person, 'WH-BLR', 'goods', 'planning', 'approved', '2026-11-01', '2026-11-06T09:00:00+05:30'),
                ('R-DASH-TODAY', :person, 'WH-BLR', 'goods', 'planning', 'submitted', '2026-11-01', '2026-11-09T00:30:00+05:30')
        """),
        {"person": person},
    )
    store.commit()

    monkeypatch.setattr(ui_api, "business_today", lambda: date(2026, 11, 9))
    response = client.get("/api/requisitions?mine=true", headers=_headers(store.info["slug"], requester, "Requester"))
    assert response.status_code == 200, response.text
    ages = {row["id"]: row["waiting_working_days"] for row in response.json()}
    assert ages == {"R-DASH-DRAFT": None, "R-DASH-FRIDAY": 1, "R-DASH-APPROVED": 1, "R-DASH-TODAY": 0}


@pytest.mark.usefixtures("outbox")
def test_store_activity_names_the_receiving_person_and_the_buyer_for_existing_excess(store: Session) -> None:  # noqa: F811
    po, logins = _sent(store)
    headers = _headers(store.info["slug"], logins["store"], "Store")
    waiting = client.get("/api/receiving/waiting", headers=headers)
    assert waiting.status_code == 200, waiting.text
    order = next(row for row in waiting.json() if row["id"] == po)
    assert order["next_step"] == "Receive goods"
    assert order["lines"][0]["tolerance_pct"] == "5"
    activity = client.get(f"/api/activity/po/{po}?view=storekeeper", headers=headers)
    assert activity.status_code == 200, activity.text
    assert [(step["who"], step["action"]) for step in activity.json()["current"]] == [("Store Gita", "Receive goods")]

    receipt = _receive(store, po, "10", user=logins["store"]).no
    # A receipt recorded before the current limit took force may still have excess for the buyer to review.
    store.execute(text("insert into org_user (code, name) values ('W2-BUYER', 'Meera Das')"))
    store.execute(text("update po set buyer = 'W2-BUYER' where no = :po"), {"po": po})
    store.execute(
        text("update gr_line set qty_received = 11, qty_accepted = 11, qty_excess = 1 where gr_no = :n"), {"n": receipt}
    )
    goods.open_excess(store, receipt, 1, Decimal(1), "NOS", None)
    store.commit()

    document = client.get(f"/api/receipts/{receipt}", headers=headers)
    activity = client.get(f"/api/activity/goods_receipt/{receipt}?view=storekeeper", headers=headers)
    assert document.status_code == activity.status_code == 200
    assert (document.json()["next_owner"], document.json()["next_step"]) == ("Meera Das", "Review the excess goods")
    assert [(step["who"], step["action"]) for step in activity.json()["current"]] == [
        ("Meera Das", "Review the excess goods")
    ]
