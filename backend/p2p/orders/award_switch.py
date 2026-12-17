"""The Manager's "award to recommended instead" (owner, 11 Dec): on an award waiting for them (`rfq.award_short`, too few
quotes or a quote that fails a must-have), the Manager awards every line of it to the recommended supplier (or the
recommended split) in one step, with a reason, and the buyer's choice is rejected with the same reason. The buyer is
told. The award is made first and the buyer's proposal rejected after, so a refused award leaves the buyer's choice
waiting, never nothing.

A period award (`rfq.award_approve`) is not switched here: its band's approver would then be the one who proposed it.
The Manager rejects it with the reason and the buyer selects again.
"""

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.workflow import notify_person, org_code_of
from p2p.orders import quotes, short_award
from p2p.platform import audit, notifications, permissions, proposals
from p2p.platform.sod import user


class SwitchError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def _waiting(db: Session, rfq_no: str, user_id: int) -> dict[str, Any]:
    """The buyer's award waiting for a decision, refused when this person may not decide it."""
    rows = [r for r in short_award.pending(db, rfq_no) if r["action"] == short_award.ACTION]
    if not rows:
        if short_award.pending(db, rfq_no):
            raise SwitchError(
                f"the award of {rfq_no} is a period award: reject it with your reason and the buyer selects again"
            )
        raise SwitchError(f"no award of {rfq_no} is waiting for a decision", 404)
    row = rows[0]
    if row["proposed_by_type"] == "user" and str(row["proposed_by_id"]) == str(user_id):
        raise permissions.PermissionDenied("the buyer who proposed the award does not decide it")
    if not permissions.can_anywhere(db, user_id, short_award.PERMISSION):
        raise permissions.PermissionDenied(f"role does not allow {short_award.PERMISSION}")
    if stale := short_award.stale_reason(db, dict(row["payload"])):
        raise SwitchError(f"the award is out of date: {stale}")
    return row


Lines = dict[int, quotes.LineComparison]


def _recommended(rfq_no: str, by_line: Lines, wanted: list[int]) -> tuple[dict[int, str], dict[int, quotes.Parts]]:
    """The recommendation for each line of the buyer's award: one supplier, or the split the comparison recommends."""
    choices: dict[int, str] = {}
    splits: dict[int, quotes.Parts] = {}
    for line_no in wanted:
        line = by_line.get(line_no)
        if line is None or line.recommended is None:
            raise SwitchError(f"line {line_no} of {rfq_no} has no recommended supplier")
        if line.supplier_allocation and line.supplier_allocation["status"] == "ready":
            splits[line_no] = [(p["supplier_code"], Decimal(str(p["qty"]))) for p in line.supplier_allocation["parts"]]
        elif line.split_recommended and line.split is not None:
            splits[line_no] = [(p.supplier_code, p.qty) for p in line.split.parts]
        else:
            choices[line_no] = str(line.recommended)
    return choices, splits


def _buyer_chose_it(by_line: Lines, payload: dict[str, Any]) -> bool:
    """Whether the buyer's award already is the recommendation on every line (then the Manager approves it instead)."""
    for line_no, parts in short_award._lines(payload).items():  # noqa: SLF001 - the proposal's own reading
        line = by_line.get(line_no)
        if line is None or not quotes._is_recommended(line, [(s, q or line.qty) for s, q in parts]):  # noqa: SLF001
            return False
    return True


def award_recommended(
    db: Session, tenant: str, rfq_no: str, user_id: int, reason: str, *, as_of: date
) -> dict[str, Any]:
    """Award the waiting award's lines to the recommendation, reject the buyer's choice, tell the buyer. Commits."""
    why = (reason or "").strip()
    if not why:
        raise SwitchError("say why the recommended supplier is chosen instead", 422)
    row = _waiting(db, rfq_no, user_id)
    payload = dict(row["payload"])
    if db.execute(text("select kind from rfq where no = :n"), {"n": rfq_no}).scalar() == "period":
        raise SwitchError(f"{rfq_no} is a period RFQ: reject the award with your reason and the buyer selects again")
    by_line = {line.rfq_line_no: line for line in quotes.planned_comparison(db, rfq_no, as_of).lines}
    if _buyer_chose_it(by_line, payload):
        raise SwitchError("the buyer already chose the recommended supplier on every line: approve the award instead")
    choices, splits = _recommended(rfq_no, by_line, list(short_award._lines(payload)))  # noqa: SLF001
    manager = user(user_id)
    try:  # the award first: when it is refused, the buyer's choice still waits
        result = quotes.award(
            db, rfq_no, choices, manager, reason=why, as_of=as_of, tenant=tenant, splits=splits or None,
            agreed=True, regret_notes=bool(payload.get("regret_notes", True)),
            tell_others=bool(payload.get("tell_others", False)),
        )  # fmt: skip
    except quotes.QuoteError as exc:
        db.rollback()
        raise SwitchError(f"the recommended supplier cannot be awarded: {exc}") from None
    proposals.reject(db, int(row["id"]), user_id, f"Awarded to the recommended supplier instead: {why}")
    awarded = {str(k): v for k, v in result.awarded.items()}
    audit.record(
        db, manager, "award.recommended_instead", "rfq", rfq_no,
        before={"proposal": row["id"], "choices": payload.get("choices"), "splits": payload.get("splits")},
        after={"awarded": awarded, "complete": result.complete}, reason=why,
    )  # fmt: skip
    _tell_buyer(db, tenant, row, rfq_no, why)
    db.commit()
    orders = quotes._order_now(db, tenant, rfq_no, list(result.awarded))  # noqa: SLF001 - as an agreed award does
    return {"rfq_no": rfq_no, "awarded": awarded, "complete": result.complete, "orders": orders,
            "rejected_proposal": int(row["id"])}  # fmt: skip


def _tell_buyer(db: Session, tenant: str, row: dict[str, Any], rfq_no: str, why: str) -> None:
    title = f"{rfq_no} was awarded to the recommended supplier instead of your choice"
    link = f"#/rfqs/{rfq_no}"
    buyer = str(row["proposed_by_id"]) if row["proposed_by_type"] == "user" else ""
    code = org_code_of(db, int(buyer)) if buyer.isdigit() else None
    if not notify_person(db, tenant, code, "award", title, why, link=link) and buyer.isdigit():
        notifications.notify(db, tenant, int(buyer), "award", title, why, link=link)
