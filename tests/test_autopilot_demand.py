"""Demand identity and route contracts."""

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_consolidation_confirm import _jobs, _proposal, shop  # noqa: F401 - fixture
from test_sourcing import _headers, _request, db  # noqa: F401 - fixture

from p2p.agents import autopilot, recommendations
from p2p.main import app as main_app
from p2p.platform import audit, autopilot_demand_api, exceptions, routing, ui_api, users
from p2p.requests import demand_list

D = Decimal


def test_request_detail_returns_the_current_need_check_for_linked_demand(db: Session) -> None:
    # Given a request with a checked source demand line.
    no = _request(db, "REQ-QA-1", [("A", "10", None, "C1")])
    demand = demand_list.record(
        db,
        audit.SYSTEM,
        kind="reorder_point",
        system="synthetic",
        ref="QA-1",
        line="1",
        item="A",
        uom="NOS",
        qty=D(10),
        need_by=date(2026, 11, 20),
        location="WH-BLR",
    )
    demand_list.link(db, audit.SYSTEM, demand, "request", no, "1", "request", D(10))
    recommendation_id = recommendations.record(
        db,
        capability="test",
        kind="need_check",
        business_key="QA-1",
        summary="No need check flags",
        evidence=[{"fact": "QA-1"}],
        engine_figures={"revision": 1, "policy_revision": 2, "flags": []},
        actor=audit.SYSTEM,
    )
    first_seen = db.execute(
        text("update autopilot_demand_line set recommendation_id = :r where id = :d returning first_seen_at"),
        {"r": recommendation_id, "d": demand},
    ).scalar_one()
    db.commit()
    buyer = users.create_user(db.info["slug"], "qa-buyer@x.example", "synthetic test phrase", "Buyer", "Buyer")

    # When the buyer opens the request.
    response = TestClient(main_app).get(f"/api/requisitions/{no}", headers=_headers(db.info["slug"], buyer, "Buyer"))

    # Then the current check keeps its existing API fields.
    assert response.status_code == 200, response.text
    assert response.json()["lines"][0]["need_why"] == [
        {
            "outcome": "Go",
            "rule": "Need check v2",
            "reasons": ["No need check flags"],
            "source_kind": "reorder_point",
            "created_at": first_seen.isoformat(),
        }
    ]


def test_a_draft_request_whose_demand_is_held_says_why_on_its_page(db: Session) -> None:
    # Given a draft request whose demand line is held for a person, with the need check's sentence on it
    no = _request(db, "REQ-QA-2", [("A", "10", None, "C1")], status="draft")
    demand = demand_list.record(
        db, audit.SYSTEM, kind="manual", system="synthetic", ref="QA-2", line="1", item="A", uom="NOS",
        qty=D(10), need_by=date(2026, 11, 20), location="WH-BLR",
    )  # fmt: skip
    demand_list.link(db, audit.SYSTEM, demand, "request", no, "1", "request", D(10))
    recommendation_id = recommendations.record(
        db,
        capability="test",
        kind="need_check",
        business_key="QA-2",
        summary="Usable stock covers the need.",
        evidence=[{"fact": "QA-2"}],
        engine_figures={"revision": 1, "policy_revision": 2, "flags": ["stock_covers"]},
        actor=audit.SYSTEM,
    )
    db.execute(
        text("update autopilot_demand_line set recommendation_id = :r, status = 'held' where id = :d"),
        {"r": recommendation_id, "d": demand},
    )
    db.commit()
    buyer = users.create_user(db.info["slug"], "qa-buyer2@x.example", "synthetic test phrase", "Buyer", "Buyer")

    # When the request is opened
    response = TestClient(main_app).get(f"/api/requisitions/{no}", headers=_headers(db.info["slug"], buyer, "Buyer"))

    # Then the page is told the reason it was held, and a request nothing holds is told nothing
    assert response.status_code == 200, response.text
    assert response.json()["held_reason"] == "Usable stock covers the need."
    assert demand_list.request_hold(db, "REQ-NOBODY") is None

    # And when the held task carries an Autopilot stop for missing budget evidence, the page says what is missing
    task = db.execute(
        text(
            "insert into task (kind, title, assignee, sla_hours, due_at) "
            "values ('approve', 'Review', :u, 8, now()) returning id"
        ),
        {"u": buyer},
    ).scalar_one()
    db.execute(text("update autopilot_demand_line set task_id = :t where id = :d"), {"t": task, "d": demand})
    db.execute(
        text(
            "insert into autopilot_log (case_key, action, task_id, attempt_key, subject_type, subject_ref, occurred_at, "
            "business_date, actor, policy_revision, related_rule_versions, decision, checks, reason_code, reason_text, "
            "evidence, phase) values ('k', 'request.approve', :t, 'a', 'request', :n, now(), current_date, 'autopilot', "
            "1, '[]', 'stop', '[]', 'no_budget', 'Budget headroom needs complete evidence', '{}', 'decision')"
        ),
        {"t": task, "n": no},
    )
    db.commit()
    assert demand_list.request_hold(db, no) == (
        "Budget headroom could not be checked: a price, an account or a budget is missing."
    )


