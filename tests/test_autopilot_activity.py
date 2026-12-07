"""The Autopilot activity page: what Autopilot did by itself, what it handed to a person, and its checks."""

import json
from datetime import date, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
from pytest import MonkeyPatch
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_autopilot_policy import NOW
from test_sourcing import _request
from test_sourcing import db as db

from p2p.agents import autopilot_activity
from p2p.agents import autopilot_activity_chains as timeline
from p2p.agents.autopilot_policy import business_date
from p2p.invoices import service as invoices
from p2p.main import app
from p2p.platform import autopilot_api, users
from p2p.platform.tokens import create_access_token

client = TestClient(app)
ACTIVITY = "/api/autopilot/activity"


def _row(id_: int, action: str, decision: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": id_,
        "case_key": extra.pop("case_key", f"case:{id_}"),
        "action": action,
        "decision": decision,
        "phase": "decision",
        "attempt_key": f"attempt:{id_}",
        "subject_type": "po",
        "subject_ref": f"PO-{id_}",
        "subject_version": "1",
        "occurred_at": NOW + timedelta(minutes=id_),
        "evidence": {},
        "reason_code": "allowed",
        "reason_text": "The applicable Autopilot checks passed",
        "checks": [],
        "policy_revision": 3,
        **extra,
    }


def test_each_log_row_lands_in_its_group() -> None:
    # Given a day of Autopilot rows: finished steps, a stop, and steps that only checked
    log = [
        _row(1, "request.approve", "allow", subject_type="request", subject_ref="PR-1"),
        _row(2, "request.approve", "allow", subject_type="request", subject_ref="PR-2"),  # allowed, not approved
        _row(3, "po.issue", "allow", subject_ref="PO-9"),
        _row(
            4,
            "po.issue",
            "allow",
            subject_ref="PO-9",
            phase="sent",
            attempt_key="phase:3:sent",
        ),
        _row(5, "po.send", "allow", subject_ref="PO-9"),
        _row(
            13,
            "po.send",
            "allow",
            subject_ref="PO-9",
            phase="sent",
            attempt_key="phase:5:sent",
        ),
        _row(6, "supplier.remind", "allow"),
        _row(
            7,
            "rfq.send",
            "stop",
            subject_type="rfq",
            subject_ref="RFQ-1",
            reason_code="too_few_suppliers",
        ),
        _row(
            8,
            "rfq.send",
            "stop",
            subject_type="rfq",
            subject_ref="RFQ-1",
            reason_code="too_few_suppliers",
        ),
        _row(9, "po.issue", "trial", evidence={"would_outcome": "allow"}),
        _row(10, "source.route", "allow"),
        _row(11, "po.issue", "allow", subject_ref="PO-11"),  # in the undo window: not sent yet
        _row(
            12,
            "po.issue",
            "allow",
            subject_ref="PO-11",
            phase="queued",
            attempt_key="phase:11:queued",
        ),
    ]

    # When they are grouped, with the audit log showing only PR-1 approved by Autopilot
    grouped = autopilot_activity.group(log, {("request.approve", "PR-1")})

    # Then done holds the approval, the order once (issued, then sent) and the reminder, newest first
    assert [(row["action"], row["subject_ref"]) for row in grouped["done"]] == [
        ("supplier.remind", "PO-6"),
        ("po.issue", "PO-9"),
        ("request.approve", "PR-1"),
    ]
    assert grouped["done"][1]["done_at"] == NOW + timedelta(minutes=4)
    # And the two stops on one RFQ are one handover, since its first stop
    assert len(grouped["handed"]) == 1
    assert grouped["handed"][0]["first_at"] == NOW + timedelta(minutes=7)
    assert grouped["handed"][0]["resolved"] is False
    # And the rest are checks only: an approval no audit row confirms, a trial, a route choice, an order not yet sent
    assert sorted((row["action"], row["subject_ref"]) for row in grouped["checks"]) == [
        ("po.issue", "PO-11"),
        ("po.issue", "PO-9"),
        ("request.approve", "PR-2"),
        ("source.route", "PO-10"),
    ]


