"""The development super admin and its company and user switcher (platform/dev_switch.py; development only).

Given the switch is on, the database local and the login from settings, when the super admin signs in and switches to a
user, then it is exactly that user: their rights, their company only, their emails; every write is marked via=superadmin.
"""

import secrets
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import _logins, _ordered, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.config import get_settings
from p2p.main import app
from p2p.platform import company_state, demo, dev_switch, routing, tenants, tokens, users

client = TestClient(app)
PASSWORD = "correct horse battery"


class SuperAdmin:
    def __init__(self, mp: pytest.MonkeyPatch, storage: str) -> None:
        self.mp = mp
        self.email = f"sa{uuid.uuid4().hex[:6]}@p2p.example"
        self.password = secrets.token_urlsafe(16)  # made up for the run: never written anywhere
        mp.setenv("SUPERADMIN_EMAIL", self.email)
        mp.setenv("SUPERADMIN_PASSWORD", self.password)
        mp.setenv("STORAGE_DIR", storage)
        self.turn(on=True)

    def turn(self, *, on: bool) -> None:
        self.mp.setenv("DEV_SUPERADMIN", "true" if on else "false")
        get_settings.cache_clear()

    def login(self, password: str | None = None) -> Any:
        return client.post("/api/auth/login", json={"email": self.email, "password": password or self.password})

    def token(self) -> str:
        reply = self.login()
        assert reply.status_code == 200, reply.text
        return str(reply.json()["access_token"])

    def switch(self, token: str, slug: str, user_id: int) -> Any:
        return client.post("/api/dev/switch", json={"tenant": slug, "user_id": user_id}, headers=_bearer(token))


@pytest.fixture
def superadmin(control_db: str, tmp_path: Any) -> Iterator[SuperAdmin]:
    with pytest.MonkeyPatch.context() as mp:
        yield SuperAdmin(mp, str(tmp_path))
    get_settings.cache_clear()


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _company(*roles: str) -> tuple[str, dict[str, int]]:
    slug = "t" + uuid.uuid4().hex[:8]
    tenants.create_tenant(slug, f"Company {slug}", load_reference=False)
    ids = {
        r: users.create_user(slug, f"{r.lower()}{uuid.uuid4().hex[:6]}@x.example", PASSWORD, f"{r} One", r)
        for r in roles
    }
    return slug, ids


def test_the_super_admin_signs_in_only_when_switched_on_and_the_database_is_local(
    superadmin: SuperAdmin, monkeypatch: pytest.MonkeyPatch
) -> None:
    superadmin.turn(on=False)
    assert superadmin.login().status_code == 401  # off: the address is nobody's
    assert client.get("/api/dev/companies", headers=_bearer("x")).status_code == 403

    superadmin.turn(on=True)
    with monkeypatch.context() as m:
        m.setattr(demo, "LOCAL_HOSTS", ())  # the control database counts as not on this machine
        assert superadmin.login().status_code == 401
        assert client.get("/api/dev/companies", headers=_bearer("x")).status_code == 403

    assert superadmin.login("wrong password!").status_code == 401
    token = superadmin.token()
    assert tokens.decode_claims(token)["kind"] == "superadmin"
    # no business rights: its own token reaches no company's data
    assert client.get("/api/auth/me", headers=_bearer(token)).status_code == 401
    assert client.get("/api/requisitions", headers=_bearer(token)).status_code == 401


def test_a_switch_gives_exactly_that_users_rights_and_only_their_company(superadmin: SuperAdmin) -> None:
    a, a_ids = _company("Buyer", "Approver")
    b, b_ids = _company("Requester")
    token = superadmin.token()

    listed = client.get("/api/dev/companies", headers=_bearer(token)).json()
    assert {a, b} <= {c["slug"] for c in listed["companies"]} and listed["current"] is None
    people = client.get(f"/api/dev/companies/{a}/users", headers=_bearer(token)).json()
    assert sorted((p["name"], p["role"]) for p in people) == [("Approver One", "Approver"), ("Buyer One", "Buyer")]
    # no job title in the organisation table for these users, so the list shows their role
    assert sorted(p["title"] for p in people) == ["Approver", "Buyer"]

    switched = superadmin.switch(token, a, a_ids["Buyer"])
    assert switched.status_code == 200
    as_buyer = switched.json()["access_token"]
    own = client.post("/api/auth/login", json={"email": _email(a_ids["Buyer"]), "password": PASSWORD}).json()
    me = client.get("/api/auth/me", headers=_bearer(as_buyer)).json()
    assert me == client.get("/api/auth/me", headers=_bearer(own["access_token"])).json()
    assert (me["tenant"], me["role"]) == (a, "Buyer") and "po.approve" not in me["permissions"]

    # a user of company B is not in company A, and a user of B is reached only by switching into B
    assert superadmin.switch(token, a, b_ids["Requester"]).status_code == 404
    claims = tokens.decode_claims(superadmin.switch(as_buyer, b, b_ids["Requester"]).json()["access_token"])
    assert (claims["tenant"], claims["sub"], claims["via"]) == (b, str(b_ids["Requester"]), "superadmin")


def _email(user_id: int) -> str:
    with tenants.control_session() as s:
        return str(s.execute(text("select email from app_user where id = :i"), {"i": user_id}).scalar_one())


