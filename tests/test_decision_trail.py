"""Stored explanations and record scope for the decision trail."""

from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_autopilot_policy import NOW
from test_autopilot_visibility import _login
from test_sourcing import _request
from test_sourcing import db as db

from p2p.agents import autonomy
from p2p.agents.autopilot_policy import business_date
from p2p.main import app
from p2p.platform import activity_api, audit, notifications, proposals, routing, tenants

client = TestClient(app)
TRAIL = "/api/activity/decision-trail"


def test_the_assignee_sees_the_stored_reason_for_the_handoff(db: Session) -> None:
    # Given a rule decision, a later hand-off with an exact amount, and a legacy outcome with no reason
    no = "REQ-DECISION-1"
    _request(db, no, [])
    slug = db.info["slug"]
    buyer, headers = _login(slug, "Trail Buyer", "Buyer")
    _, colleague = _login(slug, "Other Buyer", "Buyer")
    audit.record(
        db,
        audit.SYSTEM,
        "request.auto_approve",
        "request",
        no,
        after={"supplier_email": "private@example.invalid"},
        reason="The request was within the automatic limit.",
        rule_version="REQ-A v2",
    )
    db.execute(
        text("""
            insert into autopilot_log
              (case_key, action, attempt_key, subject_type, subject_ref, subject_version, location_code,
               occurred_at, business_date, actor, policy_revision, related_rule_versions, decision, checks,
               reason_code, reason_text, assignee_id, next_action, evidence, phase)
            values ('request:' || :no, 'request.approve', 'amount-stop', 'request', :no, '1', 'WH-BLR',
                    :at, :day, 'service:autopilot', 3, '[]', 'stop',
                    '[{"code":"over_limit_request","status":"fail","detail":"Value needs review",
                       "evidence":{"taxable":"145000.50","limit":"50000.00"}}]',
                    'over_limit_request', 'The taxable value is over the limit', :buyer,
                    '{"label":"Review purchase request"}', '{}', 'decision')
        """),
        {"no": no, "at": NOW + timedelta(minutes=1), "day": business_date(NOW), "buyer": buyer},
    )
    autonomy.record_outcome(db, "request.approve", auto=True, ref=no)
    db.commit()

    # When the assignee and a colleague read the same record
    mine = client.get(f"{TRAIL}/request/{no}", headers=headers)
    other = client.get(f"{TRAIL}/request/{no}", headers=colleague)
    assert mine.status_code == other.status_code == 200
    steps = mine.json()["steps"]
    assert [row["at"] for row in steps] == sorted(row["at"] for row in steps)

    # Then they see the same reason, with the hand-off addressed only to its recipient.
    routed = next(row for row in steps if row["source"] == "autopilot")
    assert routed["mine"] is True
    assert routed["who"] == "Trail Buyer"
    assert routed["reason"] == "The taxable value is over the limit"
    assert routed["rule"] == "Autopilot policy v3"
    assert "1,45,000.50" in routed["checked"] and "50,000.00" in routed["checked"]
    assert next(row for row in other.json()["steps"] if row["source"] == "autopilot")["mine"] is False
    assert next(row for row in steps if row["source"] == "audit")["rule"] == "REQ-A v2"
    assert next(row for row in steps if row["source"] == "autonomy")["reason"] == ""
    assert "private@example.invalid" not in mine.text


def test_quote_trail_enforces_the_parent_rfq_read_permission(db: Session) -> None:
    # Given a quote on an RFQ and a requester without quotation access
    _request(db, "REQ-QUOTE-TRAIL", [])
    db.execute(
        text("""
            insert into rfq (no, request_no, due_date, status, delivery_location)
            values ('RFQ-TRAIL', 'REQ-QUOTE-TRAIL', '2026-12-07', 'draft', 'WH-BLR')
        """)
    )
    supplier = db.execute(text("select code from supplier order by code limit 1")).scalar_one()
    db.execute(
        text("""
            insert into quote (no, rfq_no, supplier_code, revision, received_on)
            values ('QUOTE-TRAIL', 'RFQ-TRAIL', :supplier, 1, '2026-12-03')
        """),
        {"supplier": supplier},
    )
    audit.record(db, audit.SYSTEM, "quote.enter", "quote", "QUOTE-TRAIL", reason="The registered sender matched.")
    db.commit()
    _, buyer = _login(db.info["slug"], "Trail Buyer", "Buyer")
    _, requester = _login(db.info["slug"], "Trail Requester", "Requester")

    # When both open the quote trail, then only the RFQ reader can see the evidence.
    path = f"{TRAIL}/quote/QUOTE-TRAIL"
    assert client.get(path).status_code == 401
    assert client.get(path, headers=requester).status_code == 403
    allowed = client.get(path, headers=buyer)
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["steps"][0]["reason"] == "The registered sender matched."


def test_trail_groups_quantities_without_rounding() -> None:
    assert activity_api._quantity(Decimal("-1234567.12340")) == "-12,34,567.1234"


