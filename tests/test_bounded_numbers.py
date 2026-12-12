"""A number too long for its column is refused at the door (422), never a numeric overflow from the database (500)."""

from datetime import date
from decimal import Decimal as D
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from p2p.platform import admin_api, buying_rules_api, setup_api

HUGE = ["1E+400", 1e300, "1000000000000000000"]
DAY = date(2026, 12, 1)


def _fails(model: type[BaseModel], body: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(body)


@pytest.mark.parametrize("huge", HUGE)
def test_an_approval_limit_too_large_is_refused(huge: Any) -> None:
    # Given an approval limit far beyond any column, when it is sent, then it is a validation error (FastAPI: 422)
    _fails(setup_api.LimitBody, {"document": "po", "max_value": huge})
    _fails(admin_api.NewLimit, {"document": "po", "max_value": huge})


@pytest.mark.parametrize("huge", HUGE)
def test_buying_rule_numbers_too_large_are_refused(huge: Any) -> None:
    weights = {"price": "50", "delivery": "30", "quality": "15", "payment_terms": "5"}
    selection = {"method": "weighted", "tie_break": [], "input_credit": True, "effective_from": DAY, "weights": weights}
    _fails(buying_rules_api.SelectionVersion, {**selection, "weights": {**weights, "price": huge}})
    _fails(buying_rules_api.SelectionVersion, {**selection, "split_min_saving_pct": huge})
    _fails(buying_rules_api.TouchlessVersion, {"price_pct": huge, "effective_from": DAY})
    _fails(buying_rules_api.TouchlessVersion, {"price_pct": "2", "value_limit": huge, "effective_from": DAY})
    for field in ("min_gap_pct", "holding_cost_pct_month", "min_net_saving_inr", "storage_max_qty"):
        _fails(buying_rules_api.ForwardVersion, {field: huge, "effective_from": DAY})
    _fails(buying_rules_api.NonPoVersion, {"category_code": "UTL", "max_value": huge, "effective_from": DAY})
    _fails(buying_rules_api.RouteVersion, {"values": {"two_quotes_from": huge}, "effective_from": DAY})
    _fails(buying_rules_api.ThresholdVersion, {"values": {"min_saving_inr": huge}, "effective_from": DAY})


@pytest.mark.parametrize("huge", [10**12, -(10**12)])
def test_whole_numbers_past_an_integer_column_are_refused(huge: int) -> None:
    for field in ("min_trend_months", "max_cover_months", "shelf_life_months"):
        _fails(buying_rules_api.ForwardVersion, {field: huge, "effective_from": DAY})
    weights = {"price": "50", "delivery": "30", "quality": "15", "payment_terms": "5"}
    selection = {"method": "weighted", "tie_break": [], "input_credit": True, "effective_from": DAY, "weights": weights}
    _fails(buying_rules_api.SelectionVersion, {**selection, "max_suppliers": huge})


def test_money_past_the_paisa_is_refused() -> None:
    _fails(setup_api.LimitBody, {"document": "po", "max_value": "100000.005"})


def test_ordinary_values_still_pass_unchanged() -> None:
    # Given the values the demo companies and the screens send, then they are read exactly as before
    limit = setup_api.LimitBody.model_validate({"document": "po", "max_value": "999999999999.99"})
    assert limit.max_value == D("999999999999.99")
    touchless = buying_rules_api.TouchlessVersion.model_validate(
        {"price_pct": 2.5, "value_limit": "100000.00", "effective_from": DAY}
    )
    assert (touchless.price_pct, touchless.value_limit) == (D("2.5"), D("100000.00"))
    forward = buying_rules_api.ForwardVersion.model_validate(
        {"min_gap_pct": "5.0000", "storage_max_qty": "1200.5", "effective_from": DAY}
    )
    assert (forward.min_gap_pct, forward.storage_max_qty) == (D("5.0000"), D("1200.5"))
    assert (
        buying_rules_api.ForwardVersion.model_validate(
            {"max_cover_months": "3", "effective_from": DAY}
        ).max_cover_months
        == 3
    )
    route = buying_rules_api.RouteVersion.model_validate(
        {"values": {"three_quotes_above": "200000.00", "window_days": "30"}, "effective_from": DAY}
    )
    assert route.values == {"three_quotes_above": D("200000.00"), "window_days": D("30")}
