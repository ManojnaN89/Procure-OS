"""An award with too few counting quotes waits for the Manager (R9), one award proposal at a time per RFQ.

While such a proposal (or a period award's `rfq.award_approve`) is pending, another award of the same RFQ is refused.
The RFQ shows 'award_proposed' while it waits and goes back to 'sent' when the proposal is rejected, expires or the
buyer withdraws it. Approving a proposal whose lines were awarded since closes it with the reason; nothing runs.
"""

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST
from p2p.formulas.money import format_qty, round_money
from p2p.platform import audit, permissions, proposals
from p2p.platform.sod import Actor

ACTION = "rfq.award_short"
PERIOD_ACTION = "rfq.award_approve"  # sourcing/award_approval.py names it; sourcing builds on orders
PERMISSION = "sourcing.route_approve"
LATE_PERMISSION = (
    "award.decide_late"  # a late quote with stock cover beyond the buyer's limit: Operations (owner, 12 Dec)
)
WAITING_FOR = "the Manager"


def pending(db: Session, rfq_no: str) -> list[dict[str, Any]]:
    """The award proposals of the RFQ still waiting for a decision, oldest first."""
    return [
        dict(r)
        for r in db.execute(
            text(
                "select id, action, payload, created_at, proposed_by_type, proposed_by_id, required_permission from proposal "
                "where status = 'pending' and action in (:s, :p) "
                "and coalesce(payload->>'rfq', payload->>'rfq_no') = :n order by created_at, id"
            ),
            {"s": ACTION, "p": PERIOD_ACTION, "n": rfq_no},
        ).mappings()
    ]


def was_approved(db: Session, rfq_no: str) -> bool:
    return bool(
        db.execute(
            text(
                "select exists (select 1 from proposal where action = :action and payload->>'rfq' = :no "
                "and status = 'approved' and execution = 'ok')"
            ),
            {"action": ACTION, "no": rfq_no},
        ).scalar_one()
    )


def approval_of(db: Session, rfq_no: str) -> int | None:
    """The proposal by which the approver agreed an award of the RFQ (too few quotes and the like), if one did."""
    found = db.execute(
        text(
            "select max(id) from proposal where action = :action and payload->>'rfq' = :no "
            "and status = 'approved' and execution = 'ok'"
        ),
        {"action": ACTION, "no": rfq_no},
    ).scalar_one()
    return int(found) if found is not None else None


def since_words(moment: datetime, today: date | None = None) -> str:
    """'10:34 pm' today, else '2 Dec, 10:34 pm' (India's clock)."""
    local = moment.astimezone(IST)
    clock = local.strftime("%I:%M %p").lstrip("0").lower()
    return clock if local.date() == (today or datetime.now(IST).date()) else f"{local.day} {local:%b}, {clock}"


def _waiting_for(db: Session, row: dict[str, Any]) -> str:
    if row["action"] != PERIOD_ACTION:
        return WAITING_FOR
    from p2p.sourcing import award_approval  # noqa: PLC0415 - sourcing builds on orders

    decision = award_approval.waiting(db, str(row["payload"].get("rfq_no")))
    who = decision and award_approval.person(db, decision["delegate"] or decision["approver"])
    return who or "the approver"


def refuse_if_waiting(db: Session, rfq_no: str) -> None:
    """A second award while one waits is refused, with who it waits for and since when."""
    from p2p.orders.quotes import QuoteError  # noqa: PLC0415 - quotes imports this module

    if rows := pending(db, rfq_no):
        first = rows[0]
        raise QuoteError(
            f"{rfq_no} already has an award waiting for {_waiting_for(db, first)} since "
            f"{since_words(first['created_at'])}; withdraw it first"
        )


def mark_proposed(db: Session, rfq_no: str) -> None:
    """The RFQ waits for the decision. Does not commit."""
    db.execute(text("update rfq set status = 'award_proposed' where no = :n and status = 'sent'"), {"n": rfq_no})


