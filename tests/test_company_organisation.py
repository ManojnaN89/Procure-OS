"""Company Configuration reads and D60 responsibility changes."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approvals import PASSWORD, db  # noqa: F401 - fixture used by s
from test_company_setup import Setup, s  # noqa: F401 - fixture

from p2p.main import app
from p2p.platform import routing, tenants, users
from p2p.platform.tokens import create_access_token

client = TestClient(app)
DIRECTORY = "/api/setup/company-organisation"
PLACE = "/api/setup/locations/QA-SITE/head"
CENTRE = "/api/setup/cost-centres/QA-CENTRE/owner"


def _organisation(session: Session, name: str) -> None:
    session.execute(text("insert into location (code, name, type) values ('QA-SITE', :name, 'plant')"), {"name": name})
    session.execute(
        text(
            "insert into cost_centre (code, name, location_code, active) values ('QA-CENTRE', :name, 'QA-SITE', true)"
        ),
        {"name": f"{name} Operations"},
    )
    session.commit()


@pytest.mark.parametrize(
    ("path", "area", "group", "code", "field"),
    [
        (PLACE, "location_head", "locations", "QA-SITE", "head_name"),
        (CENTRE, "cost_centre_owner", "cost_centres", "QA-CENTRE", "owner_name"),
    ],
)
def test_changing_a_responsibility_updates_the_directory_audits_and_notifies(
    s: Setup,  # noqa: F811
    path: str,
    area: str,
    group: str,
    code: str,
    field: str,
) -> None:
    # Given a plant and a cost centre with no one assigned
    _organisation(s.db, "Orchard Plant")

    # When an administrator assigns an active person with a reason
    changed = client.put(path, json={"person_code": "U2", "reason": "Finance coverage"}, headers=s.a)

    # Then the name is in force and the change has history, an audit row and a director notice
    assert changed.status_code == 200 and changed.json()["status"] == "applied"
    directory = client.get(DIRECTORY, headers=s.a).json()
    assert next(row[field] for row in directory[group] if row["code"] == code) == "Cfo Meenakshi"
    (change,) = s.changes(area, code)
    assert change["reason"] == "Finance coverage" and change["by_user"] == str(s.admin)
    assert (
        s.db.execute(
            text("select count(*) from audit_event where action = :action and entity_id = :code"),
            {"action": f"setup.{area}", "code": code},
        ).scalar_one()
        == 1
    )
    assert (
        s.db.execute(
            text("select director from setup_change_notice where change_id = :id"), {"id": changed.json()["change_id"]}
        ).scalar_one()
        == "Dir Rajesh"
    )


def test_an_audit_reader_cannot_change_responsibilities_and_a_buyer_cannot_read_them(s: Setup) -> None:  # noqa: F811
    # Given the buyer and an audit-only reader
    _organisation(s.db, "Orchard Plant")
    s.db.execute(text("insert into role_permission (role, action) values ('Approver', 'audit.view')"))
    s.db.commit()
    buyer = s.h(s.buyer, "Buyer")
    reader = s.h(s.approver, "Approver")
    body = {"person_code": "U2", "reason": "Cover"}

    # When they open Company Configuration and try to assign a person
    assert client.get(DIRECTORY).status_code == 401
    assert client.get(DIRECTORY, headers=buyer).status_code == 403
    assert client.get(DIRECTORY, headers=reader).status_code == 200
    for path in (PLACE, CENTRE):
        assert client.put(path, headers=reader, json=body).status_code == 403
        assert client.put(path, headers=s.a, json={"person_code": "U2", "reason": " "}).status_code == 422
        assert client.put(path, headers=s.a, json={**body, "person_code": "AJ-UNKNOWN"}).status_code == 422

    # Then none of the refused assignments took effect
    assert s.changes() == []


def test_an_operating_profile_cannot_be_saved_before_company_master_data_exists(s: Setup) -> None:  # noqa: F811
    # Given a new tenant without company master data
    assert s.db.execute(text("select count(*) from company")).scalar_one() == 0

    # When its administrator chooses an operating profile
    response = client.put(
        "/api/setup/operating-profile",
        json={"profile": "services_trading", "reason": "Services only"},
        headers=s.a,
    )

    # Then the screen gets a problem to fix and no change is recorded
    assert response.status_code == 409
    assert s.changes("company", "operating_profile") == []


def test_a_responsibility_change_is_isolated_even_when_tenants_share_master_codes(s: Setup) -> None:  # noqa: F811
    # Given two companies using the same plant and cost centre numbers
    _organisation(s.db, "Orchard Plant")
    other = "co" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    try:
        with Session(routing.engine_for(other)) as session:
            _organisation(session, "Harbour Plant")
        admin = users.create_user(other, f"admin.{other}@x.example", PASSWORD, "Other Admin", "Admin")
        headers = {"Authorization": f"Bearer {create_access_token(admin, other, 'Admin')}"}

        # When the first company's administrator assigns both responsibilities
        body = {"person_code": "U2", "reason": "Cover"}
        assert client.put(PLACE, headers=s.a, json=body).status_code == 200
        assert client.put(CENTRE, headers=s.a, json=body).status_code == 200

        # Then the second company still sees its own names and empty responsibilities
        directory = client.get(DIRECTORY, headers=headers).json()
        assert directory["locations"][0]["name"] == "Harbour Plant"
        assert directory["locations"][0]["head_name"] is None
        assert directory["cost_centres"][0]["owner_name"] is None
        assert client.get("/api/setup/changes?area=location_head", headers=headers).json() == []
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(other)