def test_a_stop_cleared_later_by_autopilot_is_closed() -> None:
    # Given a stop and, later, an allowed decision on the same step and record
    log = [
        _row(1, "supplier.change", "stop", reason_code="price_jump"),
        _row(2, "supplier.change", "allow", subject_ref="PO-1"),
    ]

    # When grouped, then the handover is resolved and the change counts as done
    grouped = autopilot_activity.group(log, set())
    assert grouped["handed"][0]["resolved"] is True
    assert [row["id"] for row in grouped["done"]] == [2]


def test_chains_follow_the_trigger_through_its_own_records(db: Session, monkeypatch: MonkeyPatch) -> None:
    # Given yesterday's request approval, MRP release, and award of a standalone RFQ.
    slug = db.info["slug"]
    admin = users.create_user(slug, "activity-admin@x.example", "correct horse battery", "Admin", "Admin")
    for ref in ("REQ-1", "REQ-2", "REQ-UNRELATED"):
        _request(db, ref, [])
    db.execute(text("insert into mrp_run (no, parameters) values ('MRP-1', jsonb_build_object('location', 'WH-BLR'))"))
    db.execute(
        text("""
        insert into material_request (no, order_no, location_code, need_by, source_kind)
        values ('MR-1', 'MRP-1', 'WH-BLR', :day, 'mrp')
    """),
        {"day": business_date(NOW)},
    )
    db.execute(text("update request set source_ref = 'MR-1' where no = 'REQ-2'"))
    db.execute(
        text("""
        insert into rfq (no, request_no, due_date, delivery_location)
        values ('RFQ-1', 'REQ-1', :day, 'WH-BLR'), ('RFQ-2', null, :day, 'WH-BLR')
    """),
        {"day": business_date(NOW)},
    )
    db.execute(
        text("""
        insert into po (no, request_no, supplier_code, ship_to_location)
        select 'PO-1', 'REQ-1', code, 'WH-BLR' from supplier order by code limit 1
    """)
    )
    db.execute(
        text("""
        insert into po (no, rfq_no, supplier_code, ship_to_location)
        select 'PO-2', 'RFQ-2', code, 'WH-BLR' from supplier order by code limit 1
    """)
    )
    for action, kind, ref, minute, actor in [
        ("request.create", "request", "REQ-1", 0, "user"),
        ("request.approved", "request", "REQ-1", 1, "user"),
        ("sourcing.decide", "request", "REQ-1", 2, "service"),
        ("rfq.send", "rfq", "RFQ-1", 3, "service"),
        ("rfq.award", "rfq", "RFQ-2", 3, "user"),
        ("mrp.release", "mrp_run", "MRP-1", 1, "service"),
        ("request.create", "request", "REQ-2", 2, "service"),
        ("request.create", "request", "REQ-UNRELATED", 3, "service"),
    ]:
        db.execute(
            text("""
            insert into audit_event (action, entity, entity_id, at, actor_type, actor_id, after)
            values (:action, :kind, :ref, :at, :actor, 'demo', cast(:after as jsonb))
        """),
            {
                "action": action,
                "kind": kind,
                "ref": ref,
                "at": NOW + timedelta(minutes=minute),
                "actor": actor,
                "after": json.dumps({"material_requests": ["MR-1"]} if kind == "mrp_run" else {}),
            },
        )
    _log(
        db,
        "po.issue",
        "stop",
        "PO-1",
        NOW + timedelta(minutes=4),
        code="over_limit_po",
        checks=[{"code": "over_limit_po", "status": "fail", "evidence": {"limit": "50000.00", "taxable": "50001.00"}}],
    )
    _log(db, "po.issue", "stop", "PO-2", NOW + timedelta(minutes=5), code="over_limit_po")
    db.commit()
    monkeypatch.setattr(autopilot_api, "business_now", lambda: NOW + timedelta(days=1))
    headers = {"Authorization": f"Bearer {create_access_token(admin, slug, 'Admin')}"}

    # When the week is read, then each chain names its own trigger and holds its related documents.
    response = client.get(ACTIVITY, headers=headers, params={"period": "week", "plant": "WH-BLR"})
    assert response.status_code == 200, response.text
    chains = response.json()["chains"]
    by_ref = {chain["trigger"]["ref"]: chain["stations"] for chain in chains}
    assert {
        chain["trigger"]["ref"]: (chain["trigger"]["label"], datetime.fromisoformat(chain["trigger"]["at"]))
        for chain in chains
    } == {
        "REQ-1": ("Request approved", NOW + timedelta(minutes=1)),
        "MRP-1": ("MRP released", NOW + timedelta(minutes=1)),
        "RFQ-2": ("Quotes awarded", NOW + timedelta(minutes=3)),
    }
    assert [(step["label"], step["record"]["ref"], step["state"]) for step in by_ref["REQ-1"]] == [
        ("Request approved", "REQ-1", "person"),
        ("Route chosen", "REQ-1", "automatic"),
        ("RFQ sent", "RFQ-1", "automatic"),
        ("Issue order", "PO-1", "waiting"),
    ]
    assert [step["record"]["ref"] for step in by_ref["MRP-1"]] == ["MRP-1", "REQ-2"]
    assert [(step["record"]["ref"], step["state"]) for step in by_ref["RFQ-2"]] == [
        ("RFQ-2", "person"),
        ("PO-2", "waiting"),
    ]
    records = {row["record"]["ref"]: row for row in response.json()["records"]}
    assert set(records) == {"PO-1", "PO-2"}
    assert records["PO-1"]["person_action"] == "Approve PO"
    assert [step["label"] for step in records["PO-1"]["trail"]] == [
        "Request drafted",
        "Request approved",
        "Route chosen",
        "Issue order",
    ]
    assert "Above the Autopilot limit" in records["PO-1"]["trail"][-1]["reason"]
    assert [step["label"] for step in records["PO-2"]["trail"]] == ["Quotes awarded", "Issue order"]
    assert client.get(ACTIVITY, headers=headers, params={"period": "today", "plant": "WH-BLR"}).json()["chains"] == []


