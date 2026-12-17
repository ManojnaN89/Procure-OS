"""The setup checklist (WP2): readiness's own checks, in the order a company sets itself up, narrowed to what its
operating profile needs. The profile is a control: one administrator proposes it, another approves it."""

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.main import app
from p2p.masters.importer import import_masters
from p2p.platform import checklist, demo, profiles, readiness, routing, tenants, users
from p2p.platform.tokens import create_access_token

client = TestClient(app)


@pytest.fixture(scope="module")
def apex(control_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    slug = "cl" + uuid.uuid4().hex[:8]
    demo.reset_company(
        demo.company("apex"),
        tmp_path_factory.mktemp("apex") / "d",
        credentials=None,
        slug=slug,
        state="setup",
    )
    yield slug
    routing.clear_engine_cache()
    tenants.drop_tenant(slug)


@pytest.fixture(scope="module")
def bare(control_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[str, Path]]:
    """A company with its master data and no stock at all (the state a company is in before its opening stock is loaded)."""
    slug = "nb" + uuid.uuid4().hex[:8]
    dataset = tmp_path_factory.mktemp("bare") / "d"
    gen = demo.company("apex")
    problems = gen.build(dataset)
    assert problems == [], problems[:3]
    assert tenants.create_tenant(slug, load_reference=False).ok
    with Session(routing.engine_for(slug)) as db:
        assert import_masters(db, dataset).rejected == []
        # the dataset's master data carries its opening stock; this company has none of it loaded
        db.execute(text("delete from stock_opening"))
        db.commit()
    yield slug, dataset
    routing.clear_engine_cache()
    tenants.drop_tenant(slug)


def _h(slug: str, login: str) -> dict[str, str]:
    uid = users.user_id_by_email(slug, f"{login}@apexpumps.example")
    assert uid
    return {"Authorization": f"Bearer {create_access_token(uid, slug, 'Admin')}"}


# ---- the profile the company chose ---------------------------------------------------------------------------------


def test_the_demo_company_declares_its_operating_profile(apex: str) -> None:
    with Session(routing.engine_for(apex)) as db:
        assert db.execute(text("select operating_profile from company")).scalar() == profiles.MANUFACTURING_ERP_ORDERS
        # the ERP sends its production orders and MRP nets them here, so it answers for its stock position as a blocker
        assert readiness.check(db, apex).profile == profiles.MANUFACTURING_ERP_ORDERS


def test_a_company_that_has_not_loaded_its_stock_is_not_ready_to_go_live(
    bare: tuple[str, Path],
) -> None:
    slug, _ = bare
    with Session(routing.engine_for(slug)) as db:
        found = readiness.check(db, slug, profile=profiles.MANUFACTURING_STANDALONE)
        stock = next(c for c in found.checks if c.code == "stock_position")
        assert stock.severity == "blocker" and not stock.ok
        assert stock.problems == ["no opening stock and no stock history loaded"]
        assert "stock_position" in found.blockers


def test_a_services_company_is_shown_its_missing_stock_position_as_a_warning_only(
    bare: tuple[str, Path],
) -> None:
    slug, _ = bare
    with Session(routing.engine_for(slug)) as db:
        found = readiness.check(db, slug, profile=profiles.SERVICES_TRADING)
    stock = next(c for c in found.checks if c.code == "stock_position")
    assert stock.severity == "warning" and not stock.ok
    assert stock.applicability == profiles.OPTIONAL
    assert "stock_position" not in found.blockers


def test_a_services_company_with_no_stock_location_still_has_its_master_data(
    bare: tuple[str, Path],
) -> None:
    """The profile decides what a missing shelf means: a manufacturer cannot go live without a store, a services company
    is not asked for one."""
    _, dataset = bare
    slug = "ns" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        with Session(routing.engine_for(slug)) as db:
            assert import_masters(db, dataset).rejected == []
            db.execute(text("update location set is_stock_location = false"))
            db.commit()
            manufacturing = readiness.check(db, slug, group="setup", profile=profiles.MANUFACTURING_STANDALONE)
            services = readiness.check(db, slug, group="setup", profile=profiles.SERVICES_TRADING)
            db.rollback()
        missing = "no location holds stock"
        assert missing in [p for c in manufacturing.checks if c.code == "masters" for p in c.problems]
        assert missing not in [p for c in services.checks if c.code == "masters" for p in c.problems]
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


# ---- the checklist is readiness --------------------------------------------------------------------------------------


def test_the_checklist_shows_every_readiness_check_in_the_order_the_company_sets_up(
    apex: str,
) -> None:
    with Session(routing.engine_for(apex)) as db:
        found = checklist.view(db, apex)
        report = readiness.check(db, apex)
    shown = [(area["code"], check["code"]) for area in found["areas"] for check in area["checks"]]
    assert [code for code, _ in shown] == [c.code for c in report.checks]
    assert {area["code"] for area in found["areas"]} == set(readiness.CODES)
    assert found["profile"]["code"] == profiles.MANUFACTURING_ERP_ORDERS
    assert found["state"] == "setup" and found["ready"] is False  # the open documents are not loaded yet
    for area in found["areas"]:
        mine = [c for c in report.checks if c.code == area["code"]]
        assert area["ok"] == all(c.ok for c in mine), area["code"]
        assert area["blocked"] == any(not c.ok and c.severity == "blocker" for c in mine), area["code"]
        assert [c["severity"] for c in area["checks"]] == [c.severity for c in mine], area["code"]
        assert [c["problems"] for c in area["checks"]] == [c.problems for c in mine], area["code"]
        assert area["applicability"] == mine[0].applicability, area["code"]


def test_the_counts_add_up_and_the_one_blocker_is_the_cutover(apex: str) -> None:
    with Session(routing.engine_for(apex)) as db:
        found = checklist.view(db, apex)
    counts = found["counts"]
    assert counts["areas"] == len(found["areas"]) == len(readiness.CODES)
    assert counts["done"] + counts["open"] == counts["areas"]
    assert counts["blockers"] + counts["warnings"] == counts["open"]
    assert [(a["code"], a["blocked"]) for a in found["areas"] if a["blocked"]] == [("cutover_import", True)]


def test_a_gap_planted_in_the_company_shows_in_the_checklist(apex: str) -> None:
    """The checklist has no checks of its own: a control change still waiting from before D60 makes that area block, in
    readiness and in the checklist at once."""
    with Session(routing.engine_for(apex)) as db:
        pid = db.execute(
            text(
                "insert into proposal (action, summary, payload, proposed_by_type, proposed_by_id, risk, "
                "required_permission, status) values ('setup.change', 'old', cast(:p as jsonb), 'user', '1', 'high', "
                "'admin.settings', 'pending') returning id"
            ),
            {"p": '{"area": "policy", "key": "combine_window_days"}'},
        ).scalar_one()
        db.commit()
        try:
            found = checklist.view(db, apex)
            area = next(a for a in found["areas"] if a["code"] == "pending_changes")
            assert area["blocked"] and not area["ok"]
            assert any("waits for approval" in p for p in area["checks"][0]["problems"])
        finally:
            db.execute(text("delete from proposal where id = :i"), {"i": pid})
            db.commit()


def test_only_the_setup_people_and_auditors_read_the_checklist(apex: str) -> None:
    admin = _h(apex, "admin")
    ok = client.get("/api/setup/checklist", headers=admin)
    assert ok.status_code == 200 and ok.json()["counts"]["areas"] == len(readiness.CODES)
    assert client.get("/api/setup/checklist", params={"group": "nope"}, headers=admin).status_code == 422
    assert (
        client.get("/api/setup/checklist", params={"group": "setup"}, headers=admin).json()["counts"]["areas"] == 13
    )  # every area but the two of the cutover group
    store = users.user_id_by_email(apex, "operations@apexpumps.example")
    assert (
        client.get(
            "/api/setup/checklist",
            headers={"Authorization": f"Bearer {create_access_token(store, apex, 'Store')}"},
        ).status_code
        == 403
    )
    named = client.get("/api/setup/profiles", headers=admin)
    assert named.status_code == 200
    assert {p["code"] for p in named.json()["profiles"]} == {p.code for p in profiles.PROFILES}
    assert named.json()["profile"]["code"] == profiles.MANUFACTURING_ERP_ORDERS  # Apex: the ERP sends production orders


def test_changing_the_profile_applies_at_once(apex: str) -> None:
    admin = _h(apex, "admin")
    assert (
        client.put(
            "/api/setup/operating-profile",
            json={"profile": "services_trading"},
            headers=admin,
        ).status_code
        == 422
    )  # no reason
    assert (
        client.put(
            "/api/setup/operating-profile",
            json={"profile": "food", "reason": "x"},
            headers=admin,
        ).status_code
        == 422
    )
    asked = client.put(
        "/api/setup/operating-profile",
        json={"profile": "services_trading", "reason": "no plant"},
        headers=admin,
    )
    assert asked.status_code == 200 and asked.json()["status"] == "applied", asked.text  # at once (D60)
    with Session(routing.engine_for(apex)) as db:
        assert db.execute(text("select operating_profile from company")).scalar() == profiles.SERVICES_TRADING
        history = db.execute(
            text("select area, key, reason, approved_by from setup_change where key = 'operating_profile'")
        ).all()
        assert [tuple(h) for h in history] == [("company", "operating_profile", "no plant", None)]
        assert checklist.view(db, apex)["profile"]["code"] == profiles.SERVICES_TRADING
    # put it back for the tests that follow
    back = client.put(
        "/api/setup/operating-profile",
        json={"profile": "manufacturing_erp_orders", "reason": "eval done"},
        headers=admin,
    )
    assert back.status_code == 200
