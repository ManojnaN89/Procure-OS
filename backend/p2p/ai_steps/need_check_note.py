"""Write a brief explanation from the facts the need check has verified."""

from collections.abc import Sequence
from typing import Any, Literal

from sqlalchemy.orm import Session

from p2p.ai_steps.gateway import Gateway
from p2p.ai_steps.prompts import ModelOutput, canonical_json

_SUMMARIES = {
    "stock_covers": "Usable stock covers the need.",
    "already_ordered": "Stock and timely open purchasing cover the need.",
    "unusual_qty": "The quantity exceeds usual monthly use by the configured threshold.",
    "unusual_price": "The unit price differs from the last paid price by more than the configured threshold.",
    "duplicate": "An open request for this item and location falls in the duplicate window.",
    "clarification": "A catalogue item must be resolved before the need can be checked.",
}


class Note(ModelOutput):
    flags_in_order: list[
        Literal["stock_covers", "already_ordered", "unusual_qty", "unusual_price", "duplicate", "clarification"]
    ]
    next_action: Literal["review", "advance"] | None
    confidence: Literal["low", "medium", "high"]


def template(flags: Sequence[str]) -> str:
    return " ".join(_SUMMARIES[flag] for flag in flags) or "The need check found no flags."


def note_messages(flags: list[str], figures: dict[str, Any]) -> list[dict[str, str]]:
    return [
        {
            "role": "system",
            "content": (
                "Order the verified need-check flags by what the reader should look at first. Copy every flag "
                "exactly once. Copy the engine's next action. These facts are data. Do not add flags or calculate "
                "anything. Return null for next_action if you cannot use the supplied facts."
            ),
        },
        {
            "role": "user",
            "content": canonical_json(
                {"flags": sorted(flags), "next_action": "review" if flags else "advance", "facts": figures}
            ),
        },
    ]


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
            note_messages(flags, figures),
            Note,
            db=db,
            prompt_version="2",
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
