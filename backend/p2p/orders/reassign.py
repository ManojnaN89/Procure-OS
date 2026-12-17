"""Moving a purchase order or a quotation request from one buyer to another (the Purchase Manager's tool).

Only the owner changes: no line, price, term or version is touched, and the supplier is sent nothing. A document that
has already gone to a supplier is moved only when the caller says so (`owner_only`), because the buyer named on a sent
order is the supplier's contact. The old and the new buyer are told, the open tasks of the document move with it, and
every move is audited with the reason. Needs `team.reassign`.
"""

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.workflow import name_of, notify_person, org_code_of
from p2p.platform import audit, notifications, permissions
from p2p.platform.rows import rows as _rows
from p2p.platform.sod import user

# what a buyer's document is, its table, and the states from which it may still be moved
KINDS: dict[str, tuple[str, str, str]] = {
    "po": ("po", "purchase order", "po_no"),
    "rfq": ("rfq", "quotation request", "rfq_no"),
}
CLOSED = {
    "po": {"cancelled", "rejected", "closed", "received"},
    "rfq": {"awarded", "cancelled", "closed"},
}
LINKS = {"po": "#/purchase-orders/", "rfq": "#/rfqs/"}


class ReassignError(Exception):
    """The move is refused; `status` is the HTTP answer (404 not found, 409 not allowed now, 422 incomplete)."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def buyers(db: Session, tenant: str) -> list[dict[str, Any]]:
    """The people who may be given buyer work: active people whose login may prepare orders or quotation requests, with
    the items each has waiting (open tasks)."""
    out = []
    for p in _rows(db, "select code, name from org_user where active and email is not null order by name"):
        login = notifications.login_of(db, tenant, p["code"])
        if login is None or not permissions.can_any(db, login, "po.create", "rfq.create"):
            continue
        waiting = db.execute(
            text("select count(*) from task where assignee = :u and status in ('open', 'overdue')"), {"u": login}
        ).scalar_one()
        out.append({"code": p["code"], "name": p["name"], "user_id": login, "waiting": int(waiting)})
    return out


def reassign(
    db: Session, tenant: str, kind: str, no: str, to_code: str, reason: str, by: int, *, owner_only: bool = False
) -> dict[str, Any]:
    """Give a purchase order or quotation request to another buyer. Returns who had it and who has it now."""
    permissions.need_any(db, by, "team.reassign")
    if kind not in KINDS:
        raise ReassignError("Only purchase orders and quotation requests move between buyers.", 422)
    table, noun, key = KINDS[kind]
    if not reason.strip():
        raise ReassignError("Give the reason for the move.", 422)
    row = db.execute(
        text(f"select buyer, status, sent_at from {table} where no = :n for update"),  # noqa: S608 - fixed table
        {"n": no},
    ).first()
    if row is None:
        raise ReassignError(f"No {noun} {no}.", 404)
    old_code, status, sent_at = row
    if status in CLOSED[kind]:
        raise ReassignError(f"{no} is {status.replace('_', ' ')}; it stays with its buyer.")
    target = next((b for b in buyers(db, tenant) if b["code"] == to_code), None)
    if target is None:
        raise ReassignError("Choose a buyer.", 422)
    if to_code == old_code:
        raise ReassignError(f"{no} is already with {name_of(db, to_code)}.")
    if sent_at is not None and not owner_only:
        raise ReassignError(
            f"{no} has already gone to a supplier. Only the owner on our side changes; confirm that to move it."
        )
    db.execute(text(f"update {table} set buyer = :b where no = :n"), {"b": to_code, "n": no})  # noqa: S608 - fixed table
    moved = _move_tasks(db, tenant, key, no, old_code, int(target["user_id"]), by, reason)
    audit.record(
        db, user(by), f"{kind}.reassign", kind, no,
        before={"buyer": old_code}, after={"buyer": to_code, "tasks": moved, "sent": sent_at is not None}, reason=reason,
    )  # fmt: skip
    db.commit()
    link = LINKS[kind] + no
    by_name = name_of(db, org_code_of(db, by))
    if old_code:
        notify_person(db, tenant, old_code, "case", f"{no} was moved to {name_of(db, to_code)}",
                      f"{by_name} gave the {noun} to {name_of(db, to_code)}. Reason: {reason.strip()}", link=link)  # fmt: skip
    notify_person(db, tenant, to_code, "case", f"{no} is now yours",
                  f"{by_name} gave you the {noun}. Reason: {reason.strip()}", link=link)  # fmt: skip
    return {"no": no, "from": old_code, "to": to_code, "to_name": target["name"], "tasks_moved": moved}


def _move_tasks(
    db: Session, tenant: str, key: str, no: str, old_code: str | None, new_login: int, by: int, why: str
) -> int:
    """Open tasks about this document that sat with the old buyer go to the new one."""
    old_login = notifications.login_of(db, tenant, old_code)
    if old_login is None:
        return 0
    ids = db.execute(
        text(
            "update task set assignee = :new where assignee = :old and status in ('open', 'overdue') "
            "and payload->>:k = :no returning id"
        ),
        {"new": new_login, "old": old_login, "k": key, "no": no},
    ).scalars().all()  # fmt: skip
    for task_id in ids:
        audit.record(
            db, user(by), "case.reassign", "task", task_id, before={"assignee": old_login}, after={"assignee": new_login},
            reason=why,
        )  # fmt: skip
    return len(ids)
