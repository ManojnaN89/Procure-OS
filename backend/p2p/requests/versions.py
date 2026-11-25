"""A request's versions: the request as it was when it was submitted, and whether an approval is still good for it.

An approver agrees to lines, quantities, dates and charges, not to a number. So every submission keeps the request
as it was (`request_version.snapshot`), with a digest of those facts; each approval step is bound to the version
it was handed; and before a step decides, the facts of the request are compared with that version. A difference
is a stale approval: the request goes back to its requester to be submitted again, rather than being approved on
lines the approver never saw (G8 — an ERP demand change can move a need-by after submission).

The snapshot is plain data (no money arithmetic): quantities and prices as text, in the order they were read.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.money import format_inr, format_qty
from p2p.formulas.words import count
from p2p.platform import audit
from p2p.platform.sod import Actor

# what a version says about the request itself: a change to any of these is a different thing to approve
HEADER = (
    "requester",
    "department_code",
    "ship_to_location",
    "type",
    "priority",
    "project_code",
    "need_by",
    "justification",
    "legal_entity_code",
)
# and about a line
LINE = (
    "item_code",
    "free_text",
    "qty",
    "uom",
    "base_qty",
    "est_price",
    "need_by",
    "delivery_location",
    "cost_centre_code",
    "gl_code",
    "category_code",
    "project_code",
    "reason",
    "stock_qty",
)
# and about an allocation
ALLOCATION = ("cost_centre_code", "gl_code", "project_code", "qty", "pct", "amount")


class VersionError(Exception):
    """The version asked for does not exist, or the request cannot be versioned now."""


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def snapshot(db: Session, request_no: str) -> dict[str, Any]:
    """The request as it is now: its header, every line that is not cancelled, and each line's allocations."""
    req = db.execute(text("select * from request where no = :n"), {"n": request_no}).mappings().first()
    if req is None:
        raise VersionError(f"request {request_no} does not exist")
    lines = [
        dict(r)
        for r in db.execute(
            text(
                "select line_no, item_code, free_text, qty, uom, base_qty, est_price, need_by, delivery_location, "
                "cost_centre_code, gl_code, category_code, project_code, reason, stock_qty "
                "from request_line where request_no = :n and status <> 'cancelled' order by line_no"
            ),
            {"n": request_no},
        ).mappings()
    ]
    allocations = allocations_of(db, request_no)
    return {
        "no": request_no,
        "header": {key: _text(req[key]) for key in HEADER if key in req} | {"total_value": _text(req["total_value"])},
        "lines": [
            {"line_no": int(ln["line_no"])}
            | {key: _text(ln[key]) for key in LINE if key in ln}
            | {"allocations": allocations.get(int(ln["line_no"]), [])}
            for ln in lines
        ],
    }


def allocations_of(db: Session, request_no: str) -> dict[int, list[dict[str, Any]]]:
    """Each line's allocations, in their order."""
    out: dict[int, list[dict[str, Any]]] = {}
    for r in db.execute(
        text(
            "select line_no, seq, cost_centre_code, gl_code, project_code, qty, pct, amount from pr_line_allocation "
            "where request_no = :n order by line_no, seq"
        ),
        {"n": request_no},
    ).mappings():
        out.setdefault(int(r["line_no"]), []).append(
            {key: _text(r[key]) for key in ALLOCATION if key in r} | {"seq": int(r["seq"])}
        )
    return out


