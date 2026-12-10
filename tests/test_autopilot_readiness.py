"""Readiness and going live with one administrator (D60): the reset Apex company has one administrator and a director,
passes the setup checks, and goes live in one call by that administrator, with the history row and the director's
email; the lowest order band is the buyer's from the rollout day; both audit chains are whole."""

import uuid
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.main import app
from p2p.platform import audit, company_state, demo, readiness, routing, tenants, users
from p2p.platform.tokens import create_access_token

client = TestClient(app)

pytestmark = pytest.mark.shipped_demo  # the company as `demo reset` leaves it, not the tests' extra people


@pytest.fixture(scope="module")
def apex(control_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    slug = "ar" + uuid.uuid4().hex[:8]
    demo.reset_company(
        demo.company("apex"), tmp_path_factory.mktemp("apex") / "d", credentials=None, slug=slug, state="setup"
    )
    yield slug
    routing.clear_engine_cache()
    tenants.drop_tenant(slug)


def _headers(slug: str, login: str, role: str) -> dict[str, str]:
    uid = users.user_id_by_email(slug, f"{login}@apexpumps.example")
    assert uid
    return {"Authorization": f"Bearer {create_access_token(uid, slug, role)}"}


def test_the_reset_company_has_one_administrator_and_operations_can_raise_requests(apex: str) -> None:
    with Session(routing.engine_for(apex)) as db:
        admins = db.execute(text("select count(distinct user_id) from user_role where role = 'Admin'")).scalar_one()
        operations = users.user_id_by_email(apex, "operations@apexpumps.example")
        roles = {r for (r,) in db.execute(text("select role from user_role where user_id = :u"), {"u": operations})}
        found = readiness.check(db, apex, group="setup")
    assert admins == 1 and roles == {"Operations"}
    assert found.ready and all(c.ok for c in found.checks if c.code in ("admins", "separation"))


def test_the_lowest_order_band_is_the_buyers_from_the_reset_day(apex: str) -> None:
    with Session(routing.engine_for(apex)) as db:
        rows = db.execute(
            text(
                "select version, approver_chain, min_value, max_value, effective_from, effective_to from approval_rule "
                "where rule_code = 'PO-01' order by version"
            )
        ).all()
    assert [(r[0], r[1]) for r in rows] == [(1, "auto"), (2, "buyer")]
    assert all((r[2], r[3]) == (Decimal("0"), Decimal("100000")) for r in rows)
    assert rows[0][5] == rows[1][4] - timedelta(days=1) and rows[1][5] is None  # earlier dates read version 1


def test_one_administrator_takes_the_company_live_in_one_call(apex: str) -> None:
    company_state.move(apex, "cutover", actor=company_state.operator("tests"), reason="test")
    with Session(routing.engine_for(apex)) as db:
        db.execute(text("insert into app_setting (key, value) values ('cutover_not_applicable', 'true')"))
        db.commit()

    blank = client.post("/api/company/go-live", json={"reason": " "}, headers=_headers(apex, "admin", "Admin"))
    store = client.post(
        "/api/company/go-live", json={"reason": "x"}, headers=_headers(apex, "operations", "Operations")
    )
    r = client.post("/api/company/go-live", json={"reason": "Ready"}, headers=_headers(apex, "admin", "Admin"))

    assert (blank.status_code, store.status_code) == (422, 403)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "applied" and r.json()["state"] == "live"
    assert company_state.state_of(apex) == "live"
    with Session(routing.engine_for(apex)) as db:
        change = db.execute(
            text("select id, approved_by from setup_change where area = 'company' and key = 'state'")
        ).one()
        mail = db.execute(
            text("select to_addr from email_message where linked_type = 'setup_change' and linked_id = :i"),
            {"i": str(change[0])},
        ).scalar_one()
        assert change[1] is None and mail == "manager@apexpumps.example"
        assert audit.verify_chain(db) is None and audit.verify_chain(db, "setup_change") is None
    again = client.post("/api/company/go-live", json={"reason": "x"}, headers=_headers(apex, "admin", "Admin"))
    assert again.status_code == 409