def reopen(db: Session, rfq_no: str) -> None:
    """Out again for a new selection once no award proposal waits. Does not commit."""
    changed = db.execute(
        text(
            "update rfq set status = 'sent' where no = :n and status = 'award_proposed' "
            "and not exists (select 1 from award_decision d where d.rfq_no = rfq.no and d.status = 'waiting') "
            "and not exists (select 1 from proposal p where p.status = 'pending' and p.action = :a "
            "and p.payload->>'rfq' = rfq.no) returning no"
        ),
        {"n": rfq_no, "a": ACTION},
    ).first()
    if changed:
        from p2p.platform import audit, tasks

        tasks.close(db, "rfq_award", {"rfq_no": rfq_no}, audit.SYSTEM, "The quotation was reopened for a new award.")


def withdraw(db: Session, rfq_no: str, user_id: int, reason: str = "") -> list[int]:
    """The buyer who proposed it takes the award back before the Manager decides. Commits."""
    from p2p.orders.quotes import QuoteError  # noqa: PLC0415 - quotes imports this module

    waiting = [r for r in pending(db, rfq_no) if r["action"] == ACTION]
    if not waiting:
        raise QuoteError(f"no award of {rfq_no} is waiting for {WAITING_FOR}")
    mine = [r for r in waiting if r["proposed_by_type"] == "user" and str(r["proposed_by_id"]) == str(user_id)]
    if not mine:
        raise permissions.PermissionDenied("only the buyer who proposed the award withdraws it")
    why = reason.strip()
    for r in mine:
        proposals.withdraw(
            db, int(r["id"]), user_id, f"withdrawn by the buyer: {why}" if why else "withdrawn by the buyer"
        )
    reopen(db, rfq_no)
    ids = [int(r["id"]) for r in mine]
    audit.record(db, Actor("user", str(user_id)), "award.withdraw", "rfq", rfq_no, after={"proposals": ids},
                 reason=why or None)  # fmt: skip
    db.commit()
    return ids


def _lines(payload: dict[str, Any]) -> dict[int, list[tuple[str, Decimal | None]]]:
    """The proposal's choices and splits: line to [(supplier, quantity or None for the whole line)]."""
    wanted: dict[int, list[tuple[str, Decimal | None]]] = {
        int(k): [(str(v), None)] for k, v in dict(payload.get("choices") or {}).items()
    }
    for k, parts in dict(payload.get("splits") or {}).items():
        wanted[int(k)] = [(str(s), Decimal(str(q))) for s, q in parts]
    return dict(sorted(wanted.items()))


def stale_reason(db: Session, payload: dict[str, Any]) -> str | None:
    """Why the proposal can no longer run as asked: the RFQ moved on, or a line has a supplier selected since (an award
    that lapsed does not hold its line)."""
    from p2p.orders.quotes import LIVE  # noqa: PLC0415 - quotes imports this module

    rfq_no = str(payload["rfq"])
    done = [
        int(r[0])
        for r in db.execute(
            text(f"select distinct rfq_line_no from award where rfq_no = :n and rfq_line_no = any(:l) and lapsed_at is null "  # noqa: S608
                 f"and {LIVE} order by 1"),
            {"n": rfq_no, "l": list(_lines(payload))},
        )
    ]  # fmt: skip
    if done:
        one = len(done) == 1
        words = ", ".join(str(n) for n in done)
        return (
            f"{'line' if one else 'lines'} {words} of {rfq_no} already {'has' if one else 'have'} a supplier selected"
        )
    status = db.execute(text("select status from rfq where no = :n"), {"n": rfq_no}).scalar()
    return None if status in ("sent", "award_proposed") else f"{rfq_no} is {status or 'gone'}"


