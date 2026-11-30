"""Changing a supplier's status: activating, blocking, reactivating, or putting it back under review.

Activating a new supplier (draft or prospect) is one person's step: the purchase manager, alone and logged (D61), and
only when its identity is checked and every required document is valid. Blocking, unblocking and putting a supplier
back under review stay proposals that a person with the permission approves (never the person who asked); the executor
makes the change, writes the status history and the audit row. The document check is made when the proposal is made and
again when it is approved, because the documents may have changed in between.
"""

from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import audit, notifications, permissions, proposals
from p2p.platform.sod import Actor
from p2p.sourcing import documents

STATUSES = ("draft", "active", "blocked", "prospect")
ALLOWED = {  # from -> to
    "draft": {"active"},
    "active": {"blocked", "draft"},  # blocked: stop using the supplier; draft: put it back under review
    "blocked": {"active"},
    "prospect": {"active", "blocked"},  # a prospect is activated once its identity is checked (D-03 R5, R11)
}
NEW = ("draft", "prospect")  # activating one of these is the purchase manager's own step
WORDS = {"active": "Activate", "blocked": "Block", "draft": "Put under review"}
PURCHASE_MANAGER = "purchase manager"


class SupplierStatusError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status  # the HTTP answer


def _supplier(db: Session, code: str) -> tuple[str, str]:
    row = db.execute(
        text("select status, coalesce(trade_name, legal_name) from supplier where code = :c for update"), {"c": code}
    ).first()
    if row is None:
        raise SupplierStatusError(f"supplier {code} does not exist", 404)
    return str(row[0]), str(row[1])


