"""Demand files and connected feeds drive the same Autopilot freshness check."""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_demand_import import _write
from test_demand_import import dataset as dataset
from test_ui_api import _receive_json

from p2p.agents import autopilot, autopilot_feedback
from p2p.erp import freshness, sync
from p2p.formulas.calendar import business_now
from p2p.main import app
from p2p.masters.importer import import_masters
from p2p.platform import audit, company_state, routing, tenants, users
from p2p.platform.sod import user
from p2p.platform.tokens import create_access_token
from p2p.requests import demand, jobs

client = TestClient(app)


@dataclass
class DemandCompany:
    slug: str
    db: Session
    store: int
    planner: int
    folder: Path
    now: datetime

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {create_access_token(self.store, self.slug, 'Store')}"}

    def load(self) -> demand.DemandReport:
        report = demand.import_demand(self.db, self.folder, actor=user(self.store), tenant=self.slug)
        assert not report.rejected
        return report


@pytest.fixture
def company(control_db: str, dataset: Path, tmp_path: Path) -> Iterator[DemandCompany]:
    slug = "apd" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    now = business_now()
    with Session(routing.engine_for(slug)) as db:
        assert not import_masters(db, dataset).rejected
        db.execute(text("update autopilot_policy_version set enabled = true where revision = 1"))
        db.execute(
            text("""
            insert into stock_opening (item_code, location_code, qty, unit_cost, as_of)
            values ('RM-01', 'PLT-CKN', 10000, 650, :day), ('RM-06', 'PLT-CKN', 10000, 38, :day)
            on conflict (item_code, location_code) do update set qty = excluded.qty, as_of = excluded.as_of
        """),
            {"day": now.date()},
        )
        db.commit()
        store = users.create_user(slug, f"store-{slug}@test.example", "synthetic password", "Storekeeper", "Store")
        planner = users.create_user(slug, f"plan-{slug}@test.example", "synthetic password", "Prasad Kale", "Planner")
        _write(
            tmp_path / "production_order.csv",
            ["order_no", "product_code", "qty", "need_by", "location_code"],
            [["MO-3", "FG-01", "1", "2026-12-05", "PLT-CKN"]],
        )
        _write(
            tmp_path / "production_order_line.csv",
            ["order_no", "item_code", "qty"],
            [["MO-3", "RM-01", "1"], ["MO-3", "RM-06", "1"]],
        )
        yield DemandCompany(slug, db, store, planner, tmp_path, now)


@pytest.fixture
def held_order(company: DemandCompany, monkeypatch: pytest.MonkeyPatch) -> DemandCompany:
    _load_old_demand(company, monkeypatch)
    return company


def _load_old_demand(company: DemandCompany, monkeypatch: pytest.MonkeyPatch) -> None:
    # The original files are already out of date when the first planning evaluation runs.
    clocks = iter([company.now - timedelta(hours=49), company.now])
    with monkeypatch.context() as old_load:
        old_load.setattr(demand, "business_now", lambda: next(clocks))
        company.load()
    assert company.db.execute(text("select status from autopilot_demand_line order by id")).scalars().all() == [
        "held",
        "held",
    ]


def test_file_only_company_loads_production_orders_passes_freshness_and_reaches_store_check(
    company: DemandCompany,
) -> None:
    # Given a company with no connection, when the storekeeper uploads the order and components
    assert not company.db.execute(text("select id from erp_connection")).first()
    # demand files load only once the company is out of setup
    company_state.move(
        company.slug, "live", actor=audit.SYSTEM, reason="Test live demand imports", path="demo", db=company.db
    )
    company.db.commit()
    for kind in ("production_order", "production_order_line"):
        path = company.folder / f"{kind}.csv"
        response = client.post(
            f"/api/demand/import/{kind}",
            headers=company.headers,
            files={"file": (path.name, path.read_bytes(), "text/csv")},
        )
        assert response.status_code == 200, response.text
        assert not response.json()["rejected"]

    # Then the gate has file timestamps for both feeds and both lines are on the store check (in a live company the
    # storekeeper's confirmation may already be given by Autopilot).
    decisions = company.db.execute(
        text("select decision, checks from autopilot_log where action = 'request.create' order by id")
    ).all()
    assert len(decisions) == 2
    for decision, checks in decisions:
        check = next(c for c in checks if c["code"] == "stale_data")
        assert decision == "allow" and check["status"] == "pass"
        assert {f["entity"] for f in check["evidence"]["freshness"]} == {"production_plan", "production_order_line"}
    for entity in ("production_plan", "production_order_line"):
        assert freshness.state(company.db, entity, company.now).last_synced_at == company.now

    assert (
        company.db.execute(
            text(
                "select count(*) from stock_check_line l join stock_check s on s.id = l.check_id "
                "where s.status in ('proposed', 'confirmed')"
            )
        ).scalar_one()
        == 2
    )


