"""Rule 4 at the route (AP-17): no router writes to the database without writing the audit row.

What this proves and what it does not.
- Proves: every POST, PUT, PATCH and DELETE handler that writes SQL itself (in its own body or in a helper of its own
  module that it calls) also calls an audit writer, except the routes on the allow list below; and two real write
  families leave an audit row in a real company.
- Does not prove: that a handler which hands the work to a service reaches a service that audits. That is the services'
  own tests (test_audit.py and the service tests of each area), because a route can only be checked for what it writes
  itself. A router that starts to write SQL of its own is what this sweep catches.
"""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from p2p.main import app
from p2p.platform import routing, tenants, users
from p2p.platform.tokens import create_access_token
from route_support import WRITES, all_routes, direct_writes
from sqlalchemy import text
from sqlalchemy.orm import Session

client = TestClient(app, raise_server_exceptions=False)

NO_AUDIT_BY_DESIGN = {  # the person's own read and resolved flags on their own notifications: a view state, no record
    "POST /api/notifications/{notification_id}/read": "marking a notification read changes no business record",
    "POST /api/notifications/{notification_id}/resolve": "closing one's own notification changes no business record",
}


def test_a_router_that_writes_sql_itself_writes_the_audit_row() -> None:
    bare = []
    for route in all_routes():
        if route.method not in WRITES or route.key in NO_AUDIT_BY_DESIGN:
            continue
        statements, audits = direct_writes(route.endpoint)
        if statements and not audits:
            bare.append(
                f"{route.key} ({route.where}) writes {statements} statement(s) and no audit row"
            )
    assert bare == []


def test_the_no_audit_list_names_routes_that_exist() -> None:
    keys = {r.key for r in all_routes()}
    assert set(NO_AUDIT_BY_DESIGN) <= keys


@pytest.fixture
def admin(control_db: str) -> Iterator[tuple[str, dict[str, str]]]:
    slug = "wa" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    uid = users.create_user(
        slug, f"admin.{slug}@x.example", "correct horse battery", "Admin", "Admin"
    )
    try:
        yield (
            slug,
            {"Authorization": f"Bearer {create_access_token(uid, slug, 'Admin')}"},
        )
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def _audit_actions(slug: str) -> list[str]:
    with Session(routing.engine_for(slug)) as db:
        return [
            r[0] for r in db.execute(text("select action from audit_event order by id"))
        ]


def test_changing_a_setting_and_uploading_a_file_each_leave_an_audit_row(
    admin: tuple[str, dict[str, str]],
) -> None:
    slug, headers = admin
    before = len(_audit_actions(slug))
    changed = client.post(
        "/api/settings", json={"stale_requisition_days": "5"}, headers=headers
    )
    assert changed.status_code == 200 and "error" not in changed.json()
    uploaded = client.post(
        "/api/files",
        files={"file": ("note.txt", b"hello", "text/plain")},
        headers=headers,
    )
    assert uploaded.status_code == 201
    actions = _audit_actions(slug)[before:]
    assert any(a.startswith("setting") for a in actions), actions
    assert "file.upload" in actions
