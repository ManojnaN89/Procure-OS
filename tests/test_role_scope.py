"""A role limited to one place works there and nowhere else - at the business action, not only at an approval (WP3).

A storekeeper of one plant cannot issue stock, correct a count or raise a request at another plant. The screen still
opens (the person holds the permission somewhere), and the action is refused with the place named.
"""

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.main import app
from p2p.platform import demo, permissions, routing, tenants, users
from p2p.platform.tokens import create_access_token

ROOT = Path(__file__).resolve().parents[1]
APEX = ROOT / "data" / "datasets" / "apex-v1"
client = TestClient(app)


# ---- the question and the answer, without a company --------------------------------------------------------------


def test_a_scoped_role_counts_only_where_it_is_scoped(control_db: str) -> None:
    slug = "rs" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        uid = users.create_user(slug, f"scope.{slug}@example.com", "correct horse battery", "Scoped", "AP")
        users.grant_role(slug, uid, "Store", location="PLT-CKN")
        users.grant_role(slug, uid, "Approver", department="PRD")
        with Session(routing.engine_for(slug)) as db:
            assert permissions.can(db, uid, "grn.create", location="PLT-CKN")
            assert not permissions.can(db, uid, "grn.create", location="PLT-SND")
            assert not permissions.can(db, uid, "grn.create")  # the place has to be said
            assert permissions.can(db, uid, "request.approve", department="PRD")
            assert not permissions.can(db, uid, "request.approve", department="PUR")
            permissions.need(db, uid, "grn.create", location="PLT-CKN")  # the question, answered
            with pytest.raises(HTTPException) as refused:
                permissions.need(db, uid, "grn.create", location="PLT-SND")
            assert refused.value.status_code == 403
            assert "receive goods" in str(refused.value.detail) and "PLT-SND" in str(
                refused.value.detail
            )  # the permission in words
            with pytest.raises(HTTPException):
                permissions.need(db, uid, "grn.create", location="PLT-SND", department="PRD")
    finally:
        tenants.drop_tenant(slug)


def test_a_role_with_no_scope_works_anywhere(control_db: str) -> None:
    slug = "ru" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        uid = users.create_user(slug, f"open.{slug}@example.com", "correct horse battery", "Open", "Store")
        with Session(routing.engine_for(slug)) as db:
            permissions.need(db, uid, "grn.create", location="PLT-CKN")
            permissions.need(db, uid, "grn.create", location="PLT-SND")
    finally:
        tenants.drop_tenant(slug)


# ---- the business actions ------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def apex(control_db: str) -> Iterator[str]:
    slug = "sc" + uuid.uuid4().hex[:8]
    demo.reset_company(demo.company("apex"), APEX, credentials=None, slug=slug)
    yield slug
    routing.clear_engine_cache()
    tenants.drop_tenant(slug)


@pytest.fixture
def chakan(apex: str) -> int:
    """A login whose store and requester roles are both limited to the plant at Chakan (and who is the planner in the
    organisation, so a request can say who raised it)."""
    email = f"chakan.{uuid.uuid4().hex[:6]}@apexpumps.example"
    uid = users.create_user(apex, email, "correct horse battery", "Chakan Store", "AP")
    users.grant_role(apex, uid, "Store", location="PLT-CKN")
    users.grant_role(apex, uid, "Requester", location="PLT-CKN")
    with Session(routing.engine_for(apex)) as db:
        db.execute(text("update org_user set email = :e where code = 'U11'"), {"e": email})
        db.commit()
    return uid


def _h(apex: str, uid: int, role: str = "Store") -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(uid, apex, role)}"}


def test_issuing_stock_at_another_plant_is_refused(apex: str, chakan: int) -> None:
    mine = client.post(
        "/api/inventory/issue",
        json={
            "item_code": "RM-03",
            "location": "PLT-CKN",
            "qty": "1",
            "reference": "scope check",
        },
        headers=_h(apex, chakan),
    )
    assert mine.status_code == 200, mine.text
    elsewhere = client.post(
        "/api/inventory/issue",
        json={"item_code": "RM-03", "location": "PLT-SND", "qty": "1"},
        headers=_h(apex, chakan),
    )
    assert elsewhere.status_code == 403
    assert "PLT-SND" in elsewhere.json()["detail"]
    with Session(routing.engine_for(apex)) as db:  # nothing moved at the other plant
        assert (
            db.execute(
                text("select count(*) from stock_movement where location_code = 'PLT-SND' and source = 'platform'")
            ).scalar()
            == 0
        )


def test_correcting_a_count_at_another_plant_is_refused(apex: str, chakan: int) -> None:
    here = client.post(
        "/api/inventory/count",
        json={
            "item_code": "RM-03",
            "location": "PLT-CKN",
            "counted_qty": "50",
            "reason": "scope check",
        },
        headers=_h(apex, chakan),
    )
    assert here.status_code == 200, here.text
    there = client.post(
        "/api/inventory/count",
        json={
            "item_code": "RM-03",
            "location": "PLT-SND",
            "counted_qty": "5",
            "reason": "scope check",
        },
        headers=_h(apex, chakan),
    )
    assert there.status_code == 403 and "PLT-SND" in there.json()["detail"]


def test_a_request_can_only_be_raised_for_the_places_the_role_covers(apex: str, chakan: int) -> None:
    body = {
        "lines": [{"item_code": "SV-01", "qty": "1"}],  # a service is a draft request; a stock need waits for the store
        "need_by": (business_today().replace(day=28)).isoformat(),
        "location": "PLT-SND",
        "reason": "scope check",
    }
    refused = client.post("/api/requisitions", json=body, headers=_h(apex, chakan, "Requester"))
    assert refused.status_code == 403, refused.text
    assert "PLT-SND" in refused.json()["detail"]
    mine = client.post(
        "/api/requisitions",
        json={**body, "location": "PLT-CKN"},
        headers=_h(apex, chakan, "Requester"),
    )
    assert mine.status_code == 200, mine.text
    no = mine.json()["id"]
    with Session(routing.engine_for(apex)) as db:
        assert db.execute(text("select ship_to_location from request where no = :n"), {"n": no}).scalar() == "PLT-CKN"
        db.execute(text("delete from request_line where request_no = :n"), {"n": no})
        db.execute(text("delete from request where no = :n"), {"n": no})
        db.commit()
