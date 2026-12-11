"""Which pairs of duties one person may hold, as versioned data (`sod_rule`, owner 12 Dec).

A row names two duties and a mode, from a date: `block` (never), `needs_independent` (a payment item is paid only when
another signer of its run holds none of its duties) or `allowed_logged` (allowed; each use is an audit row
`sod.exception` and a line of the Manager's monthly review; only for request approval with paying, and the requester
with receiving). A pair with no row in force is blocked: a missing rule never opens a door. Two rows of one pair never
overlap in dates. The hard blocks (`sod.HARD_BLOCKS`) are code, not rows: no setting relaxes them.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import audit
from p2p.platform.sod import Actor

BLOCK, NEEDS_INDEPENDENT, ALLOWED_LOGGED = "block", "needs_independent", "allowed_logged"
PAYER = "payer"
# the duties a payment item may hold, each paired with paying it
PAYER_DUTIES = (
    "requester",
    "request_approver",
    "po_maker",
    "po_approver",
    "receiver",
    "service_confirmer",
    "invoice_approver",
    "advance_requester",
    "bank_changer",
)
# what each pair may be set to (the code implements exactly these; the table's check says the same). A payer pair may
# never drop the independent signer: only approving the request may be merely logged (owner, 12 Dec).
MODES: dict[tuple[str, str], tuple[str, ...]] = {
    **{(duty, PAYER): (BLOCK, NEEDS_INDEPENDENT) for duty in PAYER_DUTIES},
    ("request_approver", PAYER): (BLOCK, NEEDS_INDEPENDENT, ALLOWED_LOGGED),
    ("requester", "receiver"): (BLOCK, ALLOWED_LOGGED),
}
EXCEPTION = "sod.exception"


class SodRuleError(ValueError):
    pass


@dataclass(frozen=True)
class Rule:
    code: str | None  # None: no row in force, so the pair is blocked
    version: int | None
    duty_a: str
    duty_b: str
    mode: str

    @property
    def label(self) -> str:
        return f"{self.code} v{self.version}" if self.code else "no rule in force (blocked)"


def rules_on(db: Session, on: date) -> dict[tuple[str, str], Rule]:
    """Every pair's row in force on the date (the highest version when two overlap); a pair without one is blocked."""
    found: dict[tuple[str, str], Rule] = {}
    for r in db.execute(
        text(
            "select code, version, duty_a, duty_b, mode from sod_rule where effective_from <= :d "
            "and (effective_to is null or effective_to >= :d) order by version, id"
        ),
        {"d": on},
    ).mappings():
        found[(r["duty_a"], r["duty_b"])] = Rule(r["code"], int(r["version"]), r["duty_a"], r["duty_b"], r["mode"])
    for a, b in MODES:
        found.setdefault((a, b), Rule(None, None, a, b, BLOCK))
    return found


def mode_of(db: Session, duty_a: str, duty_b: str, on: date) -> Rule:
    if (duty_a, duty_b) not in MODES:
        raise SodRuleError(f"no segregation rule pairs {duty_a} with {duty_b}")
    return rules_on(db, on)[(duty_a, duty_b)]


def check_row(row: Mapping[str, Any]) -> None:
    pair = (str(row["duty_a"]), str(row["duty_b"]))
    if pair not in MODES:
        raise SodRuleError(f"{row['code']}: {pair[0]} and {pair[1]} are not a pair the platform checks")
    if row["mode"] not in MODES[pair]:
        raise SodRuleError(f"{row['code']}: {pair[0]} and {pair[1]} may be {' or '.join(MODES[pair])}")


def replace_all(db: Session, actor: Actor, rows: Iterable[Mapping[str, Any]], *, note: str | None = None) -> int:
    """A company's own rows replace the platform's (a new company, e.g. a demo reset). Each row: code, version, duty_a,
    duty_b, mode, effective_from, effective_to (optional)."""
    rows = list(rows)
    for row in rows:
        check_row(row)
    before = [dict(r) for r in db.execute(text("select code, version, mode from sod_rule order by id")).mappings()]
    db.execute(text("delete from sod_rule"))
    for row in rows:
        db.execute(
            text(
                "insert into sod_rule (code, version, duty_a, duty_b, mode, note, effective_from, effective_to, "
                "created_by) values (:code, :version, :a, :b, :mode, :note, :f, :t, :by)"
            ),
            {
                "code": row["code"], "version": int(row["version"]), "a": row["duty_a"], "b": row["duty_b"],
                "mode": row["mode"], "note": row.get("note") or note, "f": row["effective_from"],
                "t": row.get("effective_to") or None, "by": actor.identity,
            },
        )  # fmt: skip
    audit.record(
        db, actor, "sod_rule.replace", "sod_rule", "all", before=before,
        after=[{"code": r["code"], "version": int(r["version"]), "mode": r["mode"]} for r in rows], reason=note,
    )  # fmt: skip
    return len(rows)


def record_exception(
    db: Session, actor: Actor, entity: str, entity_id: str, rule: Rule, reason: str, **facts: Any
) -> None:
    """One use of an allowed pair, with its reason and the rule version that allowed it (for the monthly review)."""
    audit.record(
        db, actor, EXCEPTION, entity, entity_id,
        after={"pair": f"{rule.duty_a}+{rule.duty_b}", "mode": rule.mode, **facts},
        reason=reason, rule_version=rule.label,
    )  # fmt: skip