def test_price_variance_reason_reaches_the_named_buyer_in_the_proposal(db: Session) -> None:
    # Given a blocked invoice and a variance proposal naming one buyer
    slug = db.info["slug"]
    buyer, headers = _login(slug, "Variance Buyer", "Buyer")
    _, other = _login(slug, "Different Buyer", "Buyer")
    db.execute(
        text("insert into org_user (code, name, email, active) values ('TRAIL-BUY', 'Variance Buyer', :email, true)"),
        {"email": notifications.email_of(buyer)},
    )
    no = "PI-TRAIL"
    supplier = db.execute(text("select code from supplier order by code limit 1")).scalar_one()
    db.execute(
        text("""
            insert into invoice (no, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy,
                received_on, taxable, total, status, payment_block)
            values (:no, :supplier, 'EXAMPLE-101', 'example-101', '2026-12-03', '2026-27',
                '2026-12-03', 1032, 1032, 'blocked', 'match')
        """),
        {"no": no, "supplier": supplier},
    )
    reason = "Invoice price 3.2% above the order, within the buyer band."
    audit.record(
        db,
        audit.SYSTEM,
        "invoice.variance_band",
        "invoice",
        no,
        after={"band": "buyer", "pct": "3.2"},
        reason=reason,
        rule_version="PV-2 v1",
    )
    pid = proposals.propose(
        db,
        audit.SYSTEM,
        action="invoice.release_block",
        summary="Accept the price variance",
        payload={"invoice": no, "approver": "TRAIL-BUY", "decision": reason, "rule": "PV-2 v1"},
        required_permission="po.create",
    )
    db.commit()
    _, accounts = _login(slug, "Accounts Reader", "AP")

    # When the invoice and the proposal are read, then both use the saved decision.
    record = client.get(f"{TRAIL}/invoice/{no}", headers=accounts)
    assert record.status_code == 200, record.text
    assert record.json()["current"]["who"] == "Variance Buyer"
    assert any(row["reason"] == reason and row["rule"] == "PV-2 v1" for row in record.json()["steps"])
    own = client.get(f"{TRAIL}/proposal/{pid}", headers=headers)
    assert own.status_code == 200, own.text
    assert own.json()["steps"][0]["mine"] is True
    assert own.json()["steps"][0]["reason"] == reason
    assert client.get(f"{TRAIL}/proposal/{pid}", headers=other).status_code == 403


def test_order_version_steps_keep_their_own_evidence(db: Session) -> None:
    # Given an order issued automatically on version 1 and changed on version 2
    no = "PO-TRAIL"
    supplier = db.execute(text("select code from supplier order by code limit 1")).scalar_one()
    db.execute(
        text("""
            insert into po (no, supplier_code, ship_to_location, status, version)
            values (:no, :supplier, 'WH-BLR', 'draft', 2)
        """),
        {"no": no, "supplier": supplier},
    )
    db.execute(
        text("""
            insert into po_version (po_no, version, made_at, made_by, reason, snapshot)
            values (:no, 1, :first, 'service:ordering', 'Contract terms applied', '{"total":"41536.00"}'),
                   (:no, 2, :second, 'user:1', 'Buyer changed the delivery date', '{"total":"41536.00"}')
        """),
        {"no": no, "first": NOW, "second": NOW + timedelta(days=1)},
    )
    audit.record(
        db,
        audit.SYSTEM,
        "po.touchless_check",
        "po",
        no,
        after={"touchless": True, "po_version": 1, "checks": [{"detail": "Contract has enough room"}]},
        reason="Within the automatic limit",
        rule_version="Touchless v2",
    )
    db.commit()
    _, buyer = _login(db.info["slug"], "Version Reader", "Buyer")

    # When the order trail is read, then the original check is tied to version 1.
    result = client.get(f"{TRAIL}/po/{no}", headers=buyer)
    assert result.status_code == 200, result.text
    first, second = ([row for row in result.json()["steps"] if row["version"] == str(v)] for v in (1, 2))
    assert any(row["rule"] == "Touchless v2" and row["checked"] == "Contract has enough room" for row in first)
    assert [row["reason"] for row in second] == ["Buyer changed the delivery date"]


def test_the_trail_isolates_the_same_record_number_in_two_tenants(db: Session) -> None:
    # Given two companies with identical document numbers and different reasons
    no, other = "REQ-TRAIL-SHARED", "trail" + uuid4().hex[:8]
    _request(db, no, [])
    audit.record(db, audit.SYSTEM, "request.auto_approve", "request", no, reason="First company's rule")
    db.commit()
    _, first_headers = _login(db.info["slug"], "First Buyer", "Buyer")
    assert tenants.create_tenant(other, load_reference=False).ok
    try:
        with Session(routing.engine_for(other)) as second:
            second.execute(text("insert into location (code, name) values ('WH-BLR', 'Second store')"))
            _request(second, no, [])
            audit.record(second, audit.SYSTEM, "request.auto_approve", "request", no, reason="Second company's rule")
            second.commit()
        _, second_headers = _login(other, "Second Buyer", "Buyer")

        # When each buyer opens their trail, then only their tenant's reason is returned.
        path = f"{TRAIL}/request/{no}"
        first = client.get(path, headers=first_headers)
        own = client.get(path, headers=second_headers)
        assert first.status_code == own.status_code == 200
        assert [row["reason"] for row in first.json()["steps"]] == ["First company's rule"]
        assert [row["reason"] for row in own.json()["steps"]] == ["Second company's rule"]
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(other)
