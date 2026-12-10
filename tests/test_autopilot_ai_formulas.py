"""Database-free scenario checks for the Step 10 calculations and contracts."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from p2p.agents import ai_digest, ai_feed, ai_insights, capabilities
from p2p.formulas import ai_insights as formula
from p2p.formulas.calendar import BusinessCalendar
from p2p.platform import permissions, routing
from p2p.platform.autopilot_ai_api import router

D = Decimal


def test_complete_months_make_exact_forecast_candidates_and_absence_is_not_zero():
    # Given three complete months and three versioned adjustments.
    history = [D(80), D(100), D(120)]
    adjustments = {"low": D(-10), "base": D(0), "high": D(10)}

    # When the engine calculates a forecast spanning a year boundary.
    forecast = formula.forecast(history, adjustments, 4)
    targets = [formula.month_at(date(2026, 11, 30), offset) for offset in (1, 2)]

    # Then quantities are exact and missing months differ from observed zero.
    assert forecast == (D(100), {"low": D(90), "base": D(100), "high": D(110)})
    assert targets == [date(2026, 12, 1), date(2027, 1, 1)]
    assert formula.forecast([D(0), D(100), D(200)], adjustments, 4) == forecast
    assert formula.forecast([None, D(100), D(200)], adjustments, 4) is None


@pytest.mark.parametrize(("demand", "flagged"), [("120", False), ("120.0001", True)])
def test_unusual_demand_uses_a_strict_increase(demand, flagged):
    # Given a baseline of 100 and a 20 percent increase threshold.
    # When the new demand is at or just over the boundary.
    got = formula.unusual(D(demand), D(100), D(20))
    # Then only a strict increase above the boundary raises the flag.
    assert got is flagged


@pytest.mark.parametrize(("proposed", "expected"), [("110.00", "10"), ("110.01", "10.01")])
def test_price_trend_and_variance_keep_the_paisa_boundary(proposed, expected):
    # Given verified reference prices of 80.00 and 100.00.
    first, last = D("80.00"), D("100.00")
    # When a proposed price is compared with the last paid price.
    variance = formula.variance(D(proposed), last)
    # Then exactly 10% is distinct from one paisa above the threshold.
    assert formula.variance(last, first) == D(25)
    assert variance == D(expected)
    assert (variance > D(10)) is (proposed == "110.01")
    assert formula.variance(last, D(0)) is None


@pytest.mark.parametrize(("documents", "expected"), [(1, "40"), (0, "30")])
def test_supplier_score_renormalizes_weights_when_a_rate_is_unavailable(documents, expected):
    # Given half the orders late, a quarter of inspected units rejected and two required proofs.
    weights = [D(40), D(40), D(20)]
    # When there is one proof at risk or all proofs are outside the window.
    _, score = formula.risk([(D(1), D(2)), (D(1), D(4)), (D(documents), D(2))], weights, 2)
    # Then the score preserves exact rates and absent denominators produce null.
    assert score == D(expected)
    assert formula.risk([(D(1), D(2)), (D(0), D(0)), (D(0), D(0))], weights, 2)[1] == D(50)
    assert formula.risk([(D(0), D(0))] * 3, weights, 2)[1] is None


def test_feed_undo_is_visible_before_expiry_and_disappears_at_equality():
    # Given a queued automatic PO with a persisted undo deadline.
    deadline = datetime(2026, 11, 6, 11, tzinfo=UTC)
    row = {
        "id": 1,
        "capability": "po.issue",
        "case_key": "po:PO-12",
        "subject_type": "po",
        "subject_ref": "PO-12",
        "subject_version": "3",
        "occurred_at": deadline - timedelta(hours=1),
        "outcome": "queued",
        "why": "eligible",
        "fact_refs": [],
        "run_id": None,
        "recommendation_id": None,
        "undo_deadline": deadline,
        "undo_ref": "11",
    }
    # When the buyer reads the row one millisecond before and at the deadline.
    before = ai_feed.render(row, deadline - timedelta(milliseconds=1), can_undo=True)
    at = ai_feed.render(row, deadline, can_undo=True)
    # Then only the first response offers the undo action.
    assert before["undo"]["path"] == "/api/ai/feed/1/undo"
    assert at["undo"] is None


@pytest.mark.parametrize(
    "reply",
    [
        {"option_id": "unknown", "wording_key": "safe", "evidence_ids": ["f"]},
        {"option_id": "known", "wording_key": "safe", "evidence_ids": ["hidden"]},
        {"option_id": "known", "wording_key": "safe", "evidence_ids": ["f"], "qty": 1000},
        {"option_id": "known", "wording_key": "safe", "evidence_ids": [50]},
    ],
)
def test_model_cannot_supply_numbers_or_unknown_evidence(reply):
    # Given one fact and one approved option.
    facts = [{"id": "f", "value": "50"}]
    options = [{"id": "known", "wording_key": "safe", "evidence_ids": ["f"]}]
    # When the model supplies invented values or IDs.
    picked = ai_insights.pick("forecast.demand", facts, options, lambda _: reply)
    # Then the deterministic fallback can be used.
    assert picked is None


def test_suggestions_rank_exact_code_then_name_prefix_and_tokens():
    # Given four matching items and an unrelated item.
    records = [
        ("T4", "Large terminal"),
        ("T3", "Terminal box"),
        ("T2", "Terminal"),
        ("Terminal", "Spare"),
        ("T5", "Cable"),
    ]
    # When candidates are ranked for the requested term.
    matches = sorted(
        (rank, code) for code, name in records if (rank := formula.rank_match("Terminal", code, name)) is not None
    )
    # Then the company can take its configured number from the stable ordering.
    assert [code for _, code in matches] == ["Terminal", "T2", "T3", "T4"]
    assert [code for _, code in matches[:2]] == ["Terminal", "T2"]


def test_working_day_boundary_skips_the_weekend_and_company_local_digest_time():
    # Given a Friday case and a company with a two-working-day wait.
    calendar = BusinessCalendar.of()
    start = date(2026, 11, 6)
    # When its first route and next escalation become eligible.
    due = calendar.add_working_days(start, 2)
    escalates = calendar.add_working_days(due, 1)
    # Then Tuesday is the routing boundary, Wednesday is the next escalation date.
    assert due == date(2026, 11, 10)
    assert escalates == date(2026, 11, 11)
    assert ai_digest._send_at({"send_at": "08:00"}).isoformat() == "08:00:00"


def test_ai_api_requires_a_bearer_token_and_returns_structured_errors():
    # Given the integrated router without bearer credentials.
    app = FastAPI()
    app.include_router(router)
    # When an anonymous caller requests a private digest.
    response = TestClient(app).get("/api/ai/digest")
    # Then no tenant lookup occurs and the response has the AI error shape.
    assert response.status_code == 401
    assert response.json() == {"detail": "Login required", "code": "unauthenticated"}


def test_fractional_settings_are_not_silently_truncated():
    # Given a company with a fractional paging cap.
    # When the service reads the cap as an integer.
    with pytest.raises(capabilities.AIError) as exc:
        capabilities.int_param({"page_max": "1.5"}, "page_max")
    # Then the bad policy is reported rather than used.
    assert exc.value.code == "invalid_policy"


def test_ai_reads_refuse_a_requester_before_validating_the_request(monkeypatch):
    # Given a signed-in requester who can raise and view their own requests.
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[routing.tenant_context] = lambda: routing.TenantContext("synthetic", 1, "Requester")
    app.dependency_overrides[routing.tenant_session] = lambda: None
    monkeypatch.setattr(
        permissions,
        "can_anywhere",
        lambda db, uid, action: action in {"request.create", "request.view_own"},
    )

    # When the requester opens a read, including requests with missing or malformed parameters.
    paths = (
        "/digest?on=invalid",
        "/monitor?after_id=-1",
        "/request-suggestions",
        "/price",
        "/price?item_code=ITEM&location=WH&uom=EA",
        "/supplier-risk/SUPPLIER",
        "/spend",
        "/setup/capabilities/unknown",
    )
    with TestClient(app) as client:
        # the feed and a card are open to a requester (scoped to their own requests), so a malformed read is a validation answer
        assert client.get("/api/ai/feed?limit=0").status_code == 422
        assert client.get("/api/ai/cards/invalid").status_code == 422  # a card is read within its own record
        for path in paths:
            response = client.get(f"/api/ai{path}")

            # Then the permission dependency refuses the request before the handler or validation responds.
            assert response.status_code == 403, (path, response.json())
            assert response.json()["code"] == "forbidden"
            assert response.json()["detail"].startswith("You need permission")
