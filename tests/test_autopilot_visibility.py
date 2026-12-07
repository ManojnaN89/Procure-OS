"""Autopilot dashboard and record activity as read by the main app."""

from datetime import timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_autopilot_po_release import _draft
from test_autopilot_policy import NOW
from test_orders import shop as shop
from test_sourcing import _request
from test_sourcing import db as db
from test_sourcing import outbox as outbox

from p2p.agents import autopilot
from p2p.agents.autopilot_policy import business_date
from p2p.main import app
from p2p.orders import autopilot_release
from p2p.platform import audit, autopilot_api, routing, sod, tenants, users
from p2p.platform import outbox as delivery
from p2p.platform.tokens import create_access_token

client = TestClient(app)
REQ_NO = "PR-ACTIVITY-1"
DASHBOARD = "/api/autopilot/dashboard"


def _login(slug: str, name: str, role: str) -> tuple[int, dict[str, str]]:
    uid = users.create_user(slug, f"activity-{uuid4().hex[:10]}@x.example", "correct horse battery", name, role)
    return uid, {"Authorization": f"Bearer {create_access_token(uid, slug, role)}"}


def test_a_record_reader_sees_named_actors_and_changes_in_order_across_pages(db: Session) -> None:
    # Given three record events committed together and a fourth on another requisition
    buyer_id, headers = _login(db.info["slug"], "Rina Buyer", "Buyer")
    _request(db, REQ_NO, [])
    _request(db, "PR-ACTIVITY-2", [])
    audit.record(db, sod.user(buyer_id), "request.submit", "request", REQ_NO, after={"status": "submitted"})
    audit.record(
        db,
        autopilot.ACTOR,
        "request.approved",
        "request",
        REQ_NO,
        before={"status": "submitted"},
        after={"status": "approved", "taxable": "125.45", "secret": "hidden"},
    )
    audit.record(db, audit.SYSTEM, "request.source", "request", REQ_NO, after={"status": "sourcing"})
    audit.record(db, audit.SYSTEM, "request.cancel", "request", "PR-ACTIVITY-2")
    db.commit()

    # When a buyer pages through the record history
    path = f"/api/records/request/{REQ_NO}/activity"
    response = client.get(path, headers=headers, params={"limit": 2})
    assert response.status_code == 200, response.text
    first = response.json()
    second = client.get(path, headers=headers, params={"after_id": first["next_after_id"], "limit": 2})
    assert second.status_code == 200, second.text

    # Then only this record's events appear with their actor, timestamp and allowed changes
    events = first["items"] + second.json()["items"]
    assert [(event["action"], event["actor"]) for event in events] == [
        ("request.submit", "Rina Buyer"),
        ("request.approved", "Autopilot"),
        ("request.source", "System"),
    ]
    assert all(event["at"] for event in events)
    assert events[1]["changes"] == [
        {"field": "status", "before": "submitted", "after": "approved"},
        {"field": "taxable", "before": None, "after": "125.45"},
    ]
    assert second.json()["next_after_id"] is None


def test_a_person_without_purchase_order_access_gets_403_for_its_activity(shop: Session, outbox) -> None:
    # Given a held order and a requester who cannot open it
    no = _draft(shop)
    _, headers = _login(shop.info["slug"], "Dev Requester", "Requester")
    assert client.get(f"/api/purchase-orders/{no}", headers=headers).status_code == 403

    # When they request its activity, then the record read is refused
    response = client.get(f"/api/records/po/{no}/activity", headers=headers)
    assert response.status_code == 403
    assert "permission" in response.json()


def test_same_numbered_requisitions_in_two_tenants_have_isolated_activity(db: Session) -> None:
    # Given two tenants with a buyer and a requisition with the same number
    _, headers = _login(db.info["slug"], "First Buyer", "Buyer")
    _request(db, REQ_NO, [])
    audit.record(db, audit.SYSTEM, "request.approved", "request", REQ_NO, after={"status": "approved"})
    db.commit()
    other = "av" + uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    try:
        _, other_headers = _login(other, "Second Buyer", "Buyer")
        with Session(routing.engine_for(other)) as second:
            second.execute(text("insert into location (code, name) values ('WH-BLR', 'Second store')"))
            _request(second, REQ_NO, [])
            audit.record(second, audit.SYSTEM, "request.cancel", "request", REQ_NO, after={"status": "cancelled"})
            second.commit()

        # When both buyers read the matching path, then each sees their own decision only
        path = f"/api/records/request/{REQ_NO}/activity"
        mine = client.get(path, headers=headers)
        theirs = client.get(path, headers=other_headers)
        assert mine.status_code == theirs.status_code == 200
        assert [event["action"] for event in mine.json()["items"]] == ["request.approved"]
        assert [event["action"] for event in theirs.json()["items"]] == ["request.cancel"]
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(other)