@proposals.guard(ACTION)
def _guard(db: Session, payload: dict[str, Any], actor: Actor) -> None:
    """A stale proposal is closed with the reason instead of approved (the approver sees why, nothing runs)."""
    why = stale_reason(db, payload)
    if why is None:
        return
    note = f"closed without awarding: {why}"
    closed = db.execute(
        text(
            "update proposal set status = 'expired', decided_at = now(), decision_note = :w "
            "where status = 'pending' and action = :a and payload = cast(:p as jsonb) returning id"
        ),
        {"w": note, "a": ACTION, "p": json.dumps(payload, default=str)},
    ).all()
    for (pid,) in closed:
        audit.record(db, actor, "proposal.expired", "proposal", pid, reason=note)
    reopen(db, str(payload["rfq"]))
    db.commit()
    raise proposals.StaleError(f"{why}; this award proposal is closed and nothing was awarded")


@proposals.closer(ACTION)
def _closed(db: Session, proposal_id: int, payload: dict[str, Any], actor: Actor) -> None:
    """Rejected or expired: the RFQ is out again for a new selection."""
    reopen(db, str(payload["rfq"]))
    db.commit()


def summary(db: Session, payload: dict[str, Any], as_of: date) -> dict[str, Any]:
    """What the proposal would award: per line the suppliers, quantities and value before tax, and the total."""
    from p2p.orders import quotes  # noqa: PLC0415 - quotes imports this module

    comp = quotes.comparison(db, str(payload["rfq"]), as_of)
    by_line = {line.rfq_line_no: line for line in comp.lines}
    lines, names, total = [], [], Decimal(0)
    for line_no, parts in _lines(payload).items():
        line = by_line.get(line_no)
        if line is None:
            continue
        offers = {o.supplier_code: o for o in line.offers}
        picked = []
        for code, qty in parts:
            offer = offers.get(code)
            value = (round_money(qty * offer.net_price) if qty else offer.value) if offer else Decimal(0)
            name = offer.supplier_name if offer else code
            total += value
            names.append(name)
            picked.append({"supplier_code": code, "supplier_name": name, "qty": format_qty(qty or line.qty),
                           "value": str(value)})  # fmt: skip
        lines.append({"line_no": line_no, "name": line.name, "uom": line.uom, "picked": picked,
                      "value": str(sum((Decimal(p["value"]) for p in picked), Decimal(0)))})  # fmt: skip
    return {
        "rfq_no": str(payload["rfq"]),
        "suppliers": " · ".join(dict.fromkeys(names)),
        "value": total,
        "lines": lines,
    }


def as_json(db: Session, rfq_no: str, user_id: int, as_of: date) -> dict[str, Any] | None:
    """The oldest award of the RFQ waiting for the Manager, for its page: what it awards, and who may act on it."""
    waiting = [r for r in pending(db, rfq_no) if r["action"] == ACTION]
    if not waiting:
        return None
    row = waiting[0]
    payload = dict(row["payload"])
    try:
        got = summary(db, payload, as_of)
    except Exception:  # noqa: BLE001 - the notice still shows; the figures are a help, not the decision
        got = {"suppliers": "", "value": None, "lines": []}
    mine = row["proposed_by_type"] == "user" and str(row["proposed_by_id"]) == str(user_id)
    by = db.execute(
        text("select display_name from user_profile where cast(user_id as text) = :i"),
        {"i": str(row["proposed_by_id"])},
    ).scalar()
    return {
        "proposal_id": row["id"],
        "since": row["created_at"].isoformat(),
        "since_words": since_words(row["created_at"], as_of),
        "waiting_for": "Operations" if (payload.get("small") or {}).get("decider") == "operations" else WAITING_FOR,
        "small": payload.get("small"),
        "reason": payload.get("reason"),
        "proposed_by": by,
        "suppliers": got["suppliers"],
        "value": None if got["value"] is None else str(got["value"]),
        "lines": got["lines"],
        "stale": stale_reason(db, payload),
        "others": len(waiting) - 1,
        "can_withdraw": mine,
        "can_decide": not mine and permissions.can_anywhere(db, user_id, row.get("required_permission") or PERMISSION),
    }
