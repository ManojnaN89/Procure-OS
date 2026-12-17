"""Control changes apply at once (D60): an administrator with the permission changes a policy, a rule, automation, a
role or a limit in one action. The change is in the setup history and the audit log, and a short email to the director
is queued in the same transaction, keyed by the change. Nobody changes their own access, an identical change does
nothing, and the old maker-checker proposals are retired: never listed as waiting and never run."""

import json

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_approvals import PASSWORD, db  # noqa: F401 - the fixture
from test_company_setup import Setup, s  # noqa: F401 - the fixture

from p2p.agents import autonomy
from p2p.main import app
from p2p.platform import audit, proposals, setting_changes
from p2p.platform.sod import user

client = TestClient(app)


def _stored(s: Setup, key: str) -> str | None:
    s.db.expire_all()
    return s.db.execute(text("select value from org_setting where key = :k"), {"k": key}).scalar()


def _mails(s: Setup) -> list[dict]:
    s.db.expire_all()
    rows = s.db.execute(
        text(
            "select to_addr, subject, body_text, linked_id from email_message where linked_type = 'setup_change' "
            "order by id"
        )
    ).mappings()
    return [dict(r) for r in rows]


def _director_email(s: Setup) -> str:
    return f"dir{s.db.info['sfx']}@x.example"  # U1, the managing director of the test organisation


def test_a_policy_change_applies_at_once_with_history_audit_and_one_email_to_the_director(s: Setup) -> None:  # noqa: F811
    r = client.put("/api/setup/policies/budget_policy", json={"value": "block", "reason": "Tighter"}, headers=s.a)

    assert r.status_code == 200, r.text
    got = r.json()
    assert (got["status"], got["area"], got["key"]) == ("applied", "policy", "budget_policy")
    assert (got["old"], got["new"]) == ({"value": "warn"}, {"value": "block"})
    assert _stored(s, "budget_policy") == "block"
    (change,) = s.changes("policy", "budget_policy")
    assert change["by_user"] == str(s.admin) and change["reason"] == "Tighter"
    s.db.expire_all()
    history_id = s.db.execute(text("select max(id) from setup_change")).scalar_one()
    assert got["change_id"] == history_id
    assert (
        s.db.execute(
            text("select count(*) from audit_event where action = 'setup.policy' and entity_id = 'budget_policy'")
        ).scalar_one()
        == 1
    )
    (mail,) = _mails(s)
    assert mail["to_addr"] == _director_email(s) and mail["linked_id"] == str(history_id)
    assert "budget_policy" in mail["subject"]
    for words in ("An Admin changed policy budget_policy", "From: warn", "To: block", "Reason: Tighter"):
        assert words in mail["body_text"]
    assert client.get("/api/setup/pending", headers=s.a).json() == []


def test_the_same_change_again_is_unchanged_and_sends_nothing(s: Setup) -> None:  # noqa: F811
    body = {"value": "block", "reason": "Tighter"}
    assert client.put("/api/setup/policies/budget_policy", json=body, headers=s.a).json()["status"] == "applied"

    again = client.put("/api/setup/policies/budget_policy", json=body, headers=s.a2)

    assert again.status_code == 200 and again.json()["status"] == "unchanged" and again.json()["change_id"] is None
    assert len(s.changes("policy", "budget_policy")) == 1 and len(_mails(s)) == 1


def test_a_refused_change_writes_nothing_and_sends_nothing(s: Setup) -> None:  # noqa: F811
    blank = client.put("/api/setup/policies/budget_policy", json={"value": "block", "reason": " "}, headers=s.a)
    nonsense = client.put("/api/setup/policies/budget_policy", json={"value": "maybe", "reason": "x"}, headers=s.a)
    buyer = client.put(
        "/api/setup/policies/budget_policy", json={"value": "block", "reason": "x"}, headers=s.h(s.buyer, "Buyer")
    )

    assert (blank.status_code, nonsense.status_code, buyer.status_code) == (422, 422, 403)
    assert s.changes() == [] and _mails(s) == [] and _stored(s, "budget_policy") is None