def digest(snap: dict[str, Any]) -> str:
    """A stable fingerprint of a snapshot: the same facts give the same digest."""
    return hashlib.sha256(json.dumps(snap, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def record(
    db: Session,
    request_no: str,
    actor: Actor,
    *,
    reason: str,
    round_no: int = 0,
    rule_code: str | None = None,
    rule_version: int | None = None,
) -> int:
    """Keep the request as it is now as the next version, and make it the version in play. The caller commits."""
    snap = snapshot(db, request_no)
    version = int(
        db.execute(
            text("select coalesce(max(version), 0) + 1 from request_version where request_no = :n"), {"n": request_no}
        ).scalar_one()
    )
    db.execute(
        text("update request_version set status = 'superseded' where request_no = :n and status = 'submitted'"),
        {"n": request_no},
    )
    db.execute(
        text(
            "insert into request_version (request_no, version, status, round, rule_code, rule_version, total_value, "
            "digest, snapshot, made_by, reason) values (:n, :v, 'submitted', :r, :rc, :rv, :t, :d, cast(:s as jsonb), :by, :why)"
        ),
        {
            "n": request_no,
            "v": version,
            "r": round_no,
            "rc": rule_code,
            "rv": rule_version,
            "t": Decimal(snap["header"]["total_value"] or 0),
            "d": digest(snap),
            "s": json.dumps(snap),
            "by": actor.id,
            "why": reason,
        },
    )
    db.execute(text("update request set version = :v where no = :n"), {"v": version, "n": request_no})
    audit.record(
        db,
        actor,
        "request.version",
        "request",
        request_no,
        after={
            "version": version,
            "digest": digest(snap),
            "lines": len(snap["lines"]),
            "total_value": snap["header"]["total_value"],
        },
        reason=reason,
    )
    return version


def get(db: Session, request_no: str, version: int) -> dict[str, Any]:
    row = (
        db.execute(
            text("select * from request_version where request_no = :n and version = :v"),
            {"n": request_no, "v": version},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise VersionError(f"request {request_no} has no version {version}")
    return dict(row)


def latest(db: Session, request_no: str) -> dict[str, Any] | None:
    row = (
        db.execute(
            text("select * from request_version where request_no = :n order by version desc limit 1"),
            {"n": request_no},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def close(db: Session, request_no: str, version: int | None, status: str, *, by: str, reason: str = "") -> None:
    """Say how a version ended: approved, returned, rejected. The caller commits."""
    if not version:
        return
    db.execute(
        text(
            "update request_version set status = :s, decided_at = now(), decided_by = :by, "
            "reason = coalesce(nullif(:why, ''), reason) where request_no = :n and version = :v"
        ),
        {"s": status, "by": by, "why": reason, "n": request_no, "v": version},
    )


# ---- is the approval still good for this request? ---------------------------------------------


def _money(value: Any) -> str:
    return format_inr(Decimal(value or 0))


def _when(value: Any) -> str:
    return "no date" if not value else date.fromisoformat(str(value)).strftime("%d %b %Y")


def differences(old: dict[str, Any], now: dict[str, Any]) -> list[str]:
    """What changed between the version an approver was given and the request as it is now, in words.

    Only what a person agrees to counts: the lines and their quantities, dates, charges and allocations, and the
    value of the request. A cancelled line is gone from both sides, so cancelling one counts as a difference.
    """
    out: list[str] = []
    before, after = old["header"], now["header"]
    if before.get("need_by") != after.get("need_by"):
        out.append(
            f"the request's need-by date moved from {_when(before.get('need_by'))} to {_when(after.get('need_by'))}"
        )
    if before.get("ship_to_location") != after.get("ship_to_location"):
        out.append(
            f"the delivery place changed from {before.get('ship_to_location')} to {after.get('ship_to_location')}"
        )
    if before.get("priority") != after.get("priority"):
        out.append(f"the priority changed from {before.get('priority')} to {after.get('priority')}")
    old_lines: dict[int, dict[str, Any]] = {int(str(ln["line_no"])): ln for ln in old["lines"]}
    new_lines: dict[int, dict[str, Any]] = {int(str(ln["line_no"])): ln for ln in now["lines"]}
    for line_no in sorted(set(old_lines) | set(new_lines)):
        was, is_now = old_lines.get(line_no), new_lines.get(line_no)
        if was is None and is_now is not None:
            out.append(
                f"line {line_no} was added ({format_qty(Decimal(str(is_now.get('qty') or 0)))} {is_now.get('uom') or ''})".rstrip()
            )
            continue
        if is_now is None:
            out.append(f"line {line_no} was removed or cancelled")
            continue
        if was is None:  # unreachable, both are None
            continue
        if was.get("qty") != is_now.get("qty"):
            out.append(
                f"line {line_no}'s quantity changed from {format_qty(Decimal(str(was.get('qty'))))} "
                f"to {format_qty(Decimal(str(is_now.get('qty'))))}"
            )
        if was.get("need_by") != is_now.get("need_by"):
            out.append(
                f"line {line_no}'s need-by date moved from {_when(was.get('need_by'))} to {_when(is_now.get('need_by'))}"
            )
        if was.get("est_price") != is_now.get("est_price"):
            out.append(
                f"line {line_no}'s estimate changed from {_money(was.get('est_price'))} "
                f"to {_money(is_now.get('est_price'))}"
            )
        if (was.get("delivery_location"), was.get("cost_centre_code"), was.get("gl_code"), was.get("project_code")) != (
            is_now.get("delivery_location"),
            is_now.get("cost_centre_code"),
            is_now.get("gl_code"),
            is_now.get("project_code"),
        ):
            out.append(f"line {line_no} is charged or delivered differently")
        if was.get("item_code") != is_now.get("item_code"):
            out.append(f"line {line_no} is for another item")
        was_alloc = [(a.get("cost_centre_code"), a.get("gl_code"), a.get("project_code"), a.get("qty"), a.get("pct"), a.get("amount")) for a in was.get("allocations") or []]  # fmt: skip
        now_alloc = [(a.get("cost_centre_code"), a.get("gl_code"), a.get("project_code"), a.get("qty"), a.get("pct"), a.get("amount")) for a in is_now.get("allocations") or []]  # fmt: skip
        if was_alloc != now_alloc:
            out.append(
                f"line {line_no}'s allocations changed "
                f"({count(len(was_alloc), 'part')} to {count(len(now_alloc), 'part')})"
            )
    if before.get("total_value") != after.get("total_value"):
        out.append(
            f"the request's value changed from {_money(before.get('total_value'))} to {_money(after.get('total_value'))}"
        )
    return out


def stale_for(db: Session, request_no: str, version: int | None) -> list[str]:
    """What changed since the version an approver's step was given (`[]` when nothing did).

    A step with no version (opened before versions existed) is bound to the facts as they are now: the first
    decision keeps them as its version, and the audit says so.
    """
    if not version:
        return []
    old = get(db, request_no, version)
    return differences(dict(old["snapshot"]), snapshot(db, request_no))


@dataclass(frozen=True)
class History:
    request_no: str
    versions: list[dict[str, Any]]


def history(db: Session, request_no: str) -> History:
    """Every version of a request, newest first, with what each one was worth and how it ended."""
    rows = [
        dict(r)
        for r in db.execute(
            text(
                "select version, status, round, rule_code, rule_version, total_value, made_at, made_by, reason, "
                "decided_at, decided_by from request_version where request_no = :n order by version desc"
            ),
            {"n": request_no},
        ).mappings()
    ]
    return History(request_no, rows)
