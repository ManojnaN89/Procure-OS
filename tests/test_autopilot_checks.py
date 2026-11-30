"""Autopilot evaluates trusted facts in order and holds work for the right person."""

from copy import deepcopy
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from test_autopilot_policy import LOG, NOW, TODAY, activate, client, company, made_company, policy, settings_hook  # noqa: F401

from p2p.agents import autonomy, autopilot
from p2p.erp import freshness
from p2p.formulas.suppliers import SupplierDocument, check_documents
from p2p.platform import outbox, routing, sod, users, worker

D = Decimal
SUBJECT = {"type": "po", "ref": "PO-1", "version": 1, "location": None}
RULES = [{"resolved": True, "version": 2, "ref": "synthetic-rule"}]
SUPPLIER = [{"code": "S1", "active": True, "eligible": True, "documents_valid": True}]
QUOTES = [{"line_no": 1, "qualifying_count": 2, "required_count": 2, "rule_version": 3}]
BUDGET = {"available": D("5000.00"), "taxable": D("5000.00"), "locked": False}
PRICE = [
    {"line_no": 1, "baseline_unit_price": D("100"), "proposed_unit_price": D("110"), "baseline_source": "last_paid"}
]
CONTRACT = {
    "ref": "C1",
    "remaining_qty": D("10.000"),
    "remaining_value": D("50000.00"),
    "draw_qty": D("10.000"),
    "draw_value": D("50000.00"),
}
FRESH = [
    {
        "entity": "stock",
        "required": True,
        "stale": False,
        "last_synced_at": NOW - timedelta(hours=24),
        "threshold_hours": D("24"),
        "rule_version": 7,
    }
]
PO = {
    "po_taxable": D("50000.00"),
    "buying_route": "contract",
    "supplier": SUPPLIER,
    "contract": CONTRACT,
    "price": PRICE,
    "budget": BUDGET,
    "rules": RULES,
}
VERIFIED = {"authenticated": True, "current": True}


@pytest.mark.parametrize(
    "action,facts",
    [
        ("mrp.run", {"freshness": FRESH, "rules": RULES}),
        ("stock_check.confirm", {"freshness": FRESH, "rules": RULES}),
        ("request.create", {"source_kind": "manual", "duplicates": []}),
        (
            "request.approve",
            {
                "source_kind": "erp_pr",
                "duplicates": [],
                "request_taxable": D("50000.00"),
                "budget": BUDGET,
                "rules": RULES,
                "freshness": FRESH,
            },
        ),
        ("source.route", {"buying_route": "quotation", "rules": RULES}),
        ("rfq.send", {"supplier": SUPPLIER}),
        ("quote.read", VERIFIED),
        ("rfq.award", {"supplier": SUPPLIER, "price": PRICE, "quotes": QUOTES, "rules": RULES}),
        ("po.draft", {}),
        ("po.issue", PO),
        ("po.send", {**PO, "buying_route": "quotation", "quotes": QUOTES}),
        ("supplier.change", VERIFIED),
        ("supplier.remind", VERIFIED),
        ("delivery.remind", VERIFIED),
        ("receipt.reconcile", VERIFIED),
    ],
)
def test_pure_each_local_checkpoint_accepts_its_applicable_facts(action, facts):
    # Given one valid snapshot per action
    effective = policy(mrp_mode="local")
    # When evaluating the prerequisites and checks
    checks = autopilot._checks(action, effective, facts, None)
    # Then there are no failures and direct orders skip quotes.
    assert autopilot._prerequisite(action, effective, False, facts) is None
    assert "fail" not in {check.status for check in checks}
    if action == "po.issue":
        assert next(check for check in checks if check.code == "too_few_quotes").status == "skip"
    if action == "po.send":
        assert next(check for check in checks if check.code == "contract_no_room").status == "skip"