def test_reasons_are_words_from_the_recorded_checks() -> None:
    # Given an order sent at a contract price within the limit, and a request stopped above the limit
    limit = {"code": "over_limit_po", "status": "pass", "evidence": {"limit": "50000.00", "taxable": "48000.00"}}
    route = {"code": "unclear_rule", "status": "pass", "evidence": {"buying_route": ["contract"]}}
    sent = _row(1, "po.issue", "allow", checks=[limit, route])
    over = {"code": "over_limit_request", "status": "fail", "evidence": {"limit": "50000.00", "taxable": "50000.01"}}
    stopped = _row(2, "request.approve", "stop", reason_code="over_limit_request", checks=[over])

    # When they are put in words, then the reason names the route and the limit, never a code
    assert autopilot_activity._done_reason(sent) == "Contract price, within ₹ 50,000.00"
    assert autopilot_activity._stop_reason(stopped) == "Above the Autopilot limit of ₹ 50,000.00"


def test_the_period_starts_today_on_monday_or_on_the_first() -> None:
    wednesday = date(2026, 12, 2)
    assert autopilot_activity.period_range("today", wednesday) == (wednesday, wednesday)
    assert autopilot_activity.period_range("week", wednesday) == (
        date(2026, 11, 30),
        wednesday,
    )
    assert autopilot_activity.period_range("month", wednesday) == (
        date(2026, 12, 1),
        wednesday,
    )
    monday, first = date(2026, 11, 30), date(2026, 12, 1)
    assert autopilot_activity.period_range("week", monday) == (monday, monday)
    assert autopilot_activity.period_range("month", first) == (first, first)


