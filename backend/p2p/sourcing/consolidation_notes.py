"""Writes a consolidation proposal's plain note from its stored figures, never from a new calculation.

The engine has already written the option table, recommendation and template. When the sourcing capability is on and
the kill switch is off, one model may reword that template. The answer must keep the recommended option and rule
version, and every number, date and cause must be in the stored evidence. On any failure the template remains.
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import capabilities
from p2p.ai_steps import consolidation_note, grounded_note
from p2p.formulas.money import format_inr
from p2p.platform import audit
from p2p.platform.sod import Actor

SERVICE = Actor("service", "sourcing")


def record_of(row: Any) -> dict[str, Any]:
    """The proposal's stored evidence: figures, options, assumptions, risks and recommendation."""
    figures = dict(row["figures"] or {})
    options = dict(row["options"] or {})
    return {
        **figures,
        "id": row["id"],
        "recommended": row["recommended"],
        "rule": figures.get("rule") or (row["settings"] or {}).get("rule", ""),
        "rule_version": row["rule_version"],
        "options": options,
        "assumptions": list(row["assumptions"] or []),
        "risks": list(row["risks"] or []),
    }


def template_of(row: Any) -> str:
    """The engine's words; a minimal same-figures fallback if an old proposal has no text."""
    if row["explanation"]:
        return str(row["explanation"])
    figures = dict(row["figures"] or {})
    option = str(row["recommended"] or "A")
    rule = str(figures.get("rule") or (row["settings"] or {}).get("rule") or "the rule in force")
    return (
        f"Option {option}, under consolidation rule {rule}: comparison total "
        f"{format_inr(_decimal(figures.get('total')))} and order total "
        f"{format_inr(_decimal(figures.get('order_total')))}."
    )


def _decimal(value: Any) -> Decimal:
    return Decimal(str(value or "0"))


def model_allowed(db: Session) -> bool:
    """The sourcing switch and the autonomy kill switch both stop model work."""
    if not capabilities.is_on(db, "sourcing"):
        return False
    return not bool(db.execute(text("select kill_switch from autonomy_global where id = 1")).scalar_one())


def explain(db: Session, proposal_id: int, gateway: Any) -> str:
    """Try the model once; keep the template on refusal, a bad number or a wrong cause. Returns template or ai."""
    row = db.execute(text("select * from consolidation_proposal where id = :i"), {"i": proposal_id}).mappings().first()
    if row is None:
        return "template"
    if row["status"] != "proposed":
        return "ai" if row["explanation_source"] == "ai" else "template"
    if row["explanation_source"] == "ai":
        return "ai"
    template = template_of(row)
    if not row["explanation"]:
        db.execute(
            text("update consolidation_proposal set explanation = :n, explanation_source = 'template' where id = :i"),
            {"n": template, "i": proposal_id},
        )
        audit.record(
            db,
            SERVICE,
            "sourcing.consolidation_note",
            "consolidation_proposal",
            proposal_id,
            after={"source": "template", "note": template},
            reason="restored the figures-only template",
        )
        db.commit()
    if not model_allowed(db):
        return "template"

    figures = record_of(row)
    try:
        got = consolidation_note.reword(db, proposal_id, template, figures, gateway)
    except Exception as exc:  # noqa: BLE001 - no model, budget, schema, timeout: the template stands
        db.rollback()
        grounded_note.rejected(
            db,
            consolidation_note.ACTOR,
            consolidation_note.ENTITY,
            proposal_id,
            f"{type(exc).__name__}: {str(exc)[:300]}",
            consolidation_note.PROMPT_VERSION,
        )
        db.commit()
        return "template"
    if got.reasons or got.note is None:
        grounded_note.rejected(
            db,
            consolidation_note.ACTOR,
            consolidation_note.ENTITY,
            proposal_id,
            "; ".join(got.reasons) or "an empty note",
            consolidation_note.PROMPT_VERSION,
            answer=got.answer or None,
            model=got.model,
        )
        db.commit()
        return "template"

    updated = db.execute(
        text(
            "update consolidation_proposal set explanation = :n, explanation_source = 'ai' "
            "where id = :i and status = 'proposed' returning id"
        ),
        {"n": got.note, "i": proposal_id},
    ).first()
    if updated is None:
        current = db.execute(
            text("select explanation_source from consolidation_proposal where id = :i"), {"i": proposal_id}
        ).scalar_one()
        db.rollback()
        grounded_note.rejected(
            db,
            consolidation_note.ACTOR,
            consolidation_note.ENTITY,
            proposal_id,
            "the proposal changed while the model was answering",
            consolidation_note.PROMPT_VERSION,
            answer=got.answer or None,
            model=got.model,
        )
        db.commit()
        return "ai" if current == "ai" else "template"
    if row["recommendation_id"] is not None:
        db.execute(
            text(
                "update recommendation set ai_note = :n, ai_note_model = :m, ai_note_at = :at "
                "where id = :r and status = 'proposed'"
            ),
            {"n": got.note, "m": got.model, "at": datetime.now(UTC), "r": row["recommendation_id"]},
        )
    grounded_note.accepted(
        db,
        consolidation_note.ACTOR,
        consolidation_note.ENTITY,
        proposal_id,
        {**got.answer, "recommendation_id": row["recommendation_id"]},
        got.model or "",
        consolidation_note.PROMPT_VERSION,
    )
    db.commit()
    return "ai"
