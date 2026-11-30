"""Write a brief explanation from the facts the need check has verified."""

from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy.orm import Session

from p2p.ai_steps.gateway import Gateway

_SUMMARIES = {
    "stock_covers": "Usable stock covers the need.",
    "already_ordered": "Stock and timely open purchasing cover the need.",
    "unusual_qty": "The quantity exceeds usual monthly use by the configured threshold.",
    "unusual_price": "The unit price differs from the last paid price by more than the configured threshold.",
    "duplicate": "An open request for this item and location falls in the duplicate window.",
    "clarification": "A catalogue item must be resolved before the need can be checked.",
}


class Note(BaseModel):
    flags_in_order: list[str]
    next_action: Literal["review", "advance"]
    confidence: Literal["low", "medium", "high"]


def template(flags: list[str]) -> str:
    return " ".join(_SUMMARIES[flag] for flag in flags) or "The need check found no flags."


def explain(
    flags: list[str],
    figures: dict[str, Any],
    *,
    db: Session | None = None,
    gateway: Gateway | None = None,
) -> dict[str, str]:
    action = "review" if flags else "advance"
    fallback = {"note": template(flags), "grounding": "template", "confidence": "deterministic", "next_action": action}
    if gateway is None:
        return fallback
    try:
        result = gateway.extract(
            "need_check_note",
            [
                {
                    "role": "system",
                    "content": (
                        "Order the verified need-check flags by what the reader should look at first. Copy every flag "
                        "exactly once. Copy the engine's next action. Do not add flags or calculate anything."
                    ),
                },
                {"role": "user", "content": str({"flags": flags, "next_action": action, "facts": figures})},
            ],
            Note,
            db=db,
            prompt_version="1",
        ).value
    except Exception:  # noqa: BLE001 - use the evidence-based template if the provider is unavailable
        return fallback
    if result.next_action != action or sorted(result.flags_in_order) != sorted(flags):
        return fallback
    return {
        "note": template(result.flags_in_order),
        "grounding": "verified",
        "confidence": result.confidence,
        "next_action": action,
    }