def test_one_record_keeps_its_latest_action_and_a_separate_live_handoff(monkeypatch: MonkeyPatch) -> None:
    # Given an order with two automated reminders and an open review
    db = Session()
    order = {"kind": "po", "ref": "PO-1", "version": "1"}
    handoff = {
        "record": order,
        "action": "po.issue",
        "what": "Issue the PO",
        "at": NOW,
        "value": "115.01",
        "state": "open",
        "owner": "Asha Buyer",
        "passed": [],
    }
    reminded = {
        "record": order,
        "action": "supplier.remind",
        "what": "Supplier reminded",
        "at": NOW + timedelta(minutes=2),
        "value": None,
        "passed": ["Supplier active"],
    }
    monkeypatch.setattr(
        timeline,
        "facts",
        lambda *_: {
            ("po", "PO-1"): {
                "status": "sent",
                "title": "Seal",
                "accepted_at": None,
                "due": date(2026, 12, 31),
                "version": 1,
                "amount": "100.00",
                "release_state": None,
            },
        },
    )

    # When the activity register is built, then the latest action is shown once alongside the current status
    records = autopilot_activity._records(db, [reminded, reminded], [handoff], {}, business_date(NOW))
    assert len(records) == 1
    row = records[0]
    assert row["what"] == "Supplier reminded"
    assert row["title"] == "Seal"
    assert row["value"] == "115.01"
    assert row["person_action"] == "Approve PO" and row["owner"] == "Asha Buyer"
    assert row["status"] == "Sent, awaiting answer"
    assert [step["progress"] for step in row["trail"]] == ["next", "next"]
    assert row["checks_passed"] == ["Supplier active"]


def test_quote_progress_and_late_delivery_use_the_business_date() -> None:
    # Given a partially answered RFQ and an accepted order with a due date
    due = date(2026, 12, 3)
    rfq = {"status": "sent", "asked": 3, "quotes": 2, "answered": 2, "due": due}
    po = {"status": "acknowledged", "accepted_at": NOW, "due": due}

    # When today is the due date, then the quotes are partial and neither record calls for a person
    status, _, action, trail = timeline.current("rfq", rfq, due)
    assert (status, action, trail[0]["progress"]) == ("2 of 3 quotes in", None, "partial")
    assert timeline.current("po", po, due)[:3] == ("Accepted by supplier", "approved", None)

    # When the business date passes the due date, then a person has a next action
    later = due + timedelta(days=1)
    assert timeline.current("rfq", rfq, later)[2] == "Award"
    assert timeline.current("po", po, later)[:3] == ("Delivery late", "rejected", "Send reminder")


def test_a_received_order_keeps_its_handoff_but_only_requests_an_unmatched_receipt(monkeypatch: MonkeyPatch) -> None:
    # Given a received PO with a stop at receipt matching and no separate supplier acknowledgement.
    key = ("po", "PO-1")
    fact = {"status": "received", "version": 1, "due": None, "accepted_at": None}
    monkeypatch.setattr(timeline, "facts", lambda *_: {key: fact})
    monkeypatch.setattr(timeline, "links", lambda *_: {})
    stop = {"task_status": "open", "resolved": False, "occurred_at": NOW}
    with Session() as db:
        for matched_at in (None, NOW + timedelta(minutes=1)):
            handoff = {
                "record": {"kind": "po", "ref": "PO-1", "version": "1"},
                "action": "receipt.reconcile",
                "what": "Match the receipt",
                "state": autopilot_activity._handoff_state(stop, matched_at),
                "at": NOW,
                "value": None,
                "owner": "Asha Store",
                "why": "Autopilot was switched off",
                "short_reason": "Autopilot off",
                "details": "Autopilot is switched off · Policy version 1",
                "passed": [],
            }

            # When a successful match is recorded, then the historical stop remains and the action clears.
            _, trails = autopilot_activity._chains(db, [], [handoff], [], lambda _: True)
            (row,) = autopilot_activity._records(db, [], [handoff], trails, business_date(NOW))
            first, received = row["trail"]
            assert received["label"] == "Received" and received["progress"] == "done"
            if matched_at is None:
                assert row["person_action"] == "Match the receipt"
                assert (first["label"], first["progress"], first["handoff"]) == ("Match the receipt", "next", False)
            else:
                assert row["person_action"] is None
                assert (first["label"], first["progress"], first["handoff"]) == ("Person took over", "done", True)
            assert first["short_reason"] == "Autopilot off · Asha Store"
            assert "Policy version 1" in first["reason"]