def test_the_service_refuses_without_the_permission_or_a_reason_even_when_called_directly(s: Setup) -> None:  # noqa: F811
    with pytest.raises(HTTPException) as no_permission:
        setting_changes.submit(s.db, user(s.buyer), "policy", {"key": "budget_policy", "value": "block"}, "x")
    with pytest.raises(HTTPException) as no_reason:
        setting_changes.submit(s.db, user(s.admin), "policy", {"key": "budget_policy", "value": "block"}, "")

    assert (no_permission.value.status_code, no_reason.value.status_code) == (403, 422)
    assert s.changes() == [] and _mails(s) == []


def test_several_tolerance_values_apply_together_with_one_email(s: Setup) -> None:  # noqa: F811
    s.db.expire_all()
    versions = s.db.execute(text("select count(*) from tolerance_version")).scalar_one()
    values = [{"key": "price_pct", "value": "9"}, {"key": "qty_pct", "value": "4"}]

    r = client.put("/api/setup/tolerances", json={"values": values, "reason": "Season"}, headers=s.a)

    assert r.status_code == 200 and r.json()["status"] == "applied", r.text
    s.db.expire_all()
    latest = s.db.execute(text("select max(version) from tolerance_version")).scalar_one()
    got = dict(
        s.db.execute(
            text("select key, value from tolerance where version = :v and key in ('price_pct', 'qty_pct')"),
            {"v": latest},
        ).all()
    )
    assert s.db.execute(text("select count(*) from tolerance_version")).scalar_one() == versions + 1
    assert {k: float(v) for k, v in got.items()} == {"price_pct": 9.0, "qty_pct": 4.0}
    assert {c["key"] for c in s.changes("tolerance")} == {"price_pct:ANY", "qty_pct:ANY"}
    (mail,) = _mails(s)
    assert mail["linked_id"] == str(r.json()["change_id"])


def test_stopping_and_starting_automation_both_apply_at_once(s: Setup) -> None:  # noqa: F811
    on = client.put("/api/setup/automation-kill-switch", json={"on": True, "reason": "Wrong emails"}, headers=s.a)

    assert on.status_code == 200 and on.json() == {"kill_switch": True}
    assert autonomy.gate(s.db, "rfq.send", value=None, confidence=1.0).allowed is False

    off = client.put("/api/setup/automation-kill-switch", json={"on": False, "reason": "Fixed"}, headers=s.a)

    assert off.status_code == 200 and off.json()["status"] == "applied"
    s.db.expire_all()
    assert s.db.execute(text("select kill_switch from autonomy_global where id = 1")).scalar_one() is False
    assert [c["new_value"] for c in s.changes("automation", "kill_switch")] == [{"on": True}, {"on": False}]
    assert len(_mails(s)) == 2


def test_rules_automation_roles_and_limits_all_apply_at_once(s: Setup) -> None:  # noqa: F811
    writes = [
        ("put", "/api/setup/automation/rfq.award", {"level": "auto", "reason": "Clear winners"}),
        ("put", "/api/setup/roles/Buyer", {"permissions": ["rfq.send"], "reason": "Narrower"}),
        ("put", f"/api/setup/people/{s.approver}/limits", {"document": "po", "max_value": "5", "reason": "Up"}),
        ("post", f"/api/setup/people/{s.buyer}/roles", {"role": "Store", "reason": "Cover"}),
        ("put", "/api/setup/approvers/owner", {"source": "requester_manager", "reason": "New role"}),
        ("put", "/api/setup/departments/PUR/head", {"person_code": "U2", "reason": "New head"}),
    ]
    for verb, path, body in writes:
        r = getattr(client, verb)(path, json=body, headers=s.a)
        assert r.status_code == 200 and r.json()["status"] == "applied", (path, r.text)

    assert len(s.changes()) == len(writes) and len(_mails(s)) == len(writes)
    s.db.expire_all()
    assert s.db.execute(text("select level from autonomy_setting where decision_type = 'rfq.award'")).scalar() == "auto"
    assert s.db.execute(text("select count(*) from user_limit where user_id = :u"), {"u": s.approver}).scalar() == 1


