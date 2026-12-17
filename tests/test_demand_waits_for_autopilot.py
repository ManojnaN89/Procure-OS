"""Demand that arrives while Autopilot is off is explained, and planned when Autopilot is switched on."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_autopilot_demand_freshness import DemandCompany, company  # noqa: F401 - fixture
from test_demand_import import dataset as dataset  # noqa: F401 - fixture

from p2p.formulas.calendar import business_today
from p2p.main import app
from p2p.platform import users
from p2p.platform.tokens import create_access_token
from p2p.requests import demand_list, jobs

client = TestClient(app)


def _admin_headers(c: DemandCompany) -> dict[str, str]:
    admin = users.create_user(c.slug, f"admin-{c.slug}@test.example", "synthetic password", "An Admin", "Admin")
    return {"Authorization": f"Bearer {create_access_token(admin, c.slug, 'Admin')}"}


def _statuses(c: DemandCompany) -> list[str]:
    return list(c.db.execute(text("select status from autopilot_demand_line order by id")).scalars())


def _policy() -> dict[str, object]:
    return {
        "expected_revision": 1, "effective_from": business_today().isoformat(), "reason": "Switch on", "enabled": True,
        "trial_mode": False, "autopilot_limit": "50000.00", "daily_cap_count": 20, "daily_cap_value": "500000.00",
        "undo_minutes": 120, "price_check_pct": "10", "duplicate_window_days": 14, "mrp_mode": "erp",
        "request_mode": "local", "po_mode": "local", "receipt_mode": "local", "invoice_mode": "local",
    }  # fmt: skip


def test_demand_loaded_while_autopilot_is_off_says_so_and_is_planned_when_it_is_switched_on(
    company: DemandCompany,  # noqa: F811
) -> None:
    # Given Autopilot is off and the ERP's demand is loaded
    company.db.execute(text("update autopilot_policy_version set enabled = false where revision = 1"))
    company.db.commit()
    company.load()
    assert set(_statuses(company)) == {"pending"}

    # Then the demand screen's list says Autopilot is off and gives each waiting line the reason
    page = client.get("/api/demand-lines", headers=company.headers).json()
    assert page["autopilot_mode"] == "off"
    assert page["entries"] and all("Autopilot is off" in e["waiting_reason"] for e in page["entries"])

    # When the administrator publishes the policy as enabled
    policy = _policy()
    done = client.put("/api/setup/autopilot", headers=_admin_headers(company), json=policy)
    assert done.status_code == 200, done.text

    # Then the waiting demand is planned at once, each line with a decision, and nothing says it waits any more
    company.db.expire_all()
    assert "pending" not in _statuses(company)
    assert company.db.execute(text("select count(*) from autopilot_log where action = 'request.create'")).scalar_one()
    page = client.get("/api/demand-lines", headers=company.headers).json()
    assert page["autopilot_mode"] == "on"
    assert all(e["waiting_reason"] is None for e in page["entries"])


def test_a_failed_planning_of_waiting_demand_does_not_turn_a_saved_policy_into_an_error_and_the_daily_run_plans_it(
    company: DemandCompany,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given waiting demand while Autopilot is off, and planning it right after the save fails
    company.db.execute(text("update autopilot_policy_version set enabled = false where revision = 1"))
    company.db.commit()
    company.load()
    real = demand_list.resume_waiting

    def broken(*_a: object, **_k: object) -> list[str]:
        raise RuntimeError("planning failed")

    monkeypatch.setattr(demand_list, "resume_waiting", broken)

    # When the administrator publishes the policy as enabled
    done = client.put("/api/setup/autopilot", headers=_admin_headers(company), json=_policy())

    # Then the policy is saved and the answer says the waiting demand is left for the next run
    assert done.status_code == 200, done.text
    assert "next run" in done.json()["waiting_demand"]
    company.db.expire_all()
    latest = text("select enabled from autopilot_policy_version order by revision desc limit 1")
    assert company.db.execute(latest).scalar_one()
    assert "pending" in _statuses(company)

    # And the daily store check plans it
    monkeypatch.setattr(demand_list, "resume_waiting", real)
    jobs.run_check(company.db, company.slug)
    company.db.expire_all()
    assert "pending" not in _statuses(company)