def pending_change(db: Session, code: str) -> dict[str, Any] | None:
    row = (
        db.execute(
            text(
                "select id, summary from proposal where action = 'supplier.set_status' and status = 'pending' "
                "and payload->>'supplier' = :c order by id desc limit 1"
            ),
            {"c": code},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def _check_move(db: Session, code: str, current: str, to: str, today: date) -> None:
    if to not in ALLOWED.get(current, set()):
        raise SupplierStatusError(f"a supplier that is {current} cannot be made {to}")
    if to == "active" and current == "prospect":
        checked = db.execute(text("select identity_checked_at from supplier where code = :c"), {"c": code}).scalar()
        if checked is None:
            raise SupplierStatusError("cannot be activated: its identity has not been checked by an independent person")
    if to == "active":
        check = documents.check_supplier(db, code, today)
        if not check.ok:
            raise SupplierStatusError("cannot be activated: " + "; ".join(check.blocking))


def is_activation(db: Session, code: str, to: str) -> bool:
    """Whether this move is activating a new supplier (the purchase manager's direct step), not unblocking one."""
    current = db.execute(text("select status from supplier where code = :c"), {"c": code}).scalar()
    return to == "active" and current in NEW


def is_purchase_manager(db: Session, user_id: int) -> bool:
    """The person is the company's purchase manager: their login's email is on an active person whose designation is
    the one the approver role of the purchase manager names (Purchase Manager by default)."""
    email = notifications.email_of(user_id)
    if not email:
        return False
    return bool(
        db.execute(
            text(
                "select 1 from org_user where lower(email) = lower(:e) and coalesce(active, true) and ("
                " lower(designation) = :pm or designation in (select value from approver_role "
                " where source = 'designation' and role in ('purchase_manager', 'purchase_head'))) limit 1"
            ),
            {"e": email, "pm": PURCHASE_MANAGER},
        ).first()
    )


def activate(db: Session, tenant: str, code: str, actor: Actor, reason: str, *, today: date) -> dict[str, Any]:
    """The purchase manager activates a new supplier in one step, alone and logged (D61). Again on an active supplier,
    nothing changes. Commits."""
    reason = (reason or "").strip()
    if not reason:
        raise SupplierStatusError("a reason is needed", 422)
    uid = int(actor.id) if actor.kind == "user" and str(actor.id).isdigit() else None
    if uid is None or not permissions.can_anywhere(db, uid, "supplier.activate") or not is_purchase_manager(db, uid):
        raise SupplierStatusError("only the purchase manager activates a supplier", 403)
    current, _ = _supplier(db, code)
    if current == "active":
        db.rollback()
        return {"supplier_code": code, "status": "active"}
    if current not in NEW:
        raise SupplierStatusError(f"a supplier that is {current} is unblocked by asking for it, not activated")
    _check_move(db, code, current, "active", today)
    _write(db, code, current, "active", reason, actor)
    db.commit()
    _order_waiting_awards(db, tenant, code)
    return {"supplier_code": code, "status": "active"}


def request_change(
    db: Session, code: str, to: str, actor: Actor, reason: str, *, today: date, tenant: str | None = None
) -> int:
    """Ask for a supplier to be blocked, unblocked or put under review: a proposal. Nothing changes until a person
    approves it. Activating a new supplier is not asked for: the purchase manager does it (`activate`)."""
    reason = reason.strip()
    if not reason:
        raise SupplierStatusError("a reason is needed", 422)
    current, name = _supplier(db, code)
    _check_move(db, code, current, to, today)
    if to == "active" and current in NEW:
        raise SupplierStatusError("a new supplier is activated by the purchase manager, not proposed")
    if pending_change(db, code):
        raise SupplierStatusError("a change for this supplier is already waiting for approval")
    pid = proposals.propose(
        db,
        actor,
        action="supplier.set_status",
        summary=f"{WORDS[to]}: {name} ({code}) is {current}. Reason: {reason}",
        payload={"supplier": code, "to": to, "reason": reason, **({"tenant": tenant} if tenant else {})},
        required_permission="supplier.activate",
        risk="medium",
        document="supplier_activation",
    )
    return pid


def _write(db: Session, code: str, current: str, to: str, reason: str, actor: Actor) -> None:
    db.execute(text("update supplier set status = :s where code = :c"), {"s": to, "c": code})
    db.execute(
        text(
            "insert into supplier_status_history (supplier_code, at, from_status, to_status, reason, by_user) "
            "values (:c, now(), :f, :t, :r, :u)"
        ),
        {"c": code, "f": current, "t": to, "r": reason, "u": actor.id},
    )
    audit.record(
        db,
        actor,
        "supplier.status_change",
        "supplier",
        code,
        before={"status": current},
        after={"status": to},
        reason=reason,
    )


@proposals.executor("supplier.set_status")
def _apply(db: Session, payload: dict[str, Any], actor: Actor) -> dict[str, Any]:
    from p2p.formulas.calendar import business_today

    code, to, reason = str(payload["supplier"]), str(payload["to"]), str(payload.get("reason") or "")
    current, _ = _supplier(db, code)
    if to == "active" and current in NEW:  # an activation proposed before D61: the purchase manager's step now
        raise SupplierStatusError("a new supplier is activated by the purchase manager, not by a proposal")
    _check_move(db, code, current, to, business_today())
    _write(db, code, current, to, reason, actor)
    db.commit()
    if to == "active" and payload.get("tenant"):
        _order_waiting_awards(db, str(payload["tenant"]), code)
    return {"supplier": code, "status": to}


def _order_waiting_awards(db: Session, tenant: str, code: str) -> None:
    """A prospect awarded on condition is now active: the order run makes the orders its awards were waiting for (R5)."""
    from p2p.platform import worker  # noqa: PLC0415 - the worker loads the masters

    for (request_no,) in db.execute(
        text(
            "select distinct l.request_no from award a "
            "join rfq_line l on l.rfq_no = a.rfq_no and l.line_no = a.rfq_line_no "
            "where a.supplier_code = :c and a.conditional and a.lapsed_at is null and a.status = 'final' "
            "and l.request_no is not null"
        ),
        {"c": code},
    ):
        worker.enqueue(tenant, "order_request", {"request_no": request_no})