@pytest.mark.parametrize(
    "action,changes,code",
    [
        ("po.issue", {"freshness": [{**FRESH[0], "stale": True}]}, "stale_data"),
        ("request.create", {"source_kind": "manual", "duplicates": ["PR-2"]}, "duplicate"),
        ("po.issue", {"budget": {**BUDGET, "available": D("4999.99")}}, "no_budget"),
        ("po.issue", {"supplier": [{**SUPPLIER[0], "documents_valid": False}]}, "supplier_ineligible"),
        ("po.issue", {"contract": {**CONTRACT, "draw_qty": D("10.001")}}, "contract_no_room"),
        ("po.issue", {"price": [{**PRICE[0], "proposed_unit_price": D("110.0001")}]}, "price_jump"),
        ("po.issue", {"buying_route": "quotation", "quotes": [{**QUOTES[0], "qualifying_count": 1}]}, "too_few_quotes"),
        ("po.issue", {"rules": [{"resolved": False, "version": None, "ref": "missing"}]}, "unclear_rule"),
        ("po.issue", {"po_taxable": D("50000.01")}, "over_limit_po"),
        ("po.issue", {"contract": None}, "contract_no_room"),
    ],
)
def test_pure_a_single_failed_check_names_the_reason(action, changes, code):
    # Given passing PO facts or the manual request's own facts with one change
    facts = ({**PO} if action == "po.issue" else {}) | changes
    # When the engine checks the snapshot
    failures = [check for check in autopilot._checks(action, policy(), facts, None) if check.status == "fail"]
    # Then exactly the affected check fails and retains its inputs.
    assert [check.code for check in failures] == [code]
    assert failures[0].evidence


def test_pure_invitees_are_filtered_individually_and_human_duplicate_decisions_are_bound_to_versions():
    # Given one eligible invitee and a previously cleared candidate on a newer version
    suppliers = [{"code": "S0", "active": False, "eligible": True, "documents_valid": True}, *SUPPLIER]
    duplicate = {"ref": "PR-2", "version": 2, "decision": "allow", "decision_candidate_version": 1}
    # When evaluating RFQ send and request creation
    send = autopilot._checks("rfq.send", policy(), {"supplier": suppliers}, None)[3]
    blocked = autopilot._checks("request.create", policy(), {"source_kind": "manual", "duplicates": [duplicate]}, None)[
        1
    ]
    cleared = autopilot._checks(
        "request.create",
        policy(),
        {"source_kind": "manual", "duplicates": [{**duplicate, "decision_candidate_version": 2}]},
        None,
    )[1]
    # Then only the eligible supplier can be invited and only the current clearance passes.
    assert send.status == "pass" and send.evidence["eligible_invitees"] == ["S1"]
    assert (blocked.status, cleared.status) == ("fail", "pass")


def test_pure_erp_age_uses_full_precision_and_the_company_threshold(monkeypatch):
    # Given a complete feed and readers with Apex's and Birch's own thresholds
    source = {"last_synced_at": NOW - timedelta(hours=24), "threshold_hours": D(48)}
    monkeypatch.setattr(freshness, "_row", lambda _db, _entity: source)
    # When querying at the exact boundary and one second later
    later = NOW + timedelta(seconds=1)
    apex = autopilot.freshness_facts(None, ["stock"], now=later)
    source["threshold_hours"] = D(24)
    at_birch = autopilot.freshness_facts(None, ["stock"], now=NOW)
    late_birch = autopilot.freshness_facts(None, ["stock"], now=later)
    source["last_synced_at"] = None
    missing_birch = autopilot.freshness_facts(None, ["stock"], now=NOW)
    # Then Apex is fresh, Birch is fresh at equality, and missed exports fail closed.
    assert [read[0]["stale"] for read in (apex, at_birch, late_birch, missing_birch)] == [False, False, True, True]


def test_pure_supplier_document_is_eligible_on_its_expiry_date():
    # Given a verified required document, on its last day and a day after
    doc = SupplierDocument("pan", TODAY, True)
    # When the domain's document result reaches the gate, then it passes only on the last valid day.
    for on, expected in [(TODAY, "pass"), (TODAY + timedelta(days=1), "fail")]:
        valid = check_documents(("pan",), [doc], on).ok
        facts = {"supplier": [{**SUPPLIER[0], "documents_valid": valid}]}
        assert autopilot._checks("rfq.send", policy(), facts, None)[3].status == expected


def decide(company, action="po.issue", facts=PO, *, subject=SUBJECT, case="case", attempt="v1"):
    result = autopilot.may_do(
        company.db, company.slug, action, case, subject=subject, facts=facts, now=NOW, attempt_key=attempt
    )
    company.db.commit()
    return result


def test_request_and_po_limits_use_complete_taxable_value_at_the_paisa(company):
    # Given a live company with the standard limit
    activate(company)
    req = {"type": "pr", "ref": "PR-1", "version": 1}
    facts = {"source_kind": "mrp", "request_taxable": D("50000.00"), "budget": BUDGET, "rules": RULES}
    # When approving the request and releasing the order at the limit and one paisa above
    at_request = decide(company, "request.approve", facts, subject=req)
    above_request = decide(
        company, "request.approve", {**facts, "request_taxable": D("50000.01")}, subject=req, attempt="above"
    )
    at_po = decide(company, facts={**PO, "po_total_including_gst": D("59000.00")})
    above_po = decide(company, facts={**PO, "po_taxable": D("50000.01")}, attempt="above")
    # Then equality passes and the two above-limit reasons remain distinct.
    assert at_request.allowed and at_po.allowed
    assert (above_request.reason_code, above_po.reason_code) == ("over_limit_request", "over_limit_po")