def test_an_automatic_invoice_match_is_shown_only_to_an_invoice_reader(monkeypatch: MonkeyPatch) -> None:
    # Given two automated match audits, including a price hold, and access to only one invoice
    events = [
        {
            "ref": "INV-1",
            "at": NOW,
            "after": {"result": "blocked", "reasons": ["price_variance"]},
            "rule_version": "Match rule v2",
            "reason": None,
        },
        {"ref": "INV-2", "at": NOW, "after": {"result": "matched"}, "rule_version": None, "reason": None},
    ]
    monkeypatch.setattr(timeline, "invoice_matches", lambda *_: events)
    monkeypatch.setattr(invoices, "can_read", lambda _db, _uid, ref: ref == "INV-1")

    # When the period is read, then the visible audit describes the real outcome
    with Session() as db:
        entries = autopilot_activity._invoice_activity(db, 1, NOW, NOW + timedelta(days=1), None)
    assert [(entry["record"]["ref"], entry["what"], entry["stopped"]) for entry in entries] == [
        ("INV-1", "Matched; stopped at price", True),
    ]


def _log(db: Session, action: str, decision: str, ref: str, at: datetime, **extra: Any) -> None:
    db.execute(
        text("""
            insert into autopilot_log
              (case_key, action, attempt_key, subject_type, subject_ref, subject_version, location_code,
               occurred_at, business_date, actor, policy_revision, related_rule_versions, decision, checks,
               reason_code, reason_text, assignee_id, evidence, phase)
            values (:case, :action, :attempt, :type, :ref, '1', :location, :at, :day, 'service:autopilot', 3, '[]',
                    :decision, cast(:checks as jsonb), :code, :reason, :assignee, cast(:evidence as jsonb), 'decision')
        """),
        {
            "case": extra.get("case", f"case:{ref}"),
            "action": action,
            "attempt": uuid4().hex,
            "type": extra.get("type", "po"),
            "ref": ref,
            "location": extra.get("location", "WH-BLR"),
            "at": at,
            "day": business_date(at),
            "decision": decision,
            "checks": json.dumps(extra.get("checks", [])),
            "code": extra.get("code", "allowed"),
            "reason": extra.get("reason", "The applicable Autopilot checks passed"),
            "assignee": extra.get("assignee"),
            "evidence": json.dumps(extra.get("evidence", {})),
        },
    )


