"""Onboarding to a company's own database, from the platform and from the company's admin screen."""

import io
import json
import re
import secrets
import uuid
from collections.abc import Iterator
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from openpyxl import Workbook
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.gstin import gstin_check_char
from p2p.main import app
from p2p.platform import crypto, dev_switch, invites, routing, tenants, users
from p2p.platform.tokens import create_access_token

client = TestClient(app)
PEOPLE = "/api/setup/people"


def _domain(slug: str) -> str:
    """A company code as an email domain label (an underscore is not allowed in a domain)."""
    return slug.replace("_", "-")


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def company(control_db: str) -> Iterator[tuple[str, int, dict[str, str]]]:
    slug = "onboard_" + uuid.uuid4().hex[:10]
    assert tenants.create_tenant(slug, load_reference=False).ok
    uid = users.create_user(slug, f"admin@{_domain(slug)}.example", secrets.token_urlsafe(24), "Test Admin", "Admin")
    try:
        yield slug, uid, _headers(create_access_token(uid, slug, "Admin"))
    finally:
        tenants.drop_tenant(slug)


@pytest.fixture
def platform_headers(control_db: str, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    monkeypatch.setattr(dev_switch, "enabled", lambda: True)
    return _headers(dev_switch._superadmin_tokens().access_token)


def _client_details() -> dict[str, str]:
    slug = "client_" + uuid.uuid4().hex[:10]
    gstin = "27AAAAA0000A1Z"
    return {
        "name": "Example Switchgear Private Limited",
        "slug": slug,
        "gstin": gstin + gstin_check_char(gstin),
        "state_code": "27",
        "admin_name": "Example Administrator",
        "admin_email": f"first@{_domain(slug)}.example",
    }


def _invite(
    company: tuple[str, int, dict[str, str]],
    prefix: str = "invitee",
    role: str = "Buyer",
) -> tuple[int, str, str]:
    slug, _, headers = company
    email = f"{prefix}@{_domain(slug)}.example"
    sent = client.post(
        f"{PEOPLE}/invite",
        headers=headers,
        json={"email": email, "display_name": "New Person", "role": role, "reason": "Join the buying team"},
    )
    assert sent.status_code == 201, sent.text
    assert sent.json()["status"] == "Invited"
    uid = sent.json()["user_id"]
    token, _ = _email(slug, uid)
    return uid, email, token


def _email(slug: str, uid: int) -> tuple[str, dict[str, str]]:
    with Session(routing.engine_for(slug)) as db:
        row = db.execute(
            text(
                "select sealed, body_text, to_addr from email_message where linked_type = 'user_invite' "
                "and linked_id = :u order by id desc limit 1"
            ),
            {"u": str(uid)},
        ).one()
    message = json.loads(crypto.decrypt(row.sealed))
    token = re.search(r"token=([A-Za-z0-9_.-]+)", message["body"])
    assert token is not None and token[1] not in row.body_text
    return token[1], {**message, "preview": row.body_text, "to": row.to_addr}


def _accept(token: str, password: str) -> Response:
    return client.post("/api/auth/invite/accept", data={"token": token, "password": password})


def test_only_the_super_admin_can_create_or_read_clients(
    company: tuple[str, int, dict[str, str]],
    platform_headers: dict[str, str],
) -> None:
    slug, uid, tenant_admin = company
    switched = _headers(create_access_token(uid, slug, "Admin", extra={"via": "superadmin"}))
    for headers, status in (({}, 401), (tenant_admin, 403), (switched, 403)):
        assert client.post("/api/clients", headers=headers, json=_client_details()).status_code == status
        assert client.get("/api/clients", headers=headers).status_code == status
    response = client.get("/api/clients", headers=platform_headers)
    assert response.status_code == 200
    assert any(row["slug"] == slug for row in response.json()["clients"])


def test_new_client_starts_in_setup_with_one_admin_and_an_invite_in_the_outbox(
    platform_headers: dict[str, str],
) -> None:
    body = _client_details()
    slug = body["slug"]
    try:
        accepted = client.post("/api/clients", headers=platform_headers, json=body)
        assert accepted.status_code == 202, accepted.text
        assert client.post("/api/clients", headers=platform_headers, json=body).status_code == 202
        duplicate = client.post("/api/clients", headers=platform_headers, json={**body, "name": "Another client"})
        assert duplicate.status_code == 409
        entry = next(
            row for row in client.get("/api/clients", headers=platform_headers).json()["clients"] if row["slug"] == slug
        )
        assert entry["state"] == "setup"
        assert entry["stage"] == "ready"
        assert entry["people_count"] == 1
        assert entry["admin"] == body["admin_name"]
        with Session(routing.engine_for(slug)) as db:
            uid, role = db.execute(text("select user_id, role from user_role")).one()
            assert role == "Admin"
            assert db.execute(text("select gstin, state_code from gst_registration where is_default")).one() == (
                body["gstin"],
                "27",
            )
            assert (
                db.execute(text("select count(*) from email_message where linked_type = 'user_invite'")).scalar() == 1
            )
            assert {"client.create", "invite.send"} <= set(db.execute(text("select action from audit_event")).scalars())
        assert _email(slug, uid)[1]["to"] == body["admin_email"]
        with tenants.control_session() as db:
            assert (
                db.execute(
                    text("select count(*) from audit_event where action = 'client.ready' and entity_id = :slug"),
                    {"slug": slug},
                ).scalar()
                == 1
            )
    finally:
        tenants.drop_tenant(slug)


@pytest.mark.parametrize("change", [{"slug": "bad slug"}, {"gstin": "27AAAAA0000A1ZZ"}, {"state_code": "29"}])
def test_client_creation_checks_short_code_gstin_checksum_and_state(
    platform_headers: dict[str, str],
    change: dict[str, str],
) -> None:
    response = client.post("/api/clients", headers=platform_headers, json={**_client_details(), **change})
    assert response.status_code == 422


def test_client_creation_is_rate_limited(platform_headers: dict[str, str]) -> None:
    invalid = {**_client_details(), "gstin": "27AAAAA0000A1Z?"}
    for _ in range(5):
        assert client.post("/api/clients", headers=platform_headers, json=invalid).status_code == 422
    refused = client.post("/api/clients", headers=platform_headers, json=invalid)
    assert refused.status_code == 429 and int(refused.headers["Retry-After"]) > 0


def test_invitation_sets_a_password_signs_in_once_and_does_not_expose_the_password(
    company: tuple[str, int, dict[str, str]],
) -> None:
    slug, _, headers = company
    uid, email, token = _invite(company)
    password = secrets.token_urlsafe(24)
    bad = _accept(token, "short")
    assert bad.status_code == 422 and "short" not in bad.text
    opened = client.post("/api/auth/invite/check", data={"token": token})
    assert opened.status_code == 204
    result = _accept(token, password)
    assert result.status_code == 200, result.text
    me = client.get("/api/auth/me", headers=_headers(result.json()["access_token"])).json()
    assert me["user_id"] == uid and me["tenant"] == slug
    assert client.post("/api/auth/login", json={"email": email, "password": password}).status_code == 200
    status = client.get(f"{PEOPLE}/invite-status", headers=headers)
    assert status.json()[str(uid)] == "Active"
    used = _accept(token, secrets.token_urlsafe(24))
    assert used.status_code == 400 and "access_token" not in used.json()
    assert client.post("/api/auth/invite/check", data={"token": token}).status_code == 400
    assert all(password not in value for value in _email(slug, uid)[1].values())
    assert all(password not in response.text for response in (result, opened, status, used))
    with tenants.control_session() as db:
        assert (
            db.execute(
                text("select count(*) from audit_event where action = 'invite.accept' and entity_id = :u"),
                {"u": str(uid)},
            ).scalar()
            == 1
        )


def test_invalid_invitation_is_rejected_before_opening_a_database(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_database() -> None:
        raise AssertionError("An invalid signature cannot establish tenant context")

    monkeypatch.setattr(tenants, "control_engine", no_database)
    password = secrets.token_urlsafe(24)
    checked = client.post("/api/auth/invite/check", data={"token": "invalid"})
    accepted = _accept("invalid", password)
    assert checked.status_code == accepted.status_code == 400
    assert password not in accepted.text and "access_token" not in accepted.json()


def test_expired_invitation_cannot_sign_in_and_resend_replaces_an_old_link(
    company: tuple[str, int, dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slug, _, headers = company
    uid, _, old = _invite(company)
    updated = client.post(f"{PEOPLE}/{uid}/resend-invite", headers=headers, json={"reason": "Recipient asked"})
    assert updated.status_code == 200
    fresh, _ = _email(slug, uid)
    assert fresh != old
    rejected = _accept(old, secrets.token_urlsafe(24))
    assert rejected.status_code == 400 and "access_token" not in rejected.json()

    later = invites.business_now() + invites.LIFETIME + timedelta(seconds=1)
    monkeypatch.setattr(invites, "business_now", lambda: later)
    assert client.get(f"{PEOPLE}/invite-status", headers=headers).json()[str(uid)] == "Expired"
    refused = _accept(fresh, secrets.token_urlsafe(24))
    assert refused.status_code == 410 and "expired" in refused.json()["detail"]
    assert "access_token" not in refused.json()
    assert client.post("/api/auth/invite/check", data={"token": fresh}).status_code == 410
    with Session(routing.engine_for(slug)) as db:
        assert "invite.resend" in db.execute(text("select action from audit_event")).scalars().all()


def test_bulk_people_checks_dataset_roles_and_managers_and_invites_only_valid_new_people(
    company: tuple[str, int, dict[str, str]],
) -> None:
    slug, _, headers = company
    with Session(routing.engine_for(slug)) as db:
        db.execute(text("insert into department (code, name) values ('OPS', 'Operations')"))
        db.commit()

    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(
        ["code", "Full Name", "Work Email", "Department", "designation", "manager_code", "Approval Limit (INR)"]
    )
    sheet.append(["U1", "Example Clerk", f"clerk@{_domain(slug)}.example", "Operations", "Clerk", "U2", "1200.50"])
    sheet.append(["U2", "Example Manager", f"manager@{_domain(slug)}.example", "OPS", "Manager"])
    sheet.append(["U3", "Bad Role", f"badrole@{_domain(slug)}.example", "OPS"])
    sheet.append(["U4", "Bad Department", f"baddepartment@{_domain(slug)}.example", "MISSING"])
    sheet.append(["U5", "Bad Email", "not-an-email", "OPS"])
    sheet.append(["U6", "Duplicate", f"badrole@{_domain(slug)}.example", "OPS"])
    body = io.BytesIO()
    book.save(body)
    files = {
        "file": ("user.xlsx", body.getvalue()),
        "role_file": (
            "user_role.csv",
            (
                b"user_code,role,scope_location,scope_department\n"
                b"U1,requester,ANY,ANY\nU1,store,ANY,OPS\nU2,approver,ANY,ANY\nU3,invalidrole,ANY,ANY\n"
            ),
        ),
    }
    response = client.post(f"{PEOPLE}/bulk/check", headers=headers, files=files)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert [row["action"] for row in plan["rows"]] == ["new", "new", "problem", "problem", "problem", "problem"]
    assert "Segregation of duties" in str(plan["rows"][0]["warnings"])
    for issue in ("Unknown role", "Unknown department", "Invalid email", "Duplicate email"):
        assert issue in str(plan["rows"])
    assert client.post(f"{PEOPLE}/bulk/apply", headers=headers, files=files).status_code == 409
    applied = client.post(f"{PEOPLE}/bulk/apply", headers=headers, files=files, data={"checked": plan["checked"]})
    assert applied.status_code == 200, applied.text
    assert [row["result"] for row in applied.json()["rows"][:2]] == ["Created and invited", "Created and invited"]
    uid = users.user_id_by_email(slug, f"clerk@{_domain(slug)}.example")
    assert uid is not None
    with Session(routing.engine_for(slug)) as db:
        roles = db.execute(text("select role, scope_department from user_role where user_id = :u"), {"u": uid}).all()
        assert set(roles) == {("Requester", None), ("Store", "OPS")}
        assert db.execute(text("select manager_code from org_user where code = 'U1'")).scalar_one() == "U2"
        assert db.execute(text("select count(*) from email_message where linked_type = 'user_invite'")).scalar() == 2
    again = client.post(f"{PEOPLE}/bulk/check", headers=headers, files=files).json()
    assert again["rows"][0]["action"] == "update"
    updated = client.post(f"{PEOPLE}/bulk/apply", headers=headers, files=files, data={"checked": again["checked"]})
    assert updated.status_code == 200 and updated.json()["rows"][0]["result"] == "Updated"
    with Session(routing.engine_for(slug)) as db:
        assert db.execute(text("select count(*) from email_message where linked_type = 'user_invite'")).scalar() == 2
    assert users.user_id_by_email(slug, f"badrole@{_domain(slug)}.example") is None


def test_tenant_a_admin_cannot_invite_into_or_read_tenant_b(control_db: str) -> None:
    a, b = [letter + uuid.uuid4().hex[:10] for letter in ("a", "b")]
    try:
        companies = []
        for slug in (a, b):
            assert tenants.create_tenant(slug, load_reference=False).ok
            uid = users.create_user(slug, f"admin@{_domain(slug)}.example", secrets.token_urlsafe(24), "Admin", "Admin")
            companies.append((slug, uid, _headers(create_access_token(uid, slug, "Admin"))))
        aid, _, _ = _invite(companies[0])
        bid, b_email, _ = _invite(companies[1])
        a_headers = companies[0][2]
        listed = client.get(f"{PEOPLE}/invite-status", params={"tenant": b}, headers=a_headers)
        assert listed.status_code == 200 and str(aid) in listed.json() and str(bid) not in listed.json()
        assert client.post(f"{PEOPLE}/{bid}/resend-invite", headers=a_headers).status_code == 404
        assert client.get(f"{PEOPLE}/invite-status").status_code == 401
        assert b_email not in client.get(PEOPLE, headers=a_headers).text
        response = client.post(
            f"{PEOPLE}/invite",
            headers=a_headers,
            json={
                "tenant": b,
                "email": f"target@{_domain(b)}.example",
                "display_name": "Target",
                "role": "Admin",
                "reason": "Test",
            },
        )
        assert response.status_code == 422
        assert users.user_id_by_email(b, f"target@{_domain(b)}.example") is None
    finally:
        for slug in (a, b):
            tenants.drop_tenant(slug)