def test_second_company_has_its_own_limit_price_tolerance_and_quote_rules(made_company, settings_hook):
    # Given Apex and Birch with different limits and domain rule versions
    apex, birch = made_company(), made_company()
    activate(apex)
    activate(birch, autopilot_limit="100000.00", price_check_pct="5", daily_cap_count=10, daily_cap_value="200000.00")
    # When the same difference is assessed under each company's own rule
    cost = {**PO, "po_taxable": D("50000.01"), "buying_route": "quotation", "quotes": QUOTES}
    birch_cost = {
        **cost,
        "price": [{**PRICE[0], "proposed_unit_price": D("105")}],
        "quotes": [{**QUOTES[0], "required_count": 3, "rule_version": 4}],
    }
    # Then Apex stops on value, Birch on its own quote rule, and Birch passes with three quotes.
    assert decide(apex, facts=cost).reason_code == "over_limit_po"
    assert decide(birch, facts=cost).reason_code == "price_jump"
    assert decide(birch, facts=birch_cost, attempt="quotes").reason_code == "too_few_quotes"
    birch_cost["quotes"][0]["qualifying_count"] = 3
    assert decide(birch, facts={**birch_cost, "po_taxable": D("100000.00")}, attempt="limit").allowed
    assert (
        decide(birch, facts={**birch_cost, "po_taxable": D("100000.01")}, attempt="above").reason_code
        == "over_limit_po"
    )


def test_repeated_attempt_reuses_its_task_and_secondary_reasons_are_logged(company):
    # Given failing budget and supplier checks and a scope-eligible budget owner
    finance = users.create_user(
        company.slug, "finance-" + company.slug + "@test.example", "synthetic password", "Budget owner", "Finance"
    )
    activate(company)
    facts = deepcopy(PO)
    facts["budget"]["locked"] = True
    facts["supplier"][0]["active"] = False
    # When the same decision is asked twice
    first = decide(company, facts=facts)
    second = decide(company, facts=PO)
    # Then the durable result, ordered failures, one task and its assignee are stable.
    assert first == second
    assert first.reason_code == "no_budget" and first.task_id and first.assignee_id == finance
    assert [check.code for check in first.checks if check.status == "fail"] == ["no_budget", "supplier_ineligible"]
    entries = client.get(LOG, headers=company.a, params={"case_key": "case", "limit": 1}).json()
    assert entries["next_after_id"] is None and entries["entries"][0]["id"] == first.log_id
    assert entries["entries"][0]["related_rule_versions"] == [{"type": "rules", "version": 2, "ref": "synthetic-rule"}]


def test_switch_off_holds_pending_work_and_its_mail_until_an_authorised_retry(company, monkeypatch):
    # Given one live RFQ queued with a correlated outbox message
    activate(company)
    subject = {"type": "rfq", "ref": "RFQ-1", "version": 1}
    allowed = decide(company, "rfq.send", {"supplier": SUPPLIER}, subject=subject)
    assert autopilot.live_intent(company.db, company.slug, allowed.log_id, subject=subject, now=NOW)
    assert not autopilot.live_intent(
        company.db, company.slug, allowed.log_id, subject={**subject, "version": 2}, now=NOW
    )
    message = outbox.queue_email(company.db, to="supplier@test.example", subject="RFQ", body="Synthetic")
    autopilot.record_phase(
        company.db, company.slug, allowed, subject=subject, phase="queued", now=NOW, message_ids=(message,)
    )
    company.db.commit()
    # When off commits, even the ordinary outbox sender sees the cancellation.
    off = activate(company, expected_revision=2, enabled=False)
    assert len(off["task_ids"]) == 1
    monkeypatch.setattr(outbox.mail, "send_email", lambda *a, **kw: pytest.fail("Held mail was sent"))
    with routing.engine_for(company.slug).connect() as conn:
        assert (
            conn.execute(text("select status from email_message where message_id = :id"), {"id": message}).scalar()
            == "cancelled"
        )
    assert outbox.deliver(company.db, message, company.slug) == "cancelled"
    assert not autopilot.live_intent(company.db, company.slug, allowed.log_id, subject=subject, now=NOW)
    held = decide(company, "rfq.send", {"supplier": []}, subject=subject, attempt="off")
    assert held.reason_code == "autopilot_off" and held.task_id == off["task_ids"][0]
    path = f"/api/autopilot/stops/{held.task_id}/retry"
    buyer = company.h(company.buyer, "Buyer")
    payload = {"log_id": held.log_id, "reason": "Supplier checked"}
    assert client.post(path, json=payload, headers=buyer).status_code == 409
    # Then re-enabling leaves the case held and its assigned buyer can queue exactly one fresh transition.
    activate(company, expected_revision=3)
    still_held = decide(company, "rfq.send", {"supplier": SUPPLIER}, subject=subject, attempt="still-held")
    payload["log_id"] = still_held.log_id
    assert still_held.reason_code == "work_held" and still_held.task_id == held.task_id
    assert client.post(path, json=payload, headers=company.a).status_code == 404
    assert client.post(path, json={**payload, "log_id": held.log_id}, headers=buyer).status_code == 409
    fresh = []

    def retry(db, tenant, subject, case, key, now):
        fresh.append(
            autopilot.may_do(
                db, tenant, "rfq.send", case, subject=subject, facts={"supplier": SUPPLIER}, now=now, attempt_key=key
            )
        )

    monkeypatch.setitem(autopilot.RETRY_HANDLERS, "rfq.send", retry)
    assert client.post(path, json=payload, headers=buyer).status_code == 202
    assert client.post(path, json=payload, headers=buyer).status_code == 202
    worker.run_once(tenant=company.slug)
    assert len(fresh) == 1 and fresh[0].allowed


