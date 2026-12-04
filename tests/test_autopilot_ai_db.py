"""Synthetic Postgres scenarios for Step 10 services and the API's durable writes."""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approvals import _org

from p2p import cli
from p2p.agents import ai_digest, ai_feed, ai_insights, ai_jobs, assistant, autopilot, capabilities, recommendations
from p2p.agents.autopilot_policy import policy_in_force
from p2p.platform import autopilot_ai_api, routing, tenants, users, worker
from p2p.platform.sod import Actor

NOW = datetime(2026, 11, 6, 4, tzinfo=UTC)
TODAY = NOW.date()
FORECAST = {
    "history_months": 3,
    "horizon_months": 2,
    "quantity_scale": 4,
    "adjustments_pct": {"low": "-10", "base": "0", "high": "10"},
    "handover_hours": "8",
}


@pytest.fixture
def ai_company(control_db):
    slug = "ai" + uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    with Session(routing.engine_for(slug)) as db:
        _org(db, slug)
        db.execute(
            text("insert into location (code, name, loc_short) values ('A', 'Apex', 'AP'), ('B', 'Birch', 'BI')")
        )
        db.execute(text("delete from number_series where document_type in ('request')"))
        db.execute(
            text(
                "insert into number_series (document_type, prefix, scope, format, reset) "
                "values ('request', 'PR', 'location', '{prefix}-{loc}-{fy4}-{seq:05d}', 'fy')"
            )
        )
        db.execute(text("insert into item_category (code, name) values ('CAT', 'Electrical')"))
        db.execute(
            text(
                "insert into item (code, name, category_code, base_uom, purchase_uom, active) "
                "values ('TB', 'Terminal box', 'CAT', 'each', 'each', true)"
            )
        )
        db.execute(text("update org_user set location_code = 'A' where code = 'U4'"))
        db.execute(
            text(
                "insert into user_role (user_id, role, scope_location) values "
                "(101, 'Planner', 'A'), (102, 'Planner', 'B'), (103, 'Requester', 'A'), (104, 'Buyer', 'A')"
            )
        )
        db.commit()
        yield db, slug
    routing.clear_engine_cache()


def _policy(db, key, params, *, revision=1, enabled=True, on=TODAY):
    db.execute(
        text("""
        insert into ai_capability_policy_version
            (capability, effective_from, revision, enabled, parameters, reason, created_at, created_by)
        values (:key, :day, :revision, :enabled, cast(:parameters as jsonb), 'Synthetic policy', :now, 'service:test')
    """),
        {"key": key, "day": on, "revision": revision, "enabled": enabled, "parameters": json.dumps(params), "now": NOW},
    )


def _ctx(slug, uid=101, role="Planner"):
    return routing.TenantContext(slug, uid, role)


def _history(db):
    for month, qty in ((8, 80), (9, 100), (10, 120)):
        db.execute(
            text("""
            insert into stock_movement (id, item_code, location_code, date, type, qty)
            values (:id, 'TB', 'A', :day, 'issue', :qty)
        """),
            {"id": f"issue:{month}", "day": date(2026, month, 12), "qty": qty},
        )


def _forecast(db, slug):
    return ai_insights.run_capability(db, "forecast.demand", _ctx(slug), {"item_code": "TB", "location": "A"}, now=NOW)


def _decide(db, slug, rec, *, uid=101, revision=1, action="accept", changes=None, reason=None):
    return recommendations.decide_card(
        db,
        _ctx(slug, uid),
        rec,
        revision=revision,
        action=action,
        changes=changes or {},
        reason=reason,
        key=f"decision:{rec}",
        now=NOW,
        forecast_only=True,
    )