def test_a_future_version_is_saved_at_once_and_governs_from_its_date(s: Setup) -> None:  # noqa: F811
    r = client.post(
        "/api/setup/touchless",
        json={"price_pct": "1", "effective_from": "2030-01-01", "reason": "Tighter"},
        headers=s.a,
    )

    assert r.status_code == 200 and r.json()["status"] == "applied", r.text
    s.db.expire_all()
    starts = [str(d) for (d,) in s.db.execute(text("select effective_from from touchless_rule order by version"))]
    assert starts[-1] == "2030-01-01"
    assert "Effective from: 2030-01-01" in _mails(s)[0]["body_text"]


def test_nobody_changes_their_own_roles_or_limits(s: Setup) -> None:  # noqa: F811
    own_role = client.post(f"/api/setup/people/{s.admin}/roles", json={"role": "Store", "reason": "x"}, headers=s.a)
    own_limit = client.put(
        f"/api/setup/people/{s.admin}/limits", json={"document": "po", "max_value": "5", "reason": "x"}, headers=s.a
    )

    assert (own_role.status_code, own_limit.status_code) == (403, 403)
    other = client.post(f"/api/setup/people/{s.admin2}/roles", json={"role": "Store", "reason": "Cover"}, headers=s.a)
    assert other.status_code == 200
    assert [c["new_value"]["role"] for c in s.changes("role_grant", str(s.admin2))] == ["Store"]


def test_deactivating_a_person_applies_at_once(s: Setup) -> None:  # noqa: F811
    email = f"buyer{s.db.info['sfx']}@x.example"
    r = client.post(f"/api/setup/people/{s.buyer}/active", json={"active": False, "reason": "Left"}, headers=s.a)

    assert r.status_code == 200 and (r.json()["old"], r.json()["new"]) == ({"active": True}, {"active": False})
    assert client.post("/api/auth/login", json={"email": email, "password": PASSWORD}).status_code in (401, 403)
    (change,) = s.changes("person", str(s.buyer))
    assert (change["by_user"], change["new_value"]) == (str(s.admin), {"active": False})
    again = client.post(f"/api/setup/people/{s.buyer}/active", json={"active": False, "reason": "x"}, headers=s.a)
    assert again.status_code == 409  # already inactive
    own = client.post(f"/api/setup/people/{s.admin}/active", json={"active": False, "reason": "x"}, headers=s.a)
    assert own.status_code == 409 and "yourself" in own.json()["detail"]


def test_changing_a_persons_manager_applies_at_once_and_is_still_checked(s: Setup) -> None:  # noqa: F811
    r = client.put(f"/api/setup/people/{s.keeper}/manager", json={"manager_code": "U5", "reason": "Moved"}, headers=s.a)

    assert r.status_code == 200 and r.json()["new"] == {"manager_code": "U5"}
    assert [c["new_value"] for c in s.changes("manager", "U4")] == [{"manager_code": "U5"}]
    bad = client.put(f"/api/setup/people/{s.keeper}/manager", json={"manager_code": "U4", "reason": "x"}, headers=s.a)
    assert bad.status_code == 422


def test_the_history_shows_each_change_with_no_second_approver_and_its_email(s: Setup) -> None:  # noqa: F811
    client.put("/api/setup/policies/budget_policy", json={"value": "block", "reason": "Tighter"}, headers=s.a)

    (policy,) = client.get("/api/setup/changes", headers=s.a).json()

    assert (policy["area"], policy["by_name"], policy["approved_by"]) == ("policy", "An Admin", None)
    assert policy["notice"] == "queued" and policy["notice_problem"] is None