def test_connected_erp_feed_is_fresh_at_48_hours_and_stops_one_second_later(company: DemandCompany) -> None:
    # Given the company receives production orders from the connector and has no component feed
    exported = company.now - timedelta(hours=48)
    folder = company.folder / "erp"
    folder.mkdir()
    (folder / "production_plan.csv").write_bytes((company.folder / "production_order.csv").read_bytes())
    connection = sync.set_connection(
        company.db, user(company.store), tenant=company.slug, kind="simulated",
        config={"dataset": str(company.folder), "enabled_entities": ["production_plan"], "exported_at": exported.isoformat()},
    )  # fmt: skip
    required = freshness.required_entities(company.db, ["production_plan", "production_order_line"])
    assert required == ["production_plan"]
    assert autopilot.freshness_facts(company.db, required, now=company.now)[0]["stale"]
    result = sync.sync(company.db, user(company.store), tenant=company.slug, connection_id=connection, now=company.now)
    assert result["status"] == "complete", result

    # When the gate reads the same feed at the exact boundary and one second later
    outcomes = []
    for now in (company.now, company.now + timedelta(seconds=1)):
        outcomes.append(autopilot.may_do(
            company.db, company.slug, "request.create", "production_order:MO-3:RM-01",
            subject={"type": "autopilot_demand_line", "ref": "1", "version": 1, "location": "PLT-CKN"},
            facts={"source_kind": "erp_mrp", "erp_entities": required, "duplicates": [],
                   "rules": [{"resolved": True, "ref": "need_check", "version": 1}]},
            now=now, attempt_key=now.isoformat(),
        ))  # fmt: skip
    # Then equality is allowed and the later attempt stops on freshness.
    assert outcomes[0].allowed
    assert outcomes[1].outcome == "stop" and outcomes[1].reason_code == "stale_data"


def test_held_lines_resume_after_a_fresh_import_without_new_demand_rows(held_order: DemandCompany) -> None:
    # Given two lines held from a previous upload, when the unchanged ERP files arrive again
    report = held_order.load()
    assert report.rows_loaded == 0 and report.already_loaded == 3
    assert report.material_requests == []

    # Then the old lines pass the gate, their task closes and both reach a store check.
    assert held_order.db.execute(text("select status from autopilot_demand_line order by id")).scalars().all() == [
        "submitted",
        "submitted",
    ]
    assert held_order.db.execute(text("select status from task where kind = 'autopilot_stop'")).scalars().all() == [
        "done"
    ]
    assert held_order.db.execute(text("select count(*) from stock_check_line")).scalar_one() == 2