def test_the_page_groups_the_period_in_words(db: Session, monkeypatch: MonkeyPatch) -> None:
    # Given a buyer, a reminder Autopilot sent, a step the company keeps with a person, a trial check, and a
    # reminder from yesterday
    slug = db.info["slug"]
    buyer = users.create_user(
        slug,
        f"apa-{uuid4().hex[:8]}@x.example",
        "correct horse battery",
        "Asha Buyer",
        "Buyer",
    )
    headers = {"Authorization": f"Bearer {create_access_token(buyer, slug, 'Buyer')}"}
    _log(db, "supplier.remind", "allow", "PO-REM-1", NOW)
    _log(
        db,
        "rfq.send",
        "stop",
        "RFQ-KEEP-1",
        NOW + timedelta(minutes=5),
        type="rfq",
        code="kept_for_person",
        reason="The company's Autopilot policy (revision 3) keeps “Send a request for quotation” with a person",
        assignee=buyer,
    )
    _log(
        db,
        "po.issue",
        "trial",
        "PO-TRIAL-1",
        NOW + timedelta(minutes=9),
        evidence={"would_outcome": "stop"},
    )
    _log(db, "supplier.remind", "allow", "PO-OLD-1", NOW - timedelta(days=1))
    db.commit()
    monkeypatch.setattr(autopilot_api, "business_now", lambda: NOW + timedelta(minutes=30))

    # When the buyer opens today's activity
    response = client.get(ACTIVITY, headers=headers)
    assert response.status_code == 200, response.text
    page = response.json()

    # Then each row is in its group, with the reason in words and no internal code or policy revision
    assert page["summary"] == {
        "done": 1,
        "done_value": "0.00",
        "handed": 1,
        "open": 1,
        "checks": 1,
    }
    done = page["done"][0]
    assert (done["what"], done["record"]["ref"], done["value"]) == (
        "Supplier reminded",
        "PO-REM-1",
        None,
    )
    handed = page["handed"][0]
    assert handed["what"] == "Send the RFQ"
    assert handed["why"] == "The company keeps this step with a person"
    assert handed["owner"] == "Asha Buyer"
    assert handed["record"] == {"kind": "rfq", "ref": "RFQ-KEEP-1", "version": None}
    assert "revision 3" in handed["details"]
    check = page["checks"][0]
    assert (check["what"], check["result"]) == ("Issue the PO", "Trial: would stop")
    assert page["strip"]["orders"] == 0
    assert page["figures"]["oldest_wait_minutes"] == 25
    assert page["figures"]["estimated_minutes_saved"] == page["figures"]["undone"] == 0
    assert [(chain["trigger"]["ref"], chain["stations"][0]["state"]) for chain in page["chains"]] == [
        ("RFQ-KEEP-1", "waiting"),
        ("PO-REM-1", "automatic"),
    ]
    assert [row["record"]["ref"] for row in page["records"]] == ["RFQ-KEEP-1", "PO-REM-1"]
    assert page["records"][0]["person_action"] == "Send RFQ"
    assert page["records"][0]["owner"] == "Asha Buyer"

    # And the week includes yesterday's reminder when yesterday is in the same week
    week = client.get(ACTIVITY, headers=headers, params={"period": "week"}).json()
    same_week = business_date(NOW).weekday() > 0
    assert week["summary"]["done"] == (2 if same_week else 1)

    # And a plant filter for another place shows nothing
    other = client.get(ACTIVITY, headers=headers, params={"plant": "WH-ELSEWHERE"}).json()
    assert other["summary"] == {
        "done": 0,
        "done_value": "0.00",
        "handed": 0,
        "open": 0,
        "checks": 0,
    }
    assert other["chains"] == []


def test_an_unknown_period_is_refused(db: Session) -> None:
    slug = db.info["slug"]
    buyer = users.create_user(
        slug,
        f"apa-{uuid4().hex[:8]}@x.example",
        "correct horse battery",
        "Ravi Buyer",
        "Buyer",
    )
    headers = {"Authorization": f"Bearer {create_access_token(buyer, slug, 'Buyer')}"}
    assert client.get(ACTIVITY, headers=headers, params={"period": "year"}).status_code == 422


def test_order_prices_are_blanked_for_a_reader_who_may_not_see_them(db: Session, monkeypatch: MonkeyPatch) -> None:
    # Given two Autopilot orders with values, and a reader (Operations) who may see the price of only one
    from p2p.invoices import track

    monkeypatch.setattr(track.Reader, "can_read_amount", lambda _self, _kind, ref: ref == "PO-1")
    done = [
        {"record": {"kind": "po", "ref": "PO-1"}, "value": "5760.00"},
        {"record": {"kind": "po", "ref": "PO-2"}, "value": "9000.00"},
        {"record": {"kind": "request", "ref": "PR-1"}, "value": "100.00"},
    ]
    records = [{"record": {"kind": "po", "ref": "PO-2"}, "value": "9000.00"}]

    # When the values are checked
    complete = autopilot_activity._hide_order_prices(db, 1, done, records)

    # Then the hidden order has no amount anywhere and totals are withheld
    assert [row["value"] for row in done] == ["5760.00", None, "100.00"]
    assert records[0]["value"] is None
    assert complete is False


def test_a_stop_over_the_limit_reads_above_autopilot_limit_in_rupees() -> None:
    # given a stop for an order over the Autopilot limit of 50,000
    row = _row(
        1,
        "po.issue",
        "stop",
        reason_code="over_limit_po",
        checks=[{"code": "over_limit_po", "evidence": {"limit": "50000"}}],
    )

    # when the short reason is written, then it is in words with the amount
    assert autopilot_activity._short_stop(row) == "Above Autopilot limit ₹ 50,000.00"
