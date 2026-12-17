"""The baseline settings installed by tenant migration 0279."""

from typing import Any

PAGING = {"page_default": 20, "page_max": 100}
_CAPABILITIES: dict[str, dict[str, Any]] = {
    "feed.read": PAGING,
    "decision.card": {},
    "assistant.act": {"quantity_scale": 4, "proposal_minutes": 30},
    "forecast.demand": {
        "history_months": 3,
        "horizon_months": 2,
        "quantity_scale": 4,
        "adjustments_pct": {"low": "-10", "base": "0", "high": "10"},
    },
    "planning.explain": {"history_months": 3, "unusual_pct": "20"},
    "price.intelligence": {"window_days": 90, "increase_pct": "10"},
    "supplier.risk": {
        "lookback_days": 90,
        "expiry_days": 30,
        "score_scale": 2,
        "late_weight": "40",
        "rejected_weight": "40",
        "document_weight": "20",
    },
    "monitor.stuck": {**PAGING, "wait_days": 2, "escalate_days": 1},
    "digest.daily": {"send_at": "08:00"},
    "spend.insights": {},
    "request.suggest": {"result_limit": 3},
}
BASELINE = {key: {"eval_target": "1", "handover_hours": "8", **settings} for key, settings in _CAPABILITIES.items()}
