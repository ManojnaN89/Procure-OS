"""The combined workspace and the evidence displayed on its records."""

from datetime import date

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_budget import _budgets, _location_budget
from test_masters_documents_contracts import _contract, _people, client
from test_sourcing import PASSWORD, _headers, db  # noqa: F401 - fixture
from test_workspace import _people as _workspace_people
from test_workspace import _roles

from p2p.platform import audit, users, workspace_api
from p2p.platform.sod import Actor


def test_the_combined_workspace_returns_every_draft_with_its_waiting_date(
    db: Session,
) -> None:  # noqa: F811
    roles = _roles(db)
    requester = _workspace_people(db)["Requester"]
    users.grant_role(db.info["slug"], roles["Requester"], "Buyer")
    for i in range(1, 11):
        db.execute(
            text(
                "insert into request (no, requester, type, channel, status, created_at, ship_to_location) "
                "values (:no, :person, 'goods', 'planning', 'draft', :created, 'WH-BLR')"
            ),
            {
                "no": f"R-COMBINED-{i}",
                "person": requester,
                "created": date(2026, 11, i),
            },
        )
    db.commit()

    headers = _headers(db.info["slug"], roles["Requester"], "Requester")
    responses = [client.get(path, headers=headers) for path in ("/api/workspace", "/api/workspace?full=true")]

    assert all(response.status_code == 200 for response in responses)
    compact, full = [next(s for s in response.json()["sections"] if s["key"] == "drafts") for response in responses]
    assert compact["count"] == full["count"] == 10
    assert len(compact["rows"]) == 8
    assert len(full["rows"]) == 10
    assert all(row["since"] for row in full["rows"])


def test_a_combined_bank_verifier_does_not_share_the_contract_activators_inbox(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    buyer, activator, verifier = _people(db)
    users.grant_role(db.info["slug"], verifier, "Finance")
    code = _contract(db, buyer)
    monkeypatch.setattr(workspace_api, "business_today", lambda: date(2026, 12, 3))

    for user_id, role, allowed in (
        (activator, "Approver", True),
        (verifier, "Finance", False),
    ):
        headers = _headers(db.info["slug"], user_id, role)
        inbox = client.get("/api/decisions", headers=headers).json()["items"]
        workspace = client.get("/api/workspace?full=true", headers=headers).json()

        assert any(row["kind"] == "contract.activate" and row["record"] == code for row in inbox) is allowed
        assert any(section["key"] == "contracts_to_activate" for section in workspace["sections"]) is allowed


def test_the_monthly_budget_counts_one_limit_per_plant_and_account(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    _budgets(db)
    _location_budget(db, "WH-BLR", "120000")
    finance = _roles(db)["Finance"]
    monkeypatch.setattr(workspace_api, "business_today", lambda: date(2026, 11, 6))

    result = client.get(
        "/api/workspace/monthly-budget",
        headers=_headers(db.info["slug"], finance, "Finance"),
    )

    assert result.status_code == 200
    rows = [row for row in result.json()["rows"] if row["gl_code"] == "G1" and row["location"] == "WH-BLR"]
    assert rows == [
        {
            "location": "WH-BLR",
            "cost_centre_code": None,
            "gl_code": "G1",
            "budget": "120000.00",
            "spent": "0.00",
        }
    ]


def test_the_record_reason_shows_automatic_audit_evidence_to_its_requester(
    db: Session,  # noqa: F811
) -> None:
    roles = _roles(db)
    requester = _workspace_people(db)["Requester"]
    db.execute(
        text(
            "insert into request (no, requester, type, channel, status, ship_to_location) "
            "values ('R-AUTO-REASON', :person, 'goods', 'planning', 'approved', 'WH-BLR')"
        ),
        {"person": requester},
    )
    audit.record(
        db,
        Actor("rule", "example-rule"),
        "request.auto_approve",
        "request",
        "R-AUTO-REASON",
        reason="Within the Rs 50,000 limit",
    )
    audit.record(
        db,
        Actor("user", str(roles["Approver"])),
        "request.approve",
        "request",
        "R-AUTO-REASON",
        reason="Human note",
    )
    db.commit()

    path = "/api/workspace/automatic/request/R-AUTO-REASON"
    response = client.get(path, headers=_headers(db.info["slug"], roles["Requester"], "Requester"))
    assert response.status_code == 200
    assert [row["reason"] for row in response.json()] == ["Within the Rs 50,000 limit"]
    slug, sfx = db.info["slug"], db.info["sfx"]
    other = users.create_user(slug, f"other-requester{sfx}@w.example", PASSWORD, "Another Requester", "Requester")
    assert client.get(path, headers=_headers(slug, other, "Requester")).status_code == 403  # not their request