def test_admin_records_a_synthetic_run_then_enables_a_seeded_capability(ai_company, monkeypatch):
    db, slug = ai_company
    assert all(not capabilities.policy_at(db, key, TODAY)["enabled"] for key in capabilities.AI_KEYS)
    assert all(capabilities.policy_at(db, key, TODAY)["parameters"] for key in capabilities.AI_KEYS)
    admin = users.create_user(slug, f"dir{slug}@x.example", "synthetic-admin-password", "Director", "Admin")
    db.execute(text("insert into org_setting (key, value) values ('ai_monthly_cost_cap_usd', '5')"))
    db.commit()

    monkeypatch.setattr(autopilot_ai_api, "business_now", lambda: NOW)
    app = FastAPI()
    app.include_router(autopilot_ai_api.router)
    app.dependency_overrides[routing.tenant_context] = lambda: _ctx(slug, admin, "Admin")
    client = TestClient(app)
    path = "/api/ai/setup/capabilities/feed.read"
    seeded = client.get(path).json()
    result = {"eval_id": "synthetic-run-1", "score": "1", "fixture_ref": "synthetic:feed"}
    body = {
        "enabled": True,
        "parameters": seeded["parameters"],
        "expected_revision": seeded["revision"],
        "effective_from": TODAY.isoformat(),
        "reason": "Synthetic evaluation passed",
        "evidence": {
            **result,
            "target": "1",
            "owner_id": admin,
            "permission_test_ref": "synthetic:permission",
            "tracing": True,
            "switch_off_tested": True,
        },
    }
    enable_headers = {"Idempotency-Key": "enable"}
    assert client.put(path, json=body, headers=enable_headers).json()["code"] == "readiness"
    record_headers = {"Idempotency-Key": "record"}
    recorded = client.post(f"{path}/eval-results", json=result, headers=record_headers)
    assert recorded.status_code == 200 and recorded.json() == result
    assert client.post(f"{path}/eval-results", json=result, headers=record_headers).json() == result
    conflict = client.post(
        f"{path}/eval-results", json={**result, "score": "0"}, headers={"Idempotency-Key": "replace"}
    )
    assert conflict.status_code == 409
    enabled = client.put(path, json=body, headers=enable_headers)
    assert enabled.status_code == 200 and enabled.json()["enabled"]
    assert capabilities.require_policy(db, "feed.read", TODAY)["enabled"]
    assert db.execute(text("select count(*) from audit_event where action = 'ai.eval.record'")).scalar_one() == 1
    assert (
        cli.main(
            [
                "capability",
                "record-eval",
                slug,
                "feed.read",
                "--eval-id",
                result["eval_id"],
                "--score",
                result["score"],
                "--fixture-ref",
                result["fixture_ref"],
                "--as",
                f"dir{slug}@x.example",
            ]
        )
        == 0
    )


def test_company_jobs_repeat_and_autopilot_transition_wakes_the_feed(control_db):
    slug = "ai" + uuid4().hex[:8]
    created = tenants.create_tenant(slug)
    assert created.ok, created.error

    def queued():
        with tenants.control_engine().connect() as control:
            return control.execute(
                text("select kind, payload from job where tenant_slug = :slug and status = 'queued'"), {"slug": slug}
            ).all()

    kinds = {ai_jobs.FEED, ai_jobs.MONITOR, ai_jobs.DIGEST}
    assert {row.kind for row in queued()} == kinds
    worker.run_once(now=NOW, tenant=slug)
    tomorrow = (TODAY + timedelta(days=1)).isoformat()
    assert {row.kind for row in queued() if tomorrow in row.payload.values()} == kinds

    with Session(routing.engine_for(slug)) as db:
        _policy(db, "feed.read", {"page_default": 20, "page_max": 100})
        _policy(db, "monitor.stuck", {"wait_days": 2, "escalate_days": 1})
        db.execute(text("update ai_capability set enabled = true where code = 'monitoring'"))
        ai_jobs.monitor_after(db, TODAY, discrepancy=True)
        assert any(
            row.kind == ai_jobs.MONITOR
            and row.payload["business_date"] == TODAY.isoformat()
            and not row.payload["recurring"]
            for row in queued()
        )
        decision = autopilot._write(
            db,
            "po.draft",
            "synthetic-case",
            "attempt",
            {"type": "po", "ref": "PO-12", "version": 1},
            NOW,
            policy_in_force(db, TODAY),
            "stop",
            "no_budget",
            "Synthetic hold",
            [],
        )
        db.commit()
        worker.run_once(now=NOW + timedelta(seconds=10), tenant=slug)
        assert (
            db.execute(
                text("select why from ai_feed_entry where source_key = :key"), {"key": f"autopilot:{decision.log_id}"}
            ).scalar_one()
            == "no_budget"
        )


