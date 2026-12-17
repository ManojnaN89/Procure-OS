"""Autopilot settings take effect by business date and stay in their own company."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approvals import _org
from test_company_setup import Setup

from p2p.agents import autopilot, autopilot_policy
from p2p.platform import audit, autopilot_api, routing, setting_changes, tenants

NOW = datetime(2026, 11, 6, 4, tzinfo=UTC)
TODAY = NOW.date()
app = FastAPI()
app.include_router(autopilot_api.router)
client = TestClient(app)
SETUP = "/api/setup/autopilot"
LOG = "/api/autopilot/log"


def values(**changes):
    return {
        "enabled": True,
        "trial_mode": False,
        "autopilot_limit": "50000.00",
        "daily_cap_count": 20,
        "daily_cap_value": "500000.00",
        "undo_minutes": 120,
        "price_check_pct": "10",
        "duplicate_window_days": 14,
        "mrp_mode": "erp",
        "request_mode": "local",
        "po_mode": "local",
        "receipt_mode": "local",
        "invoice_mode": "local",
        **changes,
    }


def edit(**changes):
    return {
        "expected_revision": 1,
        "effective_from": TODAY.isoformat(),
        "reason": "Synthetic policy edit",
        **values(**changes),
    }


def policy(**changes):
    return autopilot_policy.Policy(
        id=1,
        revision=1,
        effective_from=TODAY,
        created_at=NOW,
        created_by="test",
        reason="Fixtures",
        **values(**changes),
    )


@pytest.fixture
def made_company(control_db):
    sessions = []

    def make():
        slug = "ap" + uuid4().hex[:9]
        assert tenants.create_tenant(slug, load_reference=False).ok
        session = Session(routing.engine_for(slug))
        sessions.append(session)
        session.info["slug"], session.info["sfx"] = slug, uuid4().hex[:6]
        _org(session, session.info["sfx"])
        session.execute(
            text(
                "insert into approver_role (role, source, value) values ('director', 'designation', 'Managing Director') on conflict (role) do update set source = excluded.source, value = excluded.value"
            )
        )
        session.commit()
        return Setup(session)

    yield make
    for session in sessions:
        session.close()
    routing.clear_engine_cache()


@pytest.fixture
def company(made_company, settings_hook):
    return made_company()


@pytest.fixture
def settings_hook(monkeypatch):
    seen = []

    def record_applied(db, actor, *, tenant, area, key, old, new, reason):
        seen.append((tenant, old, new, reason))
        audit.record(db, actor, "setup.autopilot", area, key, before=old, after=new, reason=reason)
        return len(seen)

    monkeypatch.setattr(setting_changes, "record_applied", record_applied, raising=False)
    return seen


def activate(company, **changes):
    response = client.put(SETUP, headers=company.a, json=edit(**changes))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(
    "bad",
    [
        {"autopilot_limit": "50000.001"},
        {"daily_cap_value": 500000.0},
        {"price_check_pct": "100.01"},
        {"price_check_pct": "NaN"},
        {"daily_cap_count": -1},
        {"undo_minutes": -1},
        {"duplicate_window_days": -1},
        {"mrp_mode": "hybrid"},
        {"reason": "  "},
    ],
)
def test_pure_policy_rejects_invalid_settings(bad):
    # Given a complete policy with one invalid value
    body = edit(**bad)
    # When the policy is validated, then it is refused.
    with pytest.raises(ValidationError):
        autopilot_policy.PolicyEdit.model_validate(body)


def test_pure_business_day_changes_at_midnight_in_india():
    # Given the last UTC instant before the company's next business date
    instant = datetime(2026, 11, 5, 18, 29, 59, 999999, tzinfo=UTC)
    # When converting both sides of midnight, then the full timestamp precision determines the day.
    assert autopilot_policy.business_date(instant) == TODAY - timedelta(days=1)
    assert autopilot_policy.business_date(instant + timedelta(microseconds=1)) == TODAY


def test_new_company_starts_off_and_admins_can_publish_and_read_history(company, settings_hook):
    # Given a new company and a complete activation on the current business date
    before = client.get(SETUP, headers=company.a).json()
    assert before["revision"] == 1 and before["policy"]["enabled"] is False
    assert before["policy"]["trial_mode"] is False
    # When the administrator publishes two versions for the same date
    first = activate(company)
    second = activate(company, expected_revision=2, undo_minutes=0)
    effective = client.get(SETUP, headers=company.a).json()
    # Then the higher revision wins, and history and audit retain both.
    assert (first["revision"], second["revision"], effective["revision"]) == (2, 3, 3)
    assert effective["policy"]["autopilot_limit"] == "50000.00"
    assert effective["policy"]["undo_minutes"] == 0
    assert [row["revision"] for row in effective["versions"]] == [3, 2, 1]
    assert len(settings_hook) == 2
    assert company.db.execute(text("select count(*) from audit_event where action = 'setup.autopilot'")).scalar() == 2


def test_future_policy_is_effective_on_its_date_and_switch_off_supersedes_it(company):
    # Given an enabled policy and a planned higher limit
    activate(company)
    future = (TODAY + timedelta(days=10)).isoformat()
    activate(company, expected_revision=2, effective_from=future, autopilot_limit="100000.00")
    # When reading on either side of the effective date
    assert client.get(SETUP, headers=company.a).json()["revision"] == 2
    assert client.get(SETUP, headers=company.a, params={"on": future}).json()["revision"] == 3
    # Then switching off today also holds the earlier scheduled activation.
    activate(company, expected_revision=3, enabled=False)
    assert client.get(SETUP, headers=company.a, params={"on": future}).json()["policy"]["enabled"] is False


def test_settings_permissions_stale_edits_and_backdated_versions_are_refused(company, settings_hook):
    # Given one applied version and a buyer without the settings grant
    activate(company)
    buyer = company.h(company.buyer, "Buyer")
    # When editing without permission, with an old revision, or with an invalid date
    assert client.get(SETUP, headers=buyer).status_code == 403
    assert client.put(SETUP, headers=buyer, json=edit()).status_code == 403
    assert client.put(SETUP, headers=company.a, json=edit()).status_code == 409
    for enabled, day in ((True, TODAY - timedelta(days=1)), (False, TODAY + timedelta(days=1))):
        response = client.put(
            SETUP, headers=company.a, json=edit(expected_revision=2, enabled=enabled, effective_from=str(day))
        )
        assert response.status_code == 422
    # Then none of those requests creates a settings change.
    assert len(settings_hook) == 1


def test_tenant_a_never_reads_tenant_b_policy_or_decision_rows(made_company, settings_hook):
    # Given two companies with different policy values and a private case in the second
    apex, birch = made_company(), made_company()
    activate(apex)
    activate(
        birch,
        autopilot_limit="100000.00",
        daily_cap_count=10,
        daily_cap_value="200000.00",
        undo_minutes=60,
        price_check_pct="5",
    )
    private = autopilot.may_do(
        birch.db,
        birch.slug,
        "request.create",
        "birch-only",
        subject={"type": "pr", "ref": "PR-1", "version": 1},
        facts={"source_kind": "manual", "duplicates": []},
        now=NOW,
        attempt_key="v1",
    )
    birch.db.commit()
    # When looking for the private case and a tenant override with Apex's login
    apex_log = client.get(LOG, headers=apex.a, params={"case_key": "birch-only", "tenant": birch.slug})
    apex_policy = client.get(SETUP, headers=apex.a, params={"tenant": birch.slug}).json()["policy"]
    birch_log = client.get(LOG, headers=birch.a, params={"case_key": "birch-only"}).json()
    # Then the login decides the tenant, even when those IDs and parameters are supplied.
    assert apex_log.json() == {"entries": [], "next_after_id": None}
    assert Decimal(apex_policy["autopilot_limit"]) == Decimal("50000.00")
    assert birch_log["entries"][0]["id"] == private.log_id
    with pytest.raises(ValueError, match="named company"):
        autopilot.log_page(apex.db, birch.slug, apex.admin, case_key=None, action=None, after_id=0, limit=10)
