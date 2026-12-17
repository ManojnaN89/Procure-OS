"""Shared by the AI steps that only reword fixed words (block 5's award note, block 6's sourcing notes).

The model is given the template and the engine's figures as text; every number and date in its answer must appear in
that text, else the whole answer is refused and the template stays. Each outcome is an audit row.
"""

import re
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from p2p.ai_steps.adapters import Messages
from p2p.ai_steps.evidence import canonical_unit, contains_text, dates_in, literal_numbers
from p2p.ai_steps.prompts import canonical_json
from p2p.platform import audit
from p2p.platform.sod import Actor


def source_text(template: str, figures: dict[str, Any]) -> str:
    """The template and the engine's figures as text: the only place the model's numbers may come from."""
    return f"{template}\n\nFigures: {canonical_json(figures)}"


def note_messages(system: str, source: str) -> Messages:
    return [{"role": "system", "content": system}, {"role": "user", "content": f"<<<\n{source}\n>>>"}]


_REF = re.compile(r"\b(?:PO|REQ|PR|RFQ|MR|PI|GRN|MO|PRO)-[A-Z0-9][A-Z0-9/-]*", re.I)
_UNIT = re.compile(
    r"\s*(%|percent|(?:calendar |working |business )?days?|weeks?|months?|years?|"
    r"kg(?:s)?|mt|tonnes?|litres?|meters?|metres?|mtr|nos|pieces?|pcs|ea|sets?|boxes?)\b|\s*(%)",
    re.I,
)


def _number_units(source: str) -> set[tuple[Decimal, str]]:
    out = set()
    # Replacing identifiers before scanning keeps document sequence numbers out of prose evidence.
    source = _REF.sub(" ", source)
    for start, end, number in literal_numbers(source):
        before, after = source[:start], source[end:]
        unit = _UNIT.match(after)
        if re.search(r"(?:₹|\b(?:INR|Rs\.?))\s*$", before, re.I):
            name = "INR"
        elif unit:
            written = (unit[1] or unit[2]).lower()
            name = "percent" if written == "%" else canonical_unit(written).removesuffix("s")
        else:
            name = ""
        out.add((number, name))
    return out


def mentions_inr_rate(words: str, amount: Decimal) -> bool:
    for start, end, number in literal_numbers(words):
        if number == amount and re.search(r"(?:₹|\b(?:INR|Rs\.?))\s*$", words[:start], re.I):
            if re.match(r"\s+per\s+unit\b", words[end:], re.I):
                return True
    return False


def invented(words: list[str], source: str) -> list[str]:
    """Numbers or dates in the answer that are not in the source."""
    allowed = _number_units(source)
    known_numbers = {number for number, _ in allowed}
    said = "\n".join(words)
    bad = [
        f"number {n}" + (f" {unit}" if unit else "")
        for n, unit in sorted(_number_units(said))
        if n not in known_numbers or (unit and (n, unit) not in allowed)
    ]
    bad += [f"date {d}" for d in sorted(dates_in(said) - dates_in(source))]
    return bad + [f"document {ref}" for ref in sorted(set(_REF.findall(said))) if not contains_text(source, ref)]


def rejected(
    db: Session, actor: Actor, entity: str, entity_id: Any, reason: str, prompt_version: str, *,
    answer: dict[str, Any] | None = None, model: str | None = None,
) -> None:  # fmt: skip
    audit.record(db, actor, "ai_step.rejected", entity, entity_id, after=answer, reason=reason[:500], model=model,
                 prompt_version=prompt_version)  # fmt: skip


def accepted(
    db: Session, actor: Actor, entity: str, entity_id: Any, answer: dict[str, Any], model: str, prompt_version: str
) -> None:
    audit.record(db, actor, "ai_step.accepted", entity, entity_id, after=answer, model=model,
                 prompt_version=prompt_version)  # fmt: skip