def test_with_no_director_the_change_applies_and_its_email_waits_until_one_is_set_up(s: Setup) -> None:  # noqa: F811
    s.db.execute(text("update org_user set active = false where code = 'U1'"))
    s.db.commit()

    r = client.put("/api/setup/policies/budget_policy", json={"value": "block", "reason": "Tighter"}, headers=s.a)

    assert r.json()["status"] == "applied" and _stored(s, "budget_policy") == "block"
    (row,) = client.get("/api/setup/changes", headers=s.a).json()
    assert row["notice"] == "no_director" and "active contact" in row["notice_problem"]
    assert _mails(s) == []

    s.db.execute(text("update org_user set active = true where code = 'U1'"))
    s.db.commit()
    assert setting_changes.retry_notices(s.db, s.slug) == 1

    (mail,) = _mails(s)
    assert mail["linked_id"] == str(r.json()["change_id"]) and mail["to_addr"] == _director_email(s)
    assert len(s.changes()) == 1  # the same change, not a second edit
    assert setting_changes.retry_notices(s.db, s.slug) == 0


def test_record_applied_joins_the_callers_transaction(s: Setup) -> None:  # noqa: F811
    change_id = setting_changes.record_applied(
        s.db, user(s.admin), tenant=s.slug, area="autopilot", key="limit", old="1000", new="2000", reason="Pilot"
    )
    s.db.rollback()  # the caller's write failed: neither the history row nor the email stays

    assert s.changes() == [] and _mails(s) == []

    change_id = setting_changes.record_applied(
        s.db, user(s.admin), tenant=s.slug, area="autopilot", key="limit", old="1000", new="2000", reason="Pilot"
    )
    s.db.commit()
    assert [c["key"] for c in s.changes("autopilot")] == ["limit"] and _mails(s)[0]["linked_id"] == str(change_id)
    s.db.expire_all()
    assert s.db.execute(text("select count(*) from audit_event where action = 'setup.autopilot'")).scalar_one() == 1


def test_an_old_maker_checker_proposal_is_retired_and_never_runs(s: Setup) -> None:  # noqa: F811
    payload = {"kind": "policy", "args": {"key": "budget_policy", "value": "block"}, "reason": "old", "area": "policy"}
    pid = int(
        s.db.execute(
            text(
                "insert into proposal (action, summary, payload, proposed_by_type, proposed_by_id, risk, "
                "required_permission, status) values ('setup.change', 'old change', cast(:p as jsonb), 'user', :u, "
                "'high', 'admin.settings', 'pending') returning id"
            ),
            {"p": json.dumps(payload), "u": str(s.admin)},
        ).scalar_one()
    )
    s.db.commit()

    late = client.post(f"/api/admin/proposals/{pid}/approve", json={}, headers=s.a2)

    assert late.status_code == 409 and "retired" in late.json()["detail"]
    assert _stored(s, "budget_policy") is None and s.changes() == []
    assert client.get("/api/setup/pending", headers=s.a2).json() == []
    with pytest.raises(proposals.RetiredError):
        proposals.propose(
            s.db, user(s.admin), action=setting_changes.ACTION, summary="x", payload={}, required_permission="x"
        )


def test_a_new_administrator_is_never_made_in_one_step(s: Setup) -> None:  # noqa: F811
    body = {"email": "twin@x.example", "password": PASSWORD, "display_name": "Twin", "role": "Admin", "reason": "help"}

    r = client.post("/api/setup/people", json=body, headers=s.a)

    assert r.status_code == 403 and "Admin role" in r.json()["detail"]
    assert s.changes() == []


def test_services_used_by_the_demo_reset_still_apply_at_once(s: Setup) -> None:  # noqa: F811
    """The demo reset loads settings and automation through the services as the system, not through the screen."""
    autonomy.configure(s.db, audit.SYSTEM, "po.issue", level="auto")

    s.db.expire_all()
    assert s.db.execute(text("select level from autonomy_setting where decision_type = 'po.issue'")).scalar() == "auto"
    assert client.get("/api/setup/pending", headers=s.a).json() == []