@pytest.mark.parametrize(
    "kind",
    [
        "manual",
        "plain_words",
        "reorder_point",
        "erp_mrp",
        "erp_pr",
        "joiner_plan",
        "unordered_receipt",
    ],
)
def test_retry_keeps_one_identity_and_one_link_and_change_advances_revision(db: Session, kind: str) -> None:
    # Given an original line and a downstream allocation
    params = {
        "kind": kind,
        "system": "synthetic",
        "ref": "PLAN-1",
        "line": "1",
        "item": "A",
        "uom": "NOS",
        "need_by": date(2026, 11, 20),
        "location": "WH-BLR",
    }
    # When the same input and link are received twice, followed by a corrected quantity
    first = demand_list.record(db, audit.SYSTEM, **params, qty=D(10))
    for _ in range(2):
        assert demand_list.record(db, audit.SYSTEM, **params, qty=D(10)) == first
        demand_list.link(db, audit.SYSTEM, first, "requirement", "1", "1", "origin", D(10))
    assert demand_list.record(db, audit.SYSTEM, **params, qty=D(11)) == first
    demand_list.link(db, audit.SYSTEM, first, "requirement", "1", "1", "origin", D(11))
    # Then the same source has a new revision and the allocation is updated in place
    assert db.execute(text("select qty, source_revision from autopilot_demand_line")).one() == (D(11), 2)
    (link,) = demand_list.links_of(db, [first])
    assert (link["qty"], link["source_revision"]) == (D(11), 2)


def test_blank_consolidation_rejection_reason_is_refused() -> None:
    # Given the standalone router, which the orchestrator registers in the main application
    app = FastAPI()
    app.include_router(autopilot_demand_api.router)
    app.dependency_overrides[routing.tenant_context] = lambda: routing.TenantContext("synthetic", 1, "Buyer")
    app.dependency_overrides[routing.tenant_session] = lambda: None
    # When a buyer sends only whitespace
    response = TestClient(app).post("/api/consolidation-proposals/1/reject", json={"reason": "  "})
    # Then validation rejects the write
    assert response.status_code == 422


def test_scoped_buyer_releases_two_held_lines_once(shop: Session) -> None:
    # Given a proposal with two held lines in the buyer's company
    proposal_id = _proposal(shop)
    shop.execute(
        text("""
        delete from consolidation_line where proposal_id = :p and request_no = (
            select max(request_no) from consolidation_line where proposal_id = :p
        )
    """),
        {"p": proposal_id},
    )
    shop.commit()
    tenant = shop.info["slug"]
    buyer = shop.info["logins"]["buyer"]
    requester = users.create_user(
        tenant, f"requester-{tenant}@x.example", "synthetic test phrase", "Requester", "Requester"
    )
    app = FastAPI()
    app.include_router(autopilot_demand_api.router)
    current = routing.TenantContext(tenant, requester, "Requester")
    app.dependency_overrides[routing.tenant_context] = lambda: current
    app.dependency_overrides[routing.tenant_session] = lambda: shop
    client = TestClient(app)
    target = f"/api/consolidation-proposals/{proposal_id}/reject"
    # When a requester is refused and the scoped buyer rejects the proposal
    assert client.post(target, json={"reason": "Buy separately"}).status_code == 403
    current = routing.TenantContext(tenant, buyer, "Buyer")
    response = client.post(target, json={"reason": "Buy separately"})
    # Then the lines return to ordinary buying and a retry makes no more jobs
    assert response.status_code == 200, response.text
    assert response.json() == {"id": proposal_id, "status": "rejected", "released_lines": 2}
    assert client.post(target, json={"reason": "Buy separately"}).status_code == 409
    jobs = _jobs(shop)
    assert len(jobs) == 2 and all(job["order_normally"] is True for job in jobs)


def test_incorrect_tenant_context_cannot_advance_demand(db: Session) -> None:
    # Given a session bound to one tenant
    # When a caller supplies another tenant's slug
    with pytest.raises(demand_list.NeedError) as failure:
        demand_list.advance(db, "other-tenant", [1], now=datetime(2026, 11, 6, tzinfo=UTC), attempt_key="retry")
    # Then it refuses before reading the demand ID
    assert failure.value.status == 403