def test_reviewers_see_only_in_scope_logs_and_cursor_skips_other_locations(company):
    # Given one reviewer with a Buyer grant for A and records in locations A and B
    activate(company)
    scoped = users.create_user(
        company.slug, f"scoped-{company.slug}@test.example", "synthetic password", "Scoped reviewer", "Requester"
    )
    users.grant_role(company.slug, scoped, "Buyer", location="A")
    headers = company.h(scoped, "Requester")
    logs = [
        decide(
            company,
            "rfq.send",
            {"supplier": SUPPLIER},
            subject={"type": "rfq", "ref": place, "location": place},
            case=f"review-{n}",
            attempt=str(n),
        )
        for n, place in enumerate(("A", "B", "A"))
    ]
    # When paging as the reviewer, then location B never appears and the cursor reaches the next visible row.
    page = client.get(LOG, headers=headers, params={"limit": 1}).json()
    assert [entry["id"] for entry in page["entries"]] == [logs[0].log_id]
    next_page = client.get(LOG, headers=headers, params={"limit": 1, "after_id": page["next_after_id"]}).json()
    assert [entry["id"] for entry in next_page["entries"]] == [logs[2].log_id]
    assert next_page["next_after_id"] is None


def test_trial_external_and_disabled_have_one_disposition_and_create_no_task(company):
    # Given a live trial with ERP MRP and an off receipt stage
    activate(company, trial_mode=True, receipt_mode="off")
    # When passing and failing local checks and evaluating ERP or disabled stages
    trial = decide(company)
    blocked_trial = decide(company, facts={**PO, "supplier": []}, attempt="failed-trial")
    external = decide(company, "mrp.run", {}, subject={"type": "mrp", "ref": "MRP-1"})
    disabled = decide(company, "receipt.reconcile", {}, subject={"type": "receipt", "ref": "R-1"})
    # Then those dispositions never queue local work or create a stop task.
    assert [row.outcome for row in (trial, blocked_trial, external, disabled)] == [
        "trial",
        "trial",
        "external",
        "disabled",
    ]
    assert all(not row.allowed and row.task_id is None for row in (trial, blocked_trial, external, disabled))
    assert any(check.status == "fail" for check in blocked_trial.checks)
    assert company.db.execute(text("select count(*) from autopilot_day_usage")).scalar() == 0


def test_payment_invoice_block_and_autopilot_only_actions_cannot_be_unlocked_by_legacy_settings(company):
    # Given the legacy gate and a live company
    activate(company)
    # When generic automation is requested
    for action in (
        "payment_run.approve",
        "payment.record",
        "invoice.release_block",
        "supplier.verify_bank",
        "rfq.send",
        "rfq.award",
        "stock_check.confirm",
    ):
        # Then the generic path cannot enable any of these actions.
        with pytest.raises(ValueError):
            autonomy.configure(company.db, sod.user(company.admin), action, level="auto")
        assert not autonomy.gate(company.db, action, value=D("1"), confidence=1.0).allowed
    for action in ("payment.record", "invoice.release_block", "supplier.verify_bank"):
        assert decide(company, action).reason_code == "action_locked"
