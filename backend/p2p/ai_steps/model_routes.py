"""Default routes and the task groups administrators can configure."""

from typing import Any

from p2p.config import get_settings

PROVIDERS = {"anthropic": "Anthropic", "groq": "Groq", "gemini": "Gemini", "nvidia": "NVIDIA"}
TASKS = {
    "extraction": "Document extraction and classification",
    "intake": "Request and demand intake",
    "drafting": "Award, sourcing and other drafts",
    "recommendations": "Recommendations and insights",
    "assistant": "Assistant",
    "negotiation": "Negotiation",
    "need_check": "Need checks",
    "planning": "Planning",
}
STEPS = {
    **dict.fromkeys(
        (
            "quote_reading",
            "invoice_reading",
            "supplier_message",
            "reply_classification",
            "certificate_reading",
            "item_mapping",
        ),
        "extraction",
    ),
    **dict.fromkeys(("request_reading", "demand_intake", "agent_intake"), "intake"),
    **dict.fromkeys(
        ("forward_buy_note", "award_note", "award_reason", "sourcing_note", "consolidation_note"), "drafting"
    ),
    **dict.fromkeys(
        ("recommendation", "ai_insight", "agent_invoice_exceptions", "cost_recipe", "driver_move"), "recommendations"
    ),
    **dict.fromkeys(("agent", "assistant"), "assistant"),
    **dict.fromkeys(("negotiation", "negotiation_note", "negotiation_draft"), "negotiation"),
    **dict.fromkeys(("need_check", "need_check_note"), "need_check"),
    **dict.fromkeys(("planning", "planning_note"), "planning"),
}
HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"
DEFAULT_MODELS = {
    "anthropic": SONNET,
    "groq": "openai/gpt-oss-120b",
    "gemini": "gemini-2.5-flash",
    "nvidia": "poolside/laguna-xs-2.1",
}


def task_of(step: str) -> str:
    name = step.removesuffix(".strong")
    return STEPS.get(name, name if name in TASKS else "drafting")


def effort_of(step: str) -> str:
    return "low" if task_of(step) in {"extraction", "intake"} else "medium"


def default_route(step: str) -> list[tuple[Any, ...]]:
    effort = effort_of(step)
    if step.endswith(".strong"):
        return [
            ("groq", DEFAULT_MODELS["groq"], {"reasoning_effort": "medium"}),
            ("gemini", DEFAULT_MODELS["gemini"]),
            ("nvidia", "nvidia/nemotron-3-ultra-550b-a55b"),
        ]
    groq = "openai/gpt-oss-20b" if effort == "low" and step != "invoice_reading" else DEFAULT_MODELS["groq"]
    return [
        ("anthropic", HAIKU if effort == "low" else SONNET),
        ("groq", groq, {"reasoning_effort": effort}),
        ("gemini", DEFAULT_MODELS["gemini"]),
        ("nvidia", DEFAULT_MODELS["nvidia"]),
    ]


DEFAULT_ROUTES = {step: default_route(step) for step in (*STEPS, *TASKS, "default")}
DEFAULT_ROUTES.update(
    {f"{step}.strong": default_route(f"{step}.strong") for step in STEPS if task_of(step) in {"extraction", "intake"}}
)


def environment_route(step: str, routes: dict[str, list[tuple[Any, ...]]]) -> list[tuple[Any, ...]]:
    if routes is DEFAULT_ROUTES:
        return default_route(step)
    return routes.get(step) or routes.get(task_of(step)) or routes.get("default") or default_route(step)


def model_key(provider: str) -> str:
    return str(getattr(get_settings(), f"{provider}_api_key", ""))