def test_material_only_form_records_demand_and_waits_for_the_manager(
    shop: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a requester and ten available units, with a scoped manager
    slug = shop.info["slug"]
    email = f"requester-{slug}@x.example"
    user_id = users.create_user(slug, email, "synthetic test phrase", "Requester", "Requester")
    shop.execute(
        text("""
        insert into org_user (code, name, designation, email, active, manager_code, location_code, department_code)
        values ('U-REQ', 'Requester', 'Requester', :email, true, 'U-PM', 'WH-BLR', 'REQ')
    """),
        {"email": email},
    )
    shop.execute(text("insert into department (code, name) values ('REQ', 'Requesters') on conflict (code) do nothing"))
    shop.execute(
        text(
            "insert into cost_centre (code, name, department_code, location_code, active) "
            "values ('CC-REQ', 'Requesters', 'REQ', 'WH-BLR', true) on conflict (code) do nothing"
        )
    )
    shop.execute(
        text("""
        insert into stock_opening (item_code, location_code, as_of, qty)
        values ('A', 'WH-BLR', '2026-11-01', 10)
    """)
    )
    shop.commit()
    now = datetime(2026, 11, 6, 5, tzinfo=UTC)
    monkeypatch.setattr(autopilot_demand_api, "business_now", lambda: now)
    monkeypatch.setattr(autopilot, "policy_in_force", lambda *_: SimpleNamespace(revision=1, duplicate_window_days=14))
    monkeypatch.setattr(autopilot, "may_do", lambda *_, **__: SimpleNamespace(allowed=True))
    app = FastAPI()
    app.include_router(ui_api.router)
    app.include_router(autopilot_demand_api.router)
    app.dependency_overrides[routing.tenant_context] = lambda: routing.TenantContext(slug, user_id, "Requester")
    app.dependency_overrides[routing.tenant_session] = lambda: shop
    client = TestClient(app)
    # When the requester submits a material-only draft
    draft = client.post(
        "/api/requisitions",
        json={
            "lines": [{"item_code": "A", "qty": "10"}],
            "need_by": "2027-12-06",
            "location": "WH-BLR",
        },
    )
    assert draft.status_code == 200, draft.text
    assert draft.json()["request_nos"] == []
    records = client.get("/api/demand-lines", params={"source_kind": "manual"}).json()["entries"]
    (demand,) = records
    target = f"/api/demand-lines/{demand['id']}"
    assert client.post(f"{target}/submit", json={"revision": 2}).status_code == 409
    submitted = client.post(f"{target}/submit", json={"revision": demand["revision"]})
    # Then the whole group is held and the ten units remain unreserved
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "held"
    assert submitted.json()["reason"] == "Usable stock covers the need."  # the screen says why it was held
    assert submitted.json()["material_request_nos"] == draft.json()["material_request_nos"]
    assert submitted.json()["task_id"] is not None
    check = client.get(f"{target}/need-check").json()
    assert check["flags"] == ["stock_covers"]
    assert check["why"]["outcome"] == "Flag" and check["why"]["reasons"] == ["Usable stock covers the need"]
    (listed,) = client.get("/api/demand-lines", params={"source_kind": "manual"}).json()["entries"]
    assert listed["need_why"] == check["why"]
    assert shop.execute(text("select sum(reserved_qty) from material_request_line")).scalar_one() == D(0)
    forbidden = client.post(
        f"{target}/need-decision",
        json={
            "revision": demand["revision"],
            "decision": "confirm",
            "reason": "Still needed",
        },
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["detail"] == "This demand decision belongs to Priya Manager."  # names the reviewer

    # And the manager's Exceptions screen carries it as a request to decide, with what the decision needs
    (case,) = exceptions._need_reviews(shop)
    (mr_no,) = draft.json()["material_request_nos"]
    assert (case.title, case.action_label, case.ref) == ("Request to check", "Decide", mr_no)
    assert case.case == {"need_id": demand["id"], "revision": demand["revision"]}
    assert demand_list.review_state(shop, [mr_no]) == {mr_no: {"state": "held", "decider": "Priya Manager"}}
    # When the manager declines it, then it leaves the list and its requester reads that it was declined
    manager = shop.execute(
        text("select assignee from task where id = :i"), {"i": submitted.json()["task_id"]}
    ).scalar_one()
    app.dependency_overrides[routing.tenant_context] = lambda: routing.TenantContext(slug, manager, "Manager")
    declined = client.post(f"{target}/need-decision", json={**case.case, "decision": "decline", "reason": "Repeat"})
    assert declined.status_code == 200, declined.text
    assert list(exceptions._need_reviews(shop)) == []
    assert demand_list.review_state(shop, [mr_no])[mr_no]["state"] == "declined"