def test_forecast_card_shows_its_evidence_only_to_a_planner_in_the_plant(ai_company):
    # Given a committed forecast, two scoped planners and a buyer in the forecast's plant
    db, slug = ai_company
    _policy(db, "forecast.demand", FORECAST)
    _history(db)
    card_id = _forecast(db, slug)["rows"][0]["recommendation_id"]
    db.commit()  # the HTTP read opens a separate tenant session
    app = FastAPI()
    app.include_router(autopilot_ai_api.router)
    app.dependency_overrides[routing.tenant_context] = lambda: _ctx(slug)
    client = TestClient(app)
    path = f"/api/ai/cards/{card_id}"

    # When the planner in the forecast's plant reads the card
    result = client.get(path)
    # Then the short why comes from the recorded evidence
    assert result.status_code == 200, result.text
    why = result.json()["why"]
    assert [(label, Decimal(qty)) for label, qty in why["rows"]] == [
        ("Monthly demand · 2026-08", 80),
        ("Monthly demand · 2026-09", 100),
        ("Monthly demand · 2026-10", 120),
    ]
    assert "Forecast demand" in why["rule"]
    # The other plant's planner and the same-plant buyer cannot read the forecast.
    app.dependency_overrides[routing.tenant_context] = lambda: _ctx(slug, uid=102)
    assert client.get(path).status_code == 404
    app.dependency_overrides[routing.tenant_context] = lambda: _ctx(slug, uid=104, role="Buyer")
    assert client.get(path).status_code == 404


def test_recomputed_forecast_card_increments_revision_and_refuses_old_clicks(ai_company):
    db, slug = ai_company
    _policy(db, "forecast.demand", FORECAST)
    _history(db)
    old_id = _forecast(db, slug)["rows"][0]["recommendation_id"]
    old, _, _ = recommendations.card(db, _ctx(slug), old_id)
    assert old["revision"] == 1

    db.execute(
        text("""
        insert into stock_movement (id, item_code, location_code, date, type, qty)
        values ('issue:additional', 'TB', 'A', date '2026-09-15', 'issue', 10)
        """)
    )
    new_id = _forecast(db, slug)["rows"][0]["recommendation_id"]
    new, _, _ = recommendations.card(db, _ctx(slug), new_id)
    assert new["revision"] == 2
    repeat_id = _forecast(db, slug)["rows"][0]["recommendation_id"]
    repeat, _, _ = recommendations.card(db, _ctx(slug), repeat_id)
    assert repeat["revision"] == new["revision"]

    for rec_id in (old_id, repeat_id):
        with pytest.raises(capabilities.AIError) as stale:
            _decide(db, slug, rec_id, revision=old["revision"])
        assert (stale.value.status, stale.value.code) == (409, "stale")
    assert _decide(db, slug, repeat_id, revision=repeat["revision"])["status"] == "accepted"


