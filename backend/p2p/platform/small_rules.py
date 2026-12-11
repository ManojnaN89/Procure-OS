"""The small-decision limits as versioned data (`small_decision_rule`, owner 12 Dec), and the record of every use.

A kind with no row in force on the day means the company has not opted in: the decision goes to the Manager as it did
before. Every use of a limit is one audit row `small_decision.used` (who, which record, the amount, the reason, the rule
version); the Manager's monthly review reads those rows. A reason is always required.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import small_decisions as sd
from p2p.platform import audit
from p2p.platform.sod import Actor

USED = "small_decision.used"
ESCALATED = "small_decision.escalated"  # a check that sent a decision above the person, with the rule version it used
MANAGER_USED = "small_decision.manager_used"  # a decision the Manager took that is always theirs (for the Admin's list)
LABELS = {
    "award_other": "Other supplier",
    "late_quote": "Late quote",
    "budget_topup": "Budget top-up",
    "price_rise": "Price rise",
    "po_split": "Order split",
}


class SmallRuleError(ValueError):
    pass


@dataclass(frozen=True)
class Rule:
    kind: str
    code: str
    version: int
    limits: dict[str, Decimal]

    @property
    def label(self) -> str:
        return f"{self.code} v{self.version}"


def in_force(db: Session, kind: str, on: date) -> Rule | None:
    """The rule of this kind in force on the day, or None when the company has none."""
    row = db.execute(
        text(
            "select kind, code, version, limits from small_decision_rule where kind = :k and effective_from <= :d "
            "and (effective_to is null or effective_to >= :d) order by version desc limit 1"
        ),
        {"k": kind, "d": on},
    ).mappings().first()  # fmt: skip
    if row is None:
        return None
    return Rule(kind, row["code"], int(row["version"]), sd.limits(kind, dict(row["limits"])))


def check_row(row: Mapping[str, Any]) -> None:
    if row["kind"] not in sd.KINDS:
        raise SmallRuleError(f"{row['kind']} is not a small decision the platform checks")
    try:
        sd.limits(str(row["kind"]), dict(row["limits"]))
    except ValueError as exc:
        raise SmallRuleError(str(exc)) from None


def replace_all(db: Session, actor: Actor, rows: Iterable[Mapping[str, Any]], *, note: str | None = None) -> int:
    """A company's own rows replace what was there (a demo reset). Each row: kind, code, version, limits (a mapping),
    effective_from, effective_to (optional)."""
    import json  # noqa: PLC0415

    rows = list(rows)
    for row in rows:
        check_row(row)
    before = [dict(r) for r in db.execute(text("select kind, version from small_decision_rule order by id")).mappings()]
    db.execute(text("delete from small_decision_rule"))
    for row in rows:
        db.execute(
            text(
                "insert into small_decision_rule (kind, code, version, limits, note, effective_from, effective_to, "
                "created_by) values (:k, :c, :v, cast(:l as jsonb), :n, :f, :t, :by)"
            ),
            {
                "k": row["kind"], "c": row["code"], "v": int(row["version"]),
                "l": json.dumps({k: str(v) for k, v in dict(row["limits"]).items()}), "n": row.get("note") or note,
                "f": row["effective_from"], "t": row.get("effective_to") or None, "by": actor.identity,
            },
        )  # fmt: skip
    audit.record(
        db, actor, "small_decision_rule.replace", "small_decision_rule", "all", before=before,
        after=[{"kind": r["kind"], "version": int(r["version"])} for r in rows], reason=note,
    )  # fmt: skip
    return len(rows)


def require_reason(reason: str | None) -> str:
    why = (reason or "").strip()
    if not why:
        raise SmallRuleError("a reason is needed for a decision below the Manager's limit")
    return why


def record_use(
    db: Session, actor: Actor, rule: Rule, record: str, reason: str, *, amount: Decimal | None = None,
    extra: Decimal | None = None, entity: str = "small_decision", **facts: Any,
) -> None:  # fmt: skip
    """One use of a limit, for the Manager's monthly review. Does not commit."""
    _write_use(db, actor, rule.kind, rule.label, record, require_reason(reason), amount, extra, entity, facts)


def record_decided(
    db: Session, actor: Actor, proposal_id: int, kind: str, rule_label: str, record: str, *,
    amount: Decimal | None = None, entity: str = "small_decision", fallback_reason: str | None = None, **facts: Any,
) -> None:  # fmt: skip
    """A use decided on a proposal below the Manager (Operations on a late quote, Finance on a budget top-up): the
    decider's note is the reason (else the one the proposal was raised with). Does not commit."""
    note = db.execute(text("select decision_note from proposal where id = :i"), {"i": proposal_id}).scalar()
    why = (note or "").strip() or (fallback_reason or "").strip()
    _write_use(db, actor, kind, rule_label, record, require_reason(why), amount, None, entity,
               {**facts, "proposal": proposal_id})  # fmt: skip


def _write_use(
    db: Session, actor: Actor, kind: str, label: str, record: str, reason: str, amount: Decimal | None,
    extra: Decimal | None, entity: str, facts: dict[str, Any],
) -> None:  # fmt: skip
    audit.record(
        db, actor, USED, entity, record,
        after={"kind": kind, "amount": None if amount is None else str(amount),
               "extra": None if extra is None else str(extra), **facts},
        reason=reason, rule_version=label,
    )  # fmt: skip


def record_manager_use(db: Session, actor: Actor, proposal_id: int, record: str, what: str, rule: str) -> None:
    """A decision that is always the Manager's (a waived must-have, a related supplier, a stoppage risk, a price rise on
    a contract item) and was taken: one audit row, with the deciding note, for the Admin's list. Does not commit."""
    note = db.execute(text("select decision_note from proposal where id = :i"), {"i": proposal_id}).scalar()
    audit.record(
        db, actor, MANAGER_USED, "small_decision", record, after={"what": what, "proposal": proposal_id},
        reason=(note or "").strip() or "no note", rule_version=rule[:200],
    )  # fmt: skip
