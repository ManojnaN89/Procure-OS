"""The same record shows different activity and a useful hand-off to each role."""

from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_autopilot_visibility import _login
from test_material_requests import Apex, apex  # noqa: F401 - fixture
from test_material_requests import isolated_company as company  # noqa: F401 - fixture
from test_plan_tracker import _id, _plan
from test_sourcing import _request, db  # noqa: F401 - fixture

from p2p.main import app
from p2p.orders.confirmation import supplier_actor
from p2p.platform import audit, routing, tenants
from p2p.platform.sod import user
from p2p.requests import stock_check

client = TestClient(app)


def test_planning_sees_the_handoff_and_the_buyer_sees_the_actors(apex: Apex) -> None:  # noqa: F811
    plan = _plan(apex)
    check = plan["check_no"]
    store = apex.uid("store")
    buyer = apex.uid("buyer")
    (request,) = stock_check.confirm(apex.db, user(store), _id(apex, check), tenant=apex.slug)["requests"]
    apex.db.execute(text("update request set status = 'approved' where no = :r"), {"r": request})
    apex.db.execute(
        text("""
        insert into rfq (no, request_no, due_date, status, delivery_location)
        select 'RFQ-ACTIVITY', no, '2026-12-07', 'awarded', ship_to_location from request where no = :r
        """),
        {"r": request},
    )
    apex.db.execute(
        text("""
        insert into po (no, supplier_code, ship_to_location, request_no, rfq_no, status)
        select 'PO-ACTIVITY', 'SUP-001', ship_to_location, no, 'RFQ-ACTIVITY', 'acknowledged'
        from request where no = :r
        """),
        {"r": request},
    )
    audit.record(apex.db, audit.SYSTEM, "request.approved", "request", request)
    audit.record(
        apex.db,
        user(buyer),
        "rfq.send",
        "rfq",
        "RFQ-ACTIVITY",
        after={"to": "private@supplier.example"},
    )
    audit.record(apex.db, user(buyer), "rfq.award", "rfq", "RFQ-ACTIVITY")
    audit.record(
        apex.db,
        supplier_actor("SUP-001"),
        "po.supplier_answer",
        "po",
        "PO-ACTIVITY",
        after={"status": "accepted"},
    )
    apex.db.commit()

    # A caller cannot acquire a different role's view by changing a query parameter.
    planner = client.get(
        f"/api/activity/check/{check}",
        params={"view": "buyer"},
        headers=apex.headers("planner", "Planner"),
    )
    assert planner.status_code == 200, planner.text
    assert planner.json()["current"] == [
        {
            "id": "PO-ACTIVITY",
            "who": "Purchasing",
            "action": "Wait for delivery",
            "href": None,
        }
    ]
    assert "RFQ-ACTIVITY" not in planner.text and "Recorded a supplier quote" not in planner.text
    # Operations is planner, store and requester in one person, so the check it confirmed is in its own activity
    assert any(event["id"] == check for event in planner.json()["events"])

    purchasing = client.get(f"/api/activity/request/{request}", headers=apex.headers("buyer", "Buyer"))
    assert purchasing.status_code == 200, purchasing.text
    events = {event["action"]: event for event in purchasing.json()["events"]}
    assert (
        events["Confirmed the stock check"]["who"] == "Rahul Deshmukh"
    )  # Operations confirms the check (planner and store in one person)
    assert events["Approved the purchase request"]["who"] == "System"
    assert events["Sent the quotation request"]["mine"] is True
    assert events["Awarded the quotation request"]["mine"] is True
    assert events["Accepted the order"]["who"] == "Deccan Castings Pvt Ltd"
    assert "private@supplier.example" not in purchasing.text

    rfq_activity = client.get("/api/activity/rfq/RFQ-ACTIVITY", headers=apex.headers("buyer", "Buyer"))
    assert rfq_activity.status_code == 200, rfq_activity.text
    assert any(
        entry["action"] == "Sent the quotation request" and entry["href"] == "#/rfqs/RFQ-ACTIVITY"
        for entry in rfq_activity.json()["events"]
    )

    assert client.get("/api/activity/po/PO-ACTIVITY").status_code == 401
    # Operations (planner, store, requester in one person) follows its orders; every role of Apex reads them now
    assert client.get("/api/activity/po/PO-ACTIVITY", headers=apex.headers("planner", "Planner")).status_code == 200


def test_same_request_number_has_its_own_activity_in_each_tenant(db: Session) -> None:  # noqa: F811
    no = "PR-ACTIVITY-SHARED"
    _request(db, no, [])
    _, headers = _login(db.info["slug"], "First Buyer", "Buyer")
    audit.record(db, audit.SYSTEM, "request.approved", "request", no)
    db.commit()
    other = "act" + uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    try:
        _, other_headers = _login(other, "Second Buyer", "Buyer")
        with Session(routing.engine_for(other)) as second:
            second.execute(text("insert into location (code, name) values ('WH-BLR', 'Second store')"))
            _request(second, no, [], status="cancelled")
            audit.record(second, audit.SYSTEM, "request.cancel", "request", no)
            second.commit()
        mine = client.get(f"/api/activity/request/{no}", headers=headers)
        theirs = client.get(f"/api/activity/request/{no}", headers=other_headers)
        assert mine.status_code == theirs.status_code == 200
        assert [event["action"] for event in mine.json()["events"]] == ["Approved the purchase request"]
        assert [event["action"] for event in theirs.json()["events"]] == ["Cancelled the purchase request"]
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(other)