def test_an_existing_file_hold_resumes_on_the_next_evaluation_without_an_upload(
    company: DemandCompany, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given the old gate held a recent upload because it saw no connector observation
    with monkeypatch.context() as legacy:
        legacy.setattr(
            autopilot,
            "freshness_facts",
            lambda db, entities, *, now: [
                {"entity": e, "required": True, "last_synced_at": None, "threshold_hours": 48, "stale": True}
                for e in entities
            ],
        )
        company.load()
    assert (
        company.db.execute(text("select count(*) from autopilot_demand_line where status = 'held'")).scalar_one() == 2
    )

    # When the next scheduled check reads the existing import history, both lines proceed without another upload.
    result = jobs.run_check(company.db, company.slug, now=company.now)
    assert result is not None and [c["order_no"] for c in result.checks] == ["MO-3"]
    assert company.db.execute(text("select count(*) from demand_import")).scalar_one() == 1
    assert (
        company.db.execute(text("select count(*) from autopilot_demand_line where status = 'submitted'")).scalar_one()
        == 2
    )


def test_store_check_reports_held_lines_with_the_reason_owner_and_case(held_order: DemandCompany) -> None:
    # Given an order held by Autopilot, when the storekeeper runs the store check
    response = client.post("/api/material-requests/check", headers=held_order.headers, json={})
    assert response.status_code == 200, response.text
    assert response.json()["proposals"] == []

    # Then they see which lines are held, why, and who is fixing it, with a linkable case.
    (hold,) = response.json()["held"]
    assert (
        hold["message"] == "2 lines of MO-3 are held by an automated action: ERP data not fresh. Planner: Prasad Kale."
    )
    case = client.get(
        "/api/material-requests/autopilot-hold", headers=held_order.headers, params={"case_key": hold["case_key"]}
    )
    assert case.status_code == 200 and case.json() == hold


def test_stale_order_opens_one_task_with_document_and_item_in_plain_words(held_order: DemandCompany) -> None:
    # Given two stale lines of the same order, its one task names the document and the first item in plain words.
    (task,) = held_order.db.execute(
        text("select title, assignee from task where kind = 'autopilot_stop' and status = 'open'")
    ).all()
    assert task.assignee == held_order.planner
    assert (
        task.title == "MO-3 · Motor body casting 1 HP: ERP data not fresh. Load or sync the ERP data, then it goes on."
    )


def test_autopilot_hold_notifies_the_uploader_and_scoped_queue_and_links_to_its_checks(
    company: DemandCompany, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given two additional storekeepers, only one of whom covers the order's plant
    chakan = users.create_user(company.slug, "chakan@test.example", "synthetic password", "Chakan Store", "Requester")
    sanand = users.create_user(company.slug, "sanand@test.example", "synthetic password", "Sanand Store", "Requester")
    users.grant_role(company.slug, chakan, "Store", location="PLT-CKN")
    users.grant_role(company.slug, sanand, "Store", location="PLT-SND")

    # When the ERP upload stops and the same order is evaluated again
    token = company.headers["Authorization"].removeprefix("Bearer ")
    with client.websocket_connect(f"/ws/notifications?token={token}") as socket:
        _load_old_demand(company, monkeypatch)
        jobs.run_check(company.db, company.slug, now=company.now)
        assert (
            company.db.execute(
                text("select 1 from notification where kind = 'autopilot_stop' and user_id = :store"),
                {"store": company.store},
            ).scalar_one()
            == 1
        )
        pushed = _receive_json(socket, 30)

    # Then each relevant person gets one grouped notice, and Track shows the held lines and failed check.
    notices = company.db.execute(
        text("select user_id, title, link from notification where kind = 'autopilot_stop'")
    ).all()
    assert {r.user_id for r in notices} == {company.store, company.planner, chakan}
    assert len(notices) == 3
    assert {r.title for r in notices} == {"Automated action held 2 lines of MO-3: ERP data not fresh"}
    notice = client.get("/api/notifications", headers=company.headers, params={"type": "autopilot_stop"}).json()[0]
    assert notice["link"] == notices[0].link
    assert pushed["id"] == notice["id"] and pushed["link"] == notice["link"]
    number = notice["link"].removeprefix("#/track/")
    response = client.get("/api/track", headers=company.headers, params={"no": number, "activity": True})
    assert response.status_code == 200, response.text
    track = response.json()
    (group,) = track["line_groups"]
    assert (group["order_no"], group["state"], group["reason"], len(group["lines"])) == (
        "MO-3",
        "Held",
        "ERP data not fresh",
        2,
    )
    assert any(
        entry.get("action") == "demand.import" and entry["actor"] == "Storekeeper" for entry in track["activity"]
    )
    assert any(
        entry["actor"] == "Autopilot"
        and any(
            check["code"] == "stale_data" and check["status"] == "fail" and check["evidence"]["freshness"]
            for check in entry["decision"]["checks"]
        )
        for entry in track["activity"]
        if "decision" in entry
    )


def test_autopilot_stock_action_reaches_the_bell_and_stays_in_its_company(held_order: DemandCompany) -> None:
    # Given held demand, when fresh files arrive and Autopilot covers both lines from stock
    held_order.load()
    result = client.get("/api/notifications", headers=held_order.headers, params={"type": "autopilot_progress"})

    # Then the uploader has an activity link and the same URL and bell reveal nothing to another company.
    assert result.status_code == 200, result.text
    (notice,) = result.json()
    assert notice["message"] == "Automated action covered 2 lines of MO-3 from stock"
    number = notice["link"].removeprefix("#/track/")
    track = client.get("/api/track", headers=held_order.headers, params={"no": number, "activity": True}).json()
    assert [(group["state"], len(group["lines"])) for group in track["line_groups"]] == [("Covered by stock", 2)]
    other = "apd" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    other_store = users.create_user(other, "other@test.example", "synthetic password", "Other company", "Store")
    headers = {"Authorization": f"Bearer {create_access_token(other_store, other, 'Store')}"}
    assert client.get("/api/notifications", headers=headers, params={"type": "autopilot_progress"}).json() == []
    assert client.get("/api/track", headers=headers, params={"no": number, "activity": True}).status_code == 404
    with pytest.raises(ValueError, match="named company"):
        autopilot_feedback.record(held_order.db, other, "po", "PO-1", "Synthetic notice")
