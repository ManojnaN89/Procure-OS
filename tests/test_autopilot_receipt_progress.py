"""Scenario tests for receipt attribution and completion independent of settlement."""

from datetime import datetime
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import _headers, shop  # noqa: F401 - fixture
from test_receiving import TODAY, _receive, _sent, client, store  # noqa: F401 - fixture
from test_sourcing import PASSWORD, Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.agents import autopilot
from p2p.formulas.calendar import IST
from p2p.formulas.receiving import max_receivable, split_excess
from p2p.platform import users
from p2p.receiving import autopilot_receipts, reversal

D = Decimal


def test_store_and_admin_can_reconcile_and_the_grant_can_be_removed(
    store: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a case backed by a recorded receipt, with Store, Admin and Buyer logins.
    po_no, logins = _sent(store)
    slug = store.info["slug"]
    admin = users.create_user(slug, f"receipt-admin-{slug}@x.example", PASSWORD, "Receipt admin", "Admin")
    receipt = _receive(store, po_no, "6")
    source_id, location, department = store.execute(
        text("""
            select s.id, p.ship_to_location, r.department_code from po_line_source s
            join po p on p.no = s.po_no join request r on r.no = s.request_no
            where s.po_no = :po
        """),
        {"po": po_no},
    ).one()
    allocation = {
        "source_id": source_id,
        "po_no": po_no,
        "po_line_no": 1,
        "po_version": 1,
        "case_key": "case-review",
        "need_by": TODAY,
        "required": D("10"),
        "demand_required": D("10"),
        "demand_id": 1,
        "po_status": "part_received",
        "line_status": "part_received",
        "ship_to_location": location,
        "department": department,
        "requester": None,
    }
    monkeypatch.setattr(autopilot_receipts, "allocations", lambda *args, **kwargs: [allocation])
    route = "/api/autopilot/cases/case-review/receipt/reconcile"
    payload = {"receipt_ref": receipt.no, "reason": "Recheck the accepted quantity"}
    admin_headers = _headers(slug, admin, "Admin")

    # When both roles reprocess the receipt, the projection reflects the recorded quantity.
    for headers in (_headers(slug, logins["store"], "Store"), admin_headers):
        result = client.post(route, headers=headers, json=payload)
        assert result.status_code == 200, result.text
        assert result.json()["state"] == "partial"
        assert D(result.json()["lines"][0]["accepted"]) == D("6")
    assert client.post(route, headers=_headers(slug, logins["buyer"], "Buyer"), json=payload).status_code == 403

    # Then an administrator can remove the grant and the Store action is refused.
    roles = client.get("/api/setup/roles", headers=admin_headers).json()["roles"]
    current = next(row["permissions"] for row in roles if row["role"] == "Store")
    edit = client.put(
        "/api/setup/roles/Store",
        headers=admin_headers,
        json={"permissions": [p for p in current if p != "receipt.reconcile"], "reason": "Limit receipt review"},
    )
    assert edit.status_code == 200, edit.text
    assert client.post(route, headers=_headers(slug, logins["store"], "Store"), json=payload).status_code == 403


def test_a_reversal_removes_the_credits_from_its_own_receipt() -> None:
    # Given two cases sharing a line, ordered by need-by and case key.
    first, second = ("case-A", 1), ("case-B", 2)
    expected = {first: D("5"), second: D("5")}
    morning = datetime(2026, 11, 17, 9, tzinfo=IST)
    later = morning.replace(hour=14)
    # When 6 then 4 are accepted, and the first receipt is reversed.
    facts = [
        {"kind": "accept", "ref": "gr-1", "qty": D("6"), "at": morning},
        {"kind": "accept", "ref": "gr-2", "qty": D("4"), "at": later},
    ]
    accepted, completed, _ = autopilot_receipts.attribute(expected, facts)
    facts.append({"kind": "reverse", "ref": "gr-1", "qty": D("6"), "at": later.replace(hour=15)})
    after, reopened, refs = autopilot_receipts.attribute(expected, facts)
    # Then the later receipt's surviving credit remains attributed to the second case.
    assert accepted == {first: D("5"), second: D("5")}
    assert completed == {first: morning, second: later}
    assert after == {first: D("0"), second: D("4")}
    assert reopened == {}
    assert refs == {second: {"gr-2"}}


@pytest.mark.parametrize(
    ("pct", "qty", "excess"), [("2", "102", "0"), ("2", "103", "1"), ("1", "101", "0"), ("1", "102", "1")]
)
def test_overage_at_the_company_boundary_stays_in_the_existing_receipt_workflow(
    pct: str, qty: str, excess: str
) -> None:
    # Given an order of 100 and a company receiving tolerance.
    room = max_receivable(D("100"), D(pct))
    # When the Store records a delivery at or above the limit.
    split = split_excess(D(qty), room)
    # Then only the quantity over the configured tolerance is excess.
    assert split.excess == D(excess)


def test_partial_receipt_replay_completion_and_reversal(
    store: Session,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a sent order allocated to a case by Step 6 and an enabled receipt gate.
    po_no, _ = _sent(store)
    source = dict(store.execute(text("select * from po_line_source where po_no = :p"), {"p": po_no}).mappings().one())
    allocation = {
        "source_id": source["id"],
        "po_no": po_no,
        "po_line_no": 1,
        "po_version": 1,
        "case_key": "case-A",
        "need_by": TODAY,
        "required": D("10"),
        "demand_required": D("10"),
        "demand_id": 1,
        "po_status": "sent",
        "line_status": "open",
    }
    monkeypatch.setattr(autopilot_receipts, "allocations", lambda *args, **kwargs: [allocation])
    monkeypatch.setattr(autopilot, "may_do", lambda *args, **kwargs: {"allowed": True})
    now = datetime(TODAY.year, TODAY.month, TODAY.day, 14, tzinfo=IST)

    def project(receipt_ref: str, event_key: str) -> dict:
        result = autopilot_receipts.reconcile_receipt(
            store,
            store.info["slug"],
            po_no,
            receipt_ref=receipt_ref,
            event_key=event_key,
            now=now,
        )
        store.commit()
        return result["cases"][0]

    # When the Store posts 6, then the remaining 4, then reverses that unused receipt.
    first = _receive(store, po_no, "6")
    part = project(first.no, "post:receipt-1")
    last = _receive(store, po_no, "4")
    complete = project(last.no, "post:receipt-2")
    repeated = project(last.no, "post:receipt-2")
    reversal.reverse_receipt(store, store.info["slug"], last.no, 1, "Wrong delivery", as_of=TODAY)
    reopened = project(last.no, "reverse:receipt-2")
    # Then the second receipt closes the case once, and reversing it reopens the balance.
    assert part["state"] == "partial" and D(part["lines"][0]["remaining"]) == D("4")
    assert complete == repeated and complete["state"] == "received" and complete["completed_at"]
    assert reopened["state"] == "partial" and D(reopened["lines"][0]["remaining"]) == D("4")
    assert store.execute(text("select count(*) from event where type = 'autopilot.received'")).scalar_one() == 1


def test_rejection_leaves_a_balance_and_quality_releases_it_only_on_acceptance(
    store: Session,
    outbox: Outbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given the Store already accepted six units against a requirement of ten.
    from p2p.receiving import goods

    po_no, logins = _sent(store)
    source_id = store.execute(text("select id from po_line_source where po_no = :p"), {"p": po_no}).scalar_one()
    allocation = {
        "source_id": source_id,
        "po_no": po_no,
        "po_line_no": 1,
        "po_version": 1,
        "need_by": TODAY,
        "case_key": "case-quality",
        "required": D("10"),
        "demand_required": D("10"),
        "demand_id": 1,
        "po_status": "sent",
        "line_status": "open",
    }
    monkeypatch.setattr(autopilot_receipts, "allocations", lambda *args, **kwargs: [allocation.copy()])
    monkeypatch.setattr(autopilot, "may_do", lambda *args, **kwargs: {"allowed": True})
    now = datetime(TODAY.year, TODAY.month, TODAY.day, 14, tzinfo=IST)
    _receive(store, po_no, "6")

    def project(ref: str, suffix: str) -> dict:
        result = autopilot_receipts.reconcile_receipt(
            store,
            store.info["slug"],
            po_no,
            receipt_ref=ref,
            event_key=f"{ref}:{suffix}",
            now=now,
        )
        store.commit()
        return result["cases"][0]

    # When four arrive but one is rejected, then a replacement is held for inspection.
    second = _receive(store, po_no, "4", rejected="1", reason="Out of specification")
    short = project(second.no, "post")
    store.execute(text("update item set inspection_required = true where code = 'A'"))
    store.commit()
    replacement = _receive(store, po_no, "1")
    pending = project(replacement.no, "post")
    goods.inspect(store, replacement.no, [goods.Decision(1, D("1"), D("0"))], logins["director"], as_of=TODAY)
    accepted = project(replacement.no, "inspect")

    # Then the rejection and quarantine did not fulfil the case. Quality's acceptance did.
    assert D(short["lines"][0]["remaining"]) == D("1")
    assert short["lines"][0]["open_reason"] == "Out of specification"
    assert pending["state"] == "inspection_pending" and pending["completed_at"] is None
    assert accepted["state"] == "received" and accepted["completed_at"]