def test_the_next_sign_in_opens_as_the_last_user_and_refresh_keeps_the_user(superadmin: SuperAdmin) -> None:
    a, ids = _company("Buyer")
    superadmin.switch(superadmin.token(), a, ids["Buyer"])

    again = superadmin.login().json()
    claims = tokens.decode_claims(again["access_token"])
    assert (claims["tenant"], claims["sub"], claims["via"]) == (a, str(ids["Buyer"]), "superadmin")

    renewed = client.post("/api/auth/refresh", json={"refresh_token": again["refresh_token"]})
    assert renewed.status_code == 200
    assert tokens.decode_claims(renewed.json()["access_token"])["via"] == "superadmin"


def test_a_suspended_company_is_not_switched_into_as_its_users_cannot_sign_in(superadmin: SuperAdmin) -> None:
    a, ids = _company("Buyer")
    company_state.move(
        a, "suspended", actor=company_state.operator("Test Operator"), reason="unpaid", kind="commercial"
    )

    refused = superadmin.switch(superadmin.token(), a, ids["Buyer"])

    assert refused.status_code == 403 and refused.json()["detail"] == company_state.SUSPENDED


def test_switched_off_a_switched_session_is_refused(superadmin: SuperAdmin) -> None:
    a, ids = _company("Buyer")
    tokens_ = superadmin.switch(superadmin.token(), a, ids["Buyer"]).json()
    assert client.get("/api/auth/me", headers=_bearer(tokens_["access_token"])).status_code == 200

    superadmin.turn(on=False)

    assert client.get("/api/auth/me", headers=_bearer(tokens_["access_token"])).status_code == 403
    assert client.post("/api/auth/refresh", json={"refresh_token": tokens_["refresh_token"]}).status_code == 401
    assert superadmin.switch(tokens_["access_token"], a, ids["Buyer"]).status_code == 403


def test_a_buyer_made_order_is_not_approved_as_the_buyer_but_is_as_its_approver_and_audit_says_via(
    superadmin: SuperAdmin, shop: Session, outbox: Outbox
) -> None:
    logins = _logins(shop)
    slug = shop.info["slug"]
    _, _, made = _ordered(shop, outbox)
    po = made.pos[0]
    token = superadmin.token()

    as_buyer = superadmin.switch(token, slug, logins["buyer"]).json()["access_token"]
    assert client.post(f"/api/purchase-orders/{po}/approve", json={}, headers=_bearer(as_buyer)).status_code == 403

    as_approver = superadmin.switch(as_buyer, slug, logins["procurement"]).json()["access_token"]
    done = client.post(f"/api/purchase-orders/{po}/approve", json={"comment": "ok"}, headers=_bearer(as_approver))
    assert done.json() == {"status": "approved"}

    rows = shop.execute(
        text(
            "select actor_type, actor_id, after->>'via' from audit_event where entity = 'po' and entity_id = :n "
            "and action = 'po.approve'"
        ),
        {"n": po},
    ).all()
    assert rows and all(tuple(r) == ("user", str(logins["procurement"]), "superadmin") for r in rows)
    switches = shop.execute(
        text("select entity_id from audit_event where action = 'superadmin.switch' order by id")
    ).scalars()
    assert list(switches) == [str(logins["buyer"]), str(logins["procurement"])]
    made_before = shop.execute(
        text("select count(*) from audit_event where entity = 'po' and entity_id = :n and after->>'via' is null"),
        {"n": po},
    ).scalar_one()
    assert made_before > 0  # what the services did before anyone switched in is not marked


def test_the_emails_view_lists_only_the_switched_to_users_mail(
    superadmin: SuperAdmin, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, ids = _company("Buyer", "Approver")
    mine, theirs = _email(ids["Buyer"]), _email(ids["Approver"])
    mail: list[dict[str, Any]] = [
        {"ID": "m1", "Subject": "Approve REQ-1", "Created": "2026-11-06T10:00:00Z", "To": [{"Address": theirs}]},
        {"ID": "m2", "Subject": "Order PO-1 sent", "Created": "2026-11-06T09:00:00Z", "To": [{"Address": mine}]},
        {"ID": "m3", "Subject": "Quote due", "Created": "2026-11-06T11:00:00Z", "To": [{"Address": mine.upper()}]},
    ]

    def fake(path: str, params: dict[str, Any] | None = None) -> Any:
        if path == "/api/v1/search":
            return {"messages": mail}  # Mailpit's search is not trusted to filter: the code checks each address
        found = next(m for m in mail if path.endswith(m["ID"]))
        return {
            **found,
            "Text": f"Open http://127.0.0.1:8000/approve/x for {found['Subject']}",
            "From": {"Address": "a@b.example"},
        }

    monkeypatch.setattr(dev_switch, "_mailpit", fake)
    as_buyer = superadmin.switch(superadmin.token(), a, ids["Buyer"]).json()["access_token"]

    listed = client.get("/api/dev/emails", headers=_bearer(as_buyer)).json()
    assert [m["subject"] for m in listed] == ["Quote due", "Order PO-1 sent"]  # newest first
    assert "approve/x" in client.get("/api/dev/emails/m2", headers=_bearer(as_buyer)).json()["text"]
    assert client.get("/api/dev/emails/m1", headers=_bearer(as_buyer)).status_code == 404

    own = client.post("/api/auth/login", json={"email": mine, "password": PASSWORD}).json()["access_token"]
    assert client.get("/api/dev/emails", headers=_bearer(own)).status_code == 403  # only while switched in
    routing.clear_engine_cache()