def test_a_held_po_moves_to_done_only_after_dispatch(shop: Session, outbox, monkeypatch) -> None:
    # Given an automatic order in the undo window and a buyer who may undo it
    no = _draft(shop)
    slug = shop.info["slug"]
    _, headers = _login(slug, "Release Buyer", "Buyer")
    monkeypatch.setattr(autopilot_api, "business_now", lambda: NOW)
    response = client.get(DASHBOARD, headers=headers)
    assert response.status_code == 200, response.text
    held = response.json()
    assert held["outgoing"]["count"] == 1
    assert held["outgoing"]["items"][0]["subject"]["ref"] == no
    assert held["outgoing"]["items"][0]["can_undo"] is True

    # When it is queued for dispatch, then it has left the undo list and is not yet issued
    due = NOW + timedelta(minutes=120)
    monkeypatch.setattr(autopilot_api, "business_now", lambda: due)
    assert autopilot_release.release_due(shop, slug, no, 1, now=due).state == "releasing"
    queued = client.get(DASHBOARD, headers=headers).json()
    assert queued["outgoing"]["count"] == 0
    assert not any(item["action"] == "po.issue" for item in queued["done"]["items"])

    # When the order is sent, then its recorded pre-GST value and check evidence are visible
    message = shop.execute(
        text("select intent_ref from autopilot_buying_intent where channel = 'mail' and po_no = :no"), {"no": no}
    ).scalar_one()
    shop.rollback()
    assert delivery.deliver(shop, message, slug, now=due) == "sent"
    sent = client.get(DASHBOARD, headers=headers).json()
    issued = next(item for item in sent["done"]["items"] if item["action"] == "po.issue")
    assert issued["subject"]["ref"] == no
    assert issued["value"] == "50000.00"
    activity = client.get(f"/api/records/po/{no}/activity", headers=headers)
    assert activity.status_code == 200, activity.text
    decisions = activity.json()["decisions"]
    issue = next(decision for decision in decisions if decision["action"] == "po.issue")
    limit = next(check for check in issue["checks"] if check["code"] == "over_limit_po")
    assert limit["status"] == "pass"
    assert limit["evidence"] == {"limit": "50000.00", "taxable": "50000.00"}


def test_trial_without_a_recorded_issue_decision_has_no_count(db: Session, monkeypatch) -> None:
    # Given a trial policy and no PO issue decisions
    _, headers = _login(db.info["slug"], "Trial Buyer", "Buyer")
    db.execute(text("update autopilot_policy_version set enabled = true, trial_mode = true where revision = 1"))
    db.commit()
    monkeypatch.setattr(autopilot_api, "business_now", lambda: NOW)

    # When the panel loads, then it identifies trial mode without a guessed count
    response = client.get(DASHBOARD, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["mode"] == "trial"
    assert response.json()["trial_po_count"] is None


def test_an_open_stop_shows_its_named_owner_and_recorded_budget_check(db: Session, monkeypatch) -> None:
    # Given a requisition and a decision log entry holding the exact budget check
    buyer, headers = _login(db.info["slug"], "Anika Buyer", "Buyer")
    _request(db, REQ_NO, [])
    db.execute(
        text("""
            insert into autopilot_log
              (case_key, action, attempt_key, subject_type, subject_ref, subject_version, location_code,
               occurred_at, business_date, actor, policy_revision, related_rule_versions, decision, checks,
               reason_code, reason_text, assignee_id, evidence, phase)
            values ('request:' || :ref, 'request.approve', 'budget-stop', 'request', :ref, '1', 'WH-BLR', :at,
                    :day, 'service:autopilot', 1, '[]', 'stop',
                    '[{"code":"no_budget","status":"fail","detail":"Budget needs review",
                       "evidence":{"budget":{"available":"40000.00","taxable":"40500.50"}}}]',
                    'no_budget', 'Budget needs review', :buyer, '{}', 'decision')
        """),
        {"ref": REQ_NO, "at": NOW, "day": business_date(NOW), "buyer": buyer},
    )
    db.commit()
    monkeypatch.setattr(autopilot_api, "business_now", lambda: NOW)

    # When the buyer opens both the panel and the requisition
    panel = client.get(DASHBOARD, headers=headers)
    record = client.get(f"/api/records/request/{REQ_NO}/activity", headers=headers)
    assert panel.status_code == record.status_code == 200

    # Then the stop has the real owner and the Why panel receives the amounts unchanged.
    stopped = panel.json()["stopped"]
    assert stopped["count"] == 1
    assert stopped["items"][0]["owner"] == "Anika Buyer"
    assert stopped["items"][0]["failed_check"] == "no_budget"
    decision = record.json()["decisions"][0]
    assert decision["owner"] == "Anika Buyer"
    assert decision["checks"][0]["evidence"]["budget"] == {"available": "40000.00", "taxable": "40500.50"}


def test_the_activity_page_lists_an_order_in_the_undo_window_with_its_undo_right(shop: Session, monkeypatch) -> None:
    # Given an automatic order still in its undo window and a buyer who may undo it
    no = _draft(shop)
    _, headers = _login(shop.info["slug"], "Window Buyer", "Buyer")
    monkeypatch.setattr(autopilot_api, "business_now", lambda: NOW)

    # When the buyer opens the activity page
    page = client.get("/api/autopilot/activity", headers=headers)

    # Then the order is listed as going out, with its closing time and the right to undo it
    assert page.status_code == 200, page.text
    (item,) = page.json()["outgoing"]
    assert item["record"]["ref"] == no and item["can_undo"] is True and item["expires_at"]
