"""The platform team starts cutover and a company administrator can request it from onboarding."""

import secrets
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.config import get_settings
from p2p.formulas.calendar import business_now, business_today
from p2p.main import app
from p2p.platform import company_state, cutover, dev_switch, readiness, routing, tenants, users
from p2p.platform.tokens import create_access_token

client = TestClient(app)
REQUEST = "/api/company/request-cutover"
PLATFORM_EMAIL = "platform@operations.example"
Company = tuple[str, int, dict[str, str]]


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _start(slug: str) -> str:
    return f"/api/clients/{slug}/cutover"


@pytest.fixture
def platform_headers(control_db: str, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    monkeypatch.setattr(dev_switch, "enabled", lambda: True)
    monkeypatch.setattr(get_settings(), "superadmin_email", PLATFORM_EMAIL)
    return _headers(dev_switch._superadmin_tokens().access_token)


@pytest.fixture
def make_company(control_db: str) -> Iterator[list[Company]]:
    companies: list[Company] = []
    try:
        yield companies
    finally:
        routing.clear_engine_cache()
        for slug, _, _ in companies:
            tenants.drop_tenant(slug)


def _company(companies: list[Company]) -> Company:
    slug = "screens" + uuid.uuid4().hex[:10]
    assert tenants.create_tenant(slug, load_reference=False).ok
    uid = users.create_user(slug, f"admin@{slug}.example", secrets.token_urlsafe(24), "Example Admin", "Admin")
    found = (slug, uid, _headers(create_access_token(uid, slug, "Admin")))
    companies.append(found)
    return found


@pytest.fixture
def company(make_company: list[Company]) -> Company:
    return _company(make_company)


@pytest.fixture
def ready(monkeypatch: pytest.MonkeyPatch) -> None:
    def setup_checks(db: Session, slug: str, *, group: str) -> readiness.Readiness:
        assert group == "setup"
        return readiness.Readiness(company_state.state_of(slug), business_now(), [], True)

    monkeypatch.setattr(readiness, "check", setup_checks)


def _client_row(slug: str, platform_headers: dict[str, str]) -> dict[str, Any]:
    response = client.get("/api/clients", headers=platform_headers)
    assert response.status_code == 200, response.text
    return next(row for row in response.json()["clients"] if row["slug"] == slug)


def test_only_the_super_admin_can_start_cutover(company: Company, platform_headers: dict[str, str]) -> None:
    slug, uid, admin = company
    switched = _headers(create_access_token(uid, slug, "Admin", extra={"via": "superadmin"}))
    for headers, status in (({}, 401), (admin, 403), (switched, 403)):
        assert client.post(_start(slug), headers=headers, json={"reason": "Begin cutover"}).status_code == status
        assert client.post(_start(slug) + "/preview", headers=headers).status_code == status
    assert client.post(_start(slug), headers=platform_headers, json={"reason": "  "}).status_code == 422
    assert client.post(REQUEST, headers=platform_headers).status_code in {401, 403}
    assert _client_row(slug, platform_headers)["cutover_status"] is None


def test_cutover_refuses_with_readiness_blockers(company: Company, platform_headers: dict[str, str]) -> None:
    slug, _, admin = company
    responses = [
        client.post(_start(slug) + "/preview", headers=platform_headers),
        client.post(_start(slug), json={"reason": "Begin cutover"}, headers=platform_headers),
        client.post(REQUEST, headers=admin),
    ]
    for response in responses:
        assert response.status_code == 422, response.text
        assert "masters" in response.json()["blockers"]
        assert response.json()["findings"]
    assert company_state.state_of(slug) == "setup"
    assert _client_row(slug, platform_headers)["cutover_status"] is None
    assert client.get(REQUEST, headers=admin).json() == {"request": None}


def _preview_snapshot(slug: str) -> tuple[Any, ...]:
    params = {"slug": slug, "database": tenants.tenant_db_name(slug)}
    with tenants.control_session() as control, Session(routing.engine_for(slug)) as db:
        return (
            company_state.state_of(slug),
            control.execute(
                text("select datname, oid from pg_database where starts_with(datname::text, :database) order by oid"),
                params,
            ).all(),
            control.scalar(text("select count(*) from job where tenant_slug = :slug"), params),
            control.scalar(text("select count(*) from audit_event where entity_id = :slug"), params),
            db.scalar(text("select count(*) from audit_event")),
            db.scalar(text("select count(*) from user_profile")),
        )


def test_a_dry_run_carries_counts_without_changing_anything(
    company: Company, platform_headers: dict[str, str], ready: None
) -> None:
    slug, _, _ = company
    before = _preview_snapshot(slug)
    response = client.post(_start(slug) + "/preview", headers=platform_headers)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["dry_run"] is True
    assert preview["carried"]["user_profile"] == 1
    assert preview["carried"]["supplier"] == 0
    assert "request" not in preview["carried"]
    assert _preview_snapshot(slug) == before
    assert _client_row(slug, platform_headers)["cutover_status"] is None


def test_the_admins_request_is_audited_and_notifies_the_platform_team(
    company: Company, platform_headers: dict[str, str], ready: None
) -> None:
    slug, uid, admin = company
    requester = users.create_user(
        slug, f"requester@{slug}.example", secrets.token_urlsafe(24), "Example Requester", "Requester"
    )
    requester_headers = _headers(create_access_token(requester, slug, "Requester"))
    assert client.post(REQUEST, headers=requester_headers).status_code == 403
    assert client.get(REQUEST, headers=requester_headers).status_code == 403
    requested = client.post(REQUEST, headers=admin)
    assert requested.status_code == 200, requested.text
    expected = {"request": {"requested_on": business_today().isoformat(), "requested_by": "Example Admin"}}
    assert requested.json() == expected
    assert client.post(REQUEST, headers=admin).json() == expected
    assert client.get(REQUEST, headers=admin).json() == expected
    assert company_state.state_of(slug) == "setup"
    assert _client_row(slug, platform_headers)["cutover_status"] is None
    with Session(routing.engine_for(slug)) as db:
        actor_type, actor_id, after = db.execute(
            text("select actor_type, actor_id, after from audit_event where action = 'company.request_cutover'")
        ).one()
        recipient, status, message = db.execute(
            text("select to_addr, status, message_id from email_message where linked_type = 'cutover_request'")
        ).one()
    assert (actor_type, actor_id) == ("user", str(uid))
    assert (recipient, status, message) == (PLATFORM_EMAIL, "queued", after["message_id"])


def test_cutover_requests_are_isolated_to_the_signed_in_company(
    company: Company, make_company: list[Company], platform_headers: dict[str, str], ready: None
) -> None:
    first, _, first_admin = company
    second, _, second_admin = _company(make_company)
    assert client.post(REQUEST, headers=first_admin, json={"slug": second}).status_code == 200
    assert client.get(REQUEST, headers=first_admin).json()["request"]
    assert client.get(REQUEST, headers=second_admin, params={"slug": first}).json() == {"request": None}
    assert client.post(_start(first), headers=second_admin, json={"reason": "Wrong company"}).status_code == 403
    with Session(routing.engine_for(second)) as db:
        assert db.scalar(text("select count(*) from email_message where linked_type = 'cutover_request'")) == 0


def test_a_failed_background_cutover_can_be_retried_with_the_platform_operator(
    company: Company, platform_headers: dict[str, str], ready: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    slug, _, _ = company
    attempts: list[tuple[str, str, str]] = []

    def rebuild(target: str, *, reason: str, operator: str, dry_run: bool = False) -> cutover.Done:
        assert not dry_run
        attempts.append((target, reason, operator))
        assert _client_row(target, platform_headers)["cutover_status"] == "running"
        if len(attempts) == 1:
            raise cutover.CutoverFailed("internal detail")
        company_state.move(target, "cutover", actor=company_state.operator(operator), reason=reason)
        return cutover.Done(target, dry_run)

    monkeypatch.setattr(cutover, "archive_and_rebuild", rebuild)
    assert client.post(_start(slug), json={"reason": "First attempt"}, headers=platform_headers).status_code == 202
    failed = _client_row(slug, platform_headers)
    assert failed["cutover_status"] == "failed" and failed["can_retry_cutover"]
    assert failed["cutover_reason"] == "First attempt" and "internal detail" not in failed["cutover_error"]
    assert client.post(_start(slug), json={"reason": "Retry cutover"}, headers=platform_headers).status_code == 202
    done = _client_row(slug, platform_headers)
    assert (done["state"], done["cutover_status"], done["cutover_reason"]) == ("cutover", "done", "Retry cutover")
    assert attempts == [(slug, "First attempt", PLATFORM_EMAIL), (slug, "Retry cutover", PLATFORM_EMAIL)]
    assert company_state.history(slug)[-1]["by"] == f"operator:{PLATFORM_EMAIL}"