def test_planner_accepts_or_changes_a_forecast_after_it_is_generated(ai_company, monkeypatch):
    # Given observed demand of 80, 100 and 120 in complete months and a model that picks a supplied option.
    db, slug = ai_company
    _policy(db, "forecast.demand", FORECAST)
    _history(db)

    def choose(payload):
        option = next(row for row in payload["options"] if row["id"] == "high")
        return {"option_id": option["id"], "wording_key": option["wording_key"], "evidence_ids": option["evidence_ids"]}

    monkeypatch.setattr(ai_insights, "model", choose)
    # When the forecast is run, a stale click and a reader outside the location are refused.
    forecast = _forecast(db, slug)
    ids = [r["recommendation_id"] for r in forecast["rows"]]
    assert db.execute(text("select count(*) from product_demand")).scalar_one() == 0
    assert len(ids) == 2 and forecast["status"] == "ready" and forecast["trace_id"]
    with pytest.raises(capabilities.AIError, match="changed"):
        _decide(db, slug, ids[0], revision=2)
    with pytest.raises(capabilities.AIError) as no_scope:
        _decide(db, slug, ids[0], uid=102)
    assert no_scope.value.status == 404
    with pytest.raises(capabilities.AIError, match="reason"):
        _decide(db, slug, ids[1], action="change", changes={"qty": "112"})
    assert _decide(db, slug, ids[0])["status"] == "accepted"
    assert (
        _decide(db, slug, ids[1], action="change", changes={"qty": "112"}, reason="Synthetic revision")["status"]
        == "changed"
    )

    # Then one approved, versioned plan per target month uses the confirmed quantities.
    assert db.execute(
        text("select qty from product_demand where source = 'forecast' order by period")
    ).scalars().all() == [110, 112]
    assert db.execute(text("select count(*) from audit_event where action = 'ai.forecast.plan'")).scalar_one() == 2


def test_forecast_waits_for_complete_history_and_preserves_erp_ownership(ai_company):
    # Given a missing history and an enabled company policy.
    db, slug = ai_company
    _policy(db, "forecast.demand", FORECAST)
    # When the history arrives and the ownership changes before confirmation.
    assert _forecast(db, slug)["status"] == "insufficient_data"
    _history(db)
    recommendation_id = _forecast(db, slug)["rows"][0]["recommendation_id"]
    db.execute(text("insert into field_owner (entity, field, owner) values ('demand_plan', 'qty', 'erp')"))
    with pytest.raises(capabilities.AIError) as exc:
        _decide(db, slug, recommendation_id)
    # Then the ERP refusal leaves the demand plan untouched.
    assert exc.value.code == "ownership"
    assert db.execute(text("select count(*) from product_demand")).scalar_one() == 0


def test_asking_to_buy_only_writes_one_draft_after_confirming(ai_company, monkeypatch):
    # Given a requester at Apex and an active matching item.
    db, slug = ai_company
    ctx = _ctx(slug, 103, "Requester")
    _policy(db, "assistant.act", {"quantity_scale": 4, "proposal_minutes": 30})
    db.execute(text("update ai_capability set enabled = true where code = 'assistant'"))
    monkeypatch.setattr(
        "p2p.agents.intake._person", lambda *args: {"code": "U4", "location_code": "A", "department_code": "LOG"}
    )
    # When the human asks for a draft and explicitly confirms.
    got = assistant.ask_ai(db, ctx, "buy 50 terminal boxes", now=NOW)
    proposal = got["proposal"]
    assert got["status"] == "confirm" and proposal["qty"] == "50"
    assert db.execute(text("select count(*) from request")).scalar_one() == 0
    confirmed = assistant.confirm_ai(db, ctx, proposal["id"], revision=1, accept=True, now=NOW)
    # Then a second confirmation and a payment instruction add no more drafts.
    assert confirmed["status"] == "drafted"
    with pytest.raises(capabilities.AIError) as exc:
        assistant.confirm_ai(db, ctx, proposal["id"], revision=1, accept=True, now=NOW)
    assert exc.value.status == 409
    assert assistant.ask_ai(db, ctx, "Pay invoice INV-12", now=NOW)["proposal"] is None
    assert db.execute(text("select count(*) from request")).scalar_one() == 1


