"""The main-app rule previews and immediate changes use the company's own rules and permissions."""

import uuid
from typing import Any

import pytest
from sqlalchemy import text
from test_approvals import PASSWORD, db  # noqa: F401 - fixture required by s
from test_company_setup import TODAY, Setup, client, s  # noqa: F401 - fixture
from test_rules_engine import approval_table

from p2p.platform import sod, tenants, users
from p2p.platform.tokens import create_access_token
from p2p.rules import engine

APPROVAL = "/api/setup/approval-rules"
BUYING = "/api/setup/buying-route"
PRECEDENCE = {"order": ["department", "category", "location", "spend_type"], "reason": "Use department first"}
EXAMPLE = {"document": "request", "value": "15000.01", "spend_type": "opex", "department": "LOG", "requester": "U4"}


@pytest.mark.parametrize(
    ("method", "path", "args"),
    [
        ("GET", f"{APPROVAL}/preview", {"params": EXAMPLE}),
        ("GET", f"{BUYING}/preview", {"params": {"value": "25000"}}),
        ("PUT", f"{APPROVAL}/precedence", {"json": PRECEDENCE}),
    ],
)
def test_rule_configuration_requires_a_signed_in_rules_administrator(
    s: Setup,  # noqa: F811
    method: str,
    path: str,
    args: dict[str, Any],
) -> None:
    # Given a buyer without rules administration
    buyer = s.h(s.buyer, "Buyer")
    # When an anonymous user or the buyer calls a configuration endpoint
    anonymous = client.request(method, path, **args)
    refused = client.request(method, path, headers=buyer, **args)
    # Then neither gets configuration access
    assert anonymous.status_code == 401
    assert refused.status_code == 403
    assert refused.json()["permission"] == "admin.rules"


def test_approval_preview_uses_the_exact_band_and_resolves_the_chain_without_writing(s: Setup) -> None:  # noqa: F811
    # Given a request at the top of the automatic band and one paisa above
    at_limit = {**EXAMPLE, "value": "15000.00"}
    # When the administrator previews both values
    automatic = client.get(f"{APPROVAL}/preview", params=at_limit, headers=s.a)
    human = client.get(f"{APPROVAL}/preview", params=EXAMPLE, headers=s.a)
    # Then the rule resolves the requester’s manager only above the limit
    assert automatic.json() == {"version": 2, "automatic": True, "steps": []}
    assert human.json() == {
        "version": 2,
        "automatic": False,
        "steps": [{"role": "manager", "approver": "Stores Prakash", "deputy": None}],
    }
    assert s.changes() == []


def test_buying_preview_applies_quote_bands_and_contract_precedence_without_writing(s: Setup) -> None:  # noqa: F811
    # Given two quotes start at ₹25,000
    path = f"{BUYING}/preview"
    # When an administrator previews a line at that value with and without a contract
    quotation = client.get(path, params={"value": "25000"}, headers=s.a)
    contract = client.get(path, params={"value": "25000", "contract": True, "emergency": True}, headers=s.a)
    # Then the quote band applies unless the contract takes precedence
    assert quotation.json() == {"route": "rfq", "min_quotes": 2, "needs_agreement": False}
    assert contract.json() == {"route": "contract", "min_quotes": 0, "needs_agreement": False}
    assert s.changes() == []


def test_precedence_requires_each_dimension_once_and_records_the_change(s: Setup) -> None:  # noqa: F811
    # Given the default precedence
    path = f"{APPROVAL}/precedence"
    # When the administrator omits a reason, repeats a dimension, then saves a valid order
    assert client.put(path, json={"order": PRECEDENCE["order"]}, headers=s.a).status_code == 422
    assert client.put(path, json={**PRECEDENCE, "order": ["category"] * 4}, headers=s.a).status_code == 422
    change = client.put(path, json=PRECEDENCE, headers=s.a)
    # Then the new precedence applies immediately and records the reason
    assert change.json()["status"] == "applied"
    assert client.get(APPROVAL, headers=s.a).json()["precedence"] == PRECEDENCE["order"]
    (entry,) = s.changes("policy", "approval_precedence")
    assert entry["reason"] == PRECEDENCE["reason"]


def test_previews_and_precedence_are_isolated_between_companies(s: Setup) -> None:  # noqa: F811
    # Given a second company whose people and categories differ
    slug = "y" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        uid = users.create_user(slug, f"admin-{slug}@x.example", PASSWORD, "Their Admin", "Admin")
        theirs = {"Authorization": f"Bearer {create_access_token(uid, slug, 'Admin')}"}
        # When that administrator tries the first company's scope and changes their own precedence
        person = client.get(f"{APPROVAL}/preview", params=EXAMPLE, headers=theirs)
        category = client.get(f"{BUYING}/preview", params={"value": "25000", "category": "C1"}, headers=theirs)
        change = client.put(f"{APPROVAL}/precedence", json=PRECEDENCE, headers=theirs)
        # Then they get no names or route details from the first company, and cannot change its precedence
        assert person.status_code == category.status_code == 422
        assert "Stores Prakash" not in person.text
        assert change.status_code == 200
        assert client.get(APPROVAL, headers=theirs).json()["precedence"] == PRECEDENCE["order"]
        assert client.get(APPROVAL, headers=s.a).json()["precedence"] == [
            "category",
            "department",
            "location",
            "spend_type",
        ]
    finally:
        tenants.drop_tenant(slug)


def test_an_approval_rule_can_be_revised_again_on_the_same_business_date(s: Setup) -> None:  # noqa: F811
    # Given the administrator changes a rule to start today
    body = {
        "document": "request",
        "rule_code": "REQ-02",
        "min_value": "15000.01",
        "max_value": "100000",
        "spend_type": "opex",
        "effective_from": TODAY.isoformat(),
        "reason": "Use procurement first",
        "approver_chain": "procurement_head",
    }
    assert client.post(APPROVAL, headers=s.a, json=body).is_success
    # When they make another same-day revision in the same band
    assert client.post(APPROVAL, headers=s.a, json={**body, "approver_chain": "manager"}).is_success
    # Then only the latest revision is in force
    rows = client.get(APPROVAL, headers=s.a).json()["rules"]
    assert [row["version"] for row in rows if row["rule_code"] == "REQ-02" and row["in_force"]] == [4]


def test_publishing_a_decision_table_applies_it_and_refuses_a_stale_editor(s: Setup) -> None:  # noqa: F811
    # Given a published baseline opened by two administrators
    baseline = approval_table()
    actor = sod.user(s.admin)
    engine.save_draft(s.db, "approval", baseline, actor)
    engine.publish(s.db, "approval", actor)
    path = "/api/admin/rules/approval/publish"
    body = {
        "jdm": approval_table(first_limit=60000),
        "base_version": 1,
        "base_jdm": baseline,
        "effective_from": TODAY.isoformat(),
        "reason": "Raise the first band",
    }
    # When the first saves and the second submits the stale baseline
    applied = client.post(path, json=body, headers=s.a)
    stale = client.post(path, json=body, headers=s.a2)
    # Then the applied version is published, documented and unchanged by the stale submission
    assert applied.json() == {"version": 2}
    assert stale.status_code == 409
    (entry,) = s.changes("rule_table", "approval")
    assert entry["reason"] == body["reason"]
    assert (
        s.db.execute(
            text("select version from rule_table where key = 'approval' and status = 'published'")
        ).scalar_one()
        == 2
    )