def test_feed_replay_keeps_one_row_and_filters_each_location(ai_company):
    # Given a scoped order and an Autopilot stop against it.
    db, slug = ai_company
    _policy(db, "feed.read", {"page_default": 20, "page_max": 100})
    db.execute(text("insert into supplier (code, legal_name, status) values ('S', 'Synthetic supplier', 'active')"))
    db.execute(text("insert into po (no, supplier_code, ship_to_location) values ('PO-12', 'S', 'A')"))
    source = {
        "key": "source-1",
        "kind": "agent",
        "capability": "execution",
        "case_key": "case-1",
        "subject": {"type": "po", "ref": "PO-12", "version": "1"},
        "occurred_at": NOW,
        "outcome": "stop",
        "reason_code": "no_budget",
        "facts": [],
        "recommendation_id": None,
        "run_id": None,
    }
    # When the same source is played twice and two different scopes read it.
    first = ai_feed.publish(db, source, now=NOW)
    assert ai_feed.publish(db, source, now=NOW) == first

    def page(ctx):
        return ai_feed.page(db, ctx, case_key=None, capability=None, after_id=0, limit=20, now=NOW)

    # Then only the buyer in the underlying order's scope sees the stop reason.
    assert page(_ctx(slug, 104, "Buyer"))["items"][0]["why"] == "no_budget"
    assert page(_ctx(slug, 102))["items"] == []
    assert db.execute(text("select count(*) from ai_feed_entry")).scalar_one() == 1


def test_a_mutation_key_replays_the_receipt_and_rejects_a_different_request(ai_company, monkeypatch):
    # Given an enabled forecast and the router connected to the synthetic planner's company.
    db, slug = ai_company
    _policy(db, "forecast.demand", FORECAST)
    _history(db)
    db.commit()
    monkeypatch.setattr(autopilot_ai_api, "business_now", lambda: NOW)
    app = FastAPI()
    app.include_router(autopilot_ai_api.router)
    app.dependency_overrides[routing.tenant_context] = lambda: _ctx(slug)
    client = TestClient(app)
    headers = {"Idempotency-Key": "forecast-one"}
    body = {"item_code": "TB", "location": "A"}
    # When the same operation is retried and then the input is changed.
    first = client.post("/api/ai/forecast", json=body, headers=headers)
    retry = client.post("/api/ai/forecast", json=body, headers=headers)
    conflict = client.post("/api/ai/forecast", json={**body, "location": "B"}, headers=headers)
    # Then the receipt is replayed and exactly one set of snapshots was written.
    assert first.status_code == 201 and retry.json() == first.json()
    assert conflict.status_code == 409 and conflict.json()["code"] == "idempotency_conflict"
    assert db.execute(text("select count(*) from ai_forecast_snapshot")).scalar_one() == 2


def test_digest_queues_once_on_the_company_time_boundary(ai_company, monkeypatch):
    # Given a login with multiple eligible sections and a scheduled digest.
    db, slug = ai_company
    _policy(db, "digest.daily", {"send_at": "08:00"})
    monkeypatch.setattr(capabilities, "active_people", lambda *_: [101])
    monkeypatch.setattr("p2p.platform.notifications.email_of", lambda *_: "planner@example.example")
    scheduled = []
    monkeypatch.setattr("p2p.platform.worker.enqueue", lambda *args, **kwargs: scheduled.append((args, kwargs)))
    actor = Actor("service", "test")
    ctx = ai_insights.WorkerContext(slug, actor, "digest.daily")
    due = NOW - timedelta(hours=1, minutes=30)

    # When the worker runs just before, at and again after 08:00 IST.
    def run(now):
        return ai_insights.run_capability(db, "digest.daily", ctx, {"business_date": now.date()}, now=now)["rows"][0]

    assert run(due - timedelta(milliseconds=1))["status"] == "skipped"
    assert run(due)["status"] == "queued"
    # Then the delivery key is reused and switch-off cancels the pending delivery.
    assert run(due)["status"] == "already_queued"
    assert len(scheduled) == 1
    ai_digest.cancel_queued(db, "Synthetic switch-off")
    assert ai_digest.status(db, 101, NOW.date())["status"] == "failed"


def test_policy_uses_business_date_and_highest_effective_revision(ai_company):
    # Given a new company and two versions effective today, plus one for tomorrow.
    db, _ = ai_company
    assert capabilities.policy_at(db, "price.intelligence", TODAY)["enabled"] is False
    _policy(db, "price.intelligence", {"increase_pct": "10"}, revision=1)
    _policy(db, "price.intelligence", {"increase_pct": "15"}, revision=2)
    _policy(db, "price.intelligence", {"increase_pct": "20"}, revision=3, on=TODAY + timedelta(days=1))
    # When the setup data is read on each business date.
    today = capabilities.policy_at(db, "price.intelligence", TODAY)
    tomorrow = capabilities.policy_at(db, "price.intelligence", TODAY + timedelta(days=1))
    # Then the higher same-day revision applies and the future version waits.
    assert today["revision"] == 2 and today["parameters"]["increase_pct"] == "15"
    assert tomorrow["revision"] == 3


def test_required_supplier_proofs_count_at_the_expiry_boundary(ai_company):
    # Given a supplier with two required proofs, where the GST proof expires in 30 days.
    db, slug = ai_company
    _policy(
        db,
        "supplier.risk",
        {
            "lookback_days": 90,
            "expiry_days": 30,
            "score_scale": 2,
            "late_weight": "40",
            "rejected_weight": "40",
            "document_weight": "20",
        },
    )
    db.execute(
        text(
            "insert into supplier (code, legal_name, status, gst_reg_type) "
            "values ('S', 'Synthetic supplier', 'active', 'regular')"
        )
    )
    db.execute(text("insert into supplier_category (supplier_code, category_code) values ('S', 'CAT')"))
    db.execute(
        text(
            "insert into supplier_document (supplier_code, doc_type, verified, expires_on) "
            "values ('S', 'pan', true, null), ('S', 'gst_cert', true, :expiry)"
        ),
        {"expiry": TODAY + timedelta(days=30)},
    )
    ctx = _ctx(slug, 104, "Buyer")

    # When the scoped buyer reads risk, then the company moves the expiry a day beyond the window.
    def risk():
        return ai_insights.run_capability(db, "supplier.risk", ctx, {"code": "S", "location": "A"}, now=NOW)["rows"][0]

    at = risk()
    db.execute(text("update supplier_document set expires_on = expires_on + 1 where doc_type = 'gst_cert'"))
    after = risk()

    # Then the expiring proof counts at equality and the score excludes unavailable delivery and inspection rates.
    assert at["document_rate"] == "50.00" and at["score"] == "50.00" and len(at["document_refs"]) == 1
    assert after["document_rate"] == "0.00" and after["document_refs"] == []
    assert after["late_rate"] is None and after["rejected_rate"] is None


def test_suggestions_use_the_company_limit_and_exclude_foreign_location_matches(ai_company):
    # Given an exact code, an exact name, a prefix and a code scoped to the other plant.
    db, slug = ai_company
    _policy(db, "request.suggest", {"result_limit": 3})
    db.execute(
        text("""
        insert into item (code, name, base_uom, category_code, active) values
        ('TERMINAL', 'Connector', 'each', 'CAT', true),
        ('T2', 'Terminal', 'each', 'CAT', true),
        ('A-FOREIGN', 'Terminal', 'each', 'CAT', true)
    """)
    )
    db.execute(text("insert into item_location (item_code, location_code) values ('A-FOREIGN', 'B')"))
    ctx = _ctx(slug, 103, "Requester")

    # When the requester searches at Apex and then tries the foreign plant.
    args = {"q": "terminal", "location": "A", "kind": "item"}
    got = ai_insights.run_capability(db, "request.suggest", ctx, args, now=NOW)
    with pytest.raises(HTTPException) as forbidden:
        ai_insights.run_capability(db, "request.suggest", ctx, {**args, "location": "B"}, now=NOW)

    # Then the three scoped matches are returned in rank order and the other plant is refused.
    assert [item["code"] for item in got["rows"]] == ["TERMINAL", "T2", "TB"]
    assert forbidden.value.status_code == 403
