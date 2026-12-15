"""Changing a supplier's status: activating, blocking, reactivating, or putting it back under review.

Activating a new supplier (draft or prospect) is one person's step: the configured activator, alone and logged (D61), and
only when its identity is checked and every required document is valid. Blocking, unblocking and putting a supplier
back under review stay proposals that a person with the permission approves (never the person who asked); the executor
makes the change, writes the status history and the audit row. The document check is made when the proposal is made and
again when it is approved, because the documents may have changed in between.
"""

from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import rules as approval_rules
from p2p.formulas.calendar import business_now
from p2p.formulas.suppliers import LABELS
from p2p.formulas.words import count
from p2p.platform import audit, notifications, permissions, proposals, settings
from p2p.platform.sod import Actor
from p2p.sourcing import documents

STATUSES = ("draft", "active", "blocked", "prospect")
ALLOWED = {  # from -> to
    "draft": {"active"},
    "active": {"blocked", "draft"},  # blocked: stop using the supplier; draft: put it back under review
    "blocked": {"active"},
    "prospect": {"active", "blocked"},  # a prospect is activated once its identity is checked (D-03 R5, R11)
}
NEW = ("draft", "prospect")
WORDS = {"active": "Activate", "blocked": "Block", "draft": "Put under review"}
ACTIVATION_ROLE = "supplier_activation_role"
DEFAULT_ACTIVATION_ROLE = "purchase_manager"
ACTIVATE = "supplier.activate"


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
    if to == "active":
        reasons = activation_reasons(db, code, today, check_identity=current in NEW)
        if reasons:
            raise SupplierStatusError("cannot be activated: " + "; ".join(reasons))


def bank_check_problem(db: Session, code: str) -> str | None:
    state = db.execute(
        text("""
            select case
                when exists (select 1 from supplier_bank_candidate
                             where supplier_code = :c and status = 'pending')
                  or exists (select 1 from proposal where action = 'supplier.set_bank' and status = 'pending'
                             and payload->>'supplier' = :c) then 'pending'
                when (select status from supplier_bank_candidate where supplier_code = :c
                      and status <> 'superseded' order by id desc limit 1) = 'rejected' then 'rejected'
                when exists (select 1 from supplier_bank_account where supplier_code = :c and verified is not true
                             and nullif(trim(account_no), '') is not null) then 'pending'
            end
        """),
        {"c": code},
    ).scalar()
    if state == "rejected":
        return "Finance rejected the bank account check. Submit corrected bank details for verification."
    if state == "pending":
        return "Finance must verify the bank account before activation."
    return None


def activation_reasons(db: Session, code: str, today: date, *, check_identity: bool = True) -> list[str]:
    reasons = []
    if (
        check_identity
        and db.execute(text("select identity_checked_at from supplier where code = :c"), {"c": code}).scalar() is None
    ):
        reasons.append("Its identity has not been checked by an independent person.")
    check = documents.check_supplier(db, code, today)
    reasons.extend(_dated_problems(db, code, today, check.blocking))
    if problem := bank_check_problem(db, code):
        reasons.append(problem)
    return reasons


def _dated_problems(db: Session, code: str, today: date, problems: list[str]) -> list[str]:
    if not any(problem.endswith(" has expired") for problem in problems):
        return problems
    expired = {
        f"{LABELS[doc_type]} has expired": f"{LABELS[doc_type]} expired {expiry:%d %b %Y}"
        for doc_type, expiry in db.execute(
            text("""
                select doc_type, max(expires_on) from supplier_document
                where supplier_code = :code and verified and expires_on < :today group by doc_type
                """),
            {"code": code, "today": today},
        )
        if doc_type in LABELS
    }
    return [expired.get(problem, problem) for problem in problems]


CHECKER_ACTIVATES = "You checked its identity; another person activates it (segregation of duties)."


def checked_identity(db: Session, code: str, user_id: int | None) -> bool:
    """Whether this person recorded the supplier's identity check (stored as their organisation code or `user:<id>`), or
    any of Finance's checks on its registration: the checker never activates the same supplier."""
    if user_id is None:
        return False
    from p2p.approvals.workflow import org_code_of  # noqa: PLC0415 - the workflow builds on the masters

    me = list({org_code_of(db, user_id), f"user:{user_id}", str(user_id)} - {None})
    return bool(
        db.execute(
            text(
                "select 1 from supplier where code = :c and identity_checked_by = any(:me) union all "
                "select 1 from supplier_review_check where supplier_code = :c and kind = 'finance' and done_by = any(:me)"
            ),
            {"c": code, "me": me},
        ).first()
    )


def new_suppliers(db: Session) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in db.execute(
            text("""
                select code as id, coalesce(trade_name, legal_name) as name, status,
                       identity_checked_at is not null as identity_checked,
                       (select count(*) from supplier_document d
                        where d.supplier_code = supplier.code and d.verified is not true) as unverified_documents
                from supplier where status = any(:new)
                and not exists (select 1 from supplier_invitation i where i.supplier_code = supplier.code
                                and i.status in ('rejected', 'more_requested'))
                order by name, code
                """),
            {"new": list(NEW)},
        ).mappings()
    ]


def ready_to_activate(db: Session, supplier: dict[str, Any], today: date) -> bool:
    return bool(supplier["identity_checked"]) and not activation_reasons(
        db, supplier["id"], today, check_identity=False
    )


def onboarding_queue(db: Session, user_id: int, today: date, *, include_suppliers: bool = True) -> dict[str, Any]:
    from p2p.masters import prospects

    can_verify = permissions.can_anywhere(db, user_id, prospects.VERIFY)
    may_activate = can_activate(db, user_id)
    rows = new_suppliers(db) if include_suppliers and (can_verify or may_activate) else []
    # a new supplier reaches the activator (the Manager) only once its checks pass (owner, 11 Dec): while someone else
    # can do the checks, they wait with that person, never in the activator's list
    checks_elsewhere = bool(rows) and can_verify and may_activate and _another_checker(db, user_id)
    excluded = prospects.verification_exclusions(db, user_id) if rows and can_verify else set()
    to_verify = []
    to_activate = []
    for row in rows:
        checks_due = not row["identity_checked"] or row["unverified_documents"]
        if can_verify and not checks_elsewhere and row["id"] not in excluded and checks_due:
            to_verify.append(row)
        if may_activate:
            reasons = activation_reasons(db, row["id"], today)
            if checked_identity(db, row["id"], user_id):
                reasons.append(CHECKER_ACTIVATES)
            to_activate.append({**row, "ready_to_activate": not reasons, "reasons": reasons})
    return {"can_verify": can_verify, "can_activate": may_activate, "to_verify": to_verify, "to_activate": to_activate}


def _another_checker(db: Session, user_id: int) -> bool:
    """Whether a person other than this one may check suppliers (identity and documents)."""
    from p2p.masters import prospects  # noqa: PLC0415 - prospects builds on this module

    return bool(
        db.execute(
            text(
                "select 1 from user_role ur join role_permission rp on rp.role = ur.role "
                "where rp.action = :a and ur.user_id <> :u limit 1"
            ),
            {"a": prospects.VERIFY, "u": user_id},
        ).first()
    )


def is_activation(db: Session, code: str, to: str) -> bool:
    """Whether this move is a direct activation of a new supplier."""
    current = db.execute(text("select status from supplier where code = :c"), {"c": code}).scalar()
    return to == "active" and current in NEW


def can_activate(db: Session, user_id: int) -> bool:
    """Activation requires both the permission and membership in the company's configured approver role."""
    if not permissions.can_anywhere(db, user_id, ACTIVATE):
        return False
    email = notifications.email_of(user_id)
    if not email:
        return False
    person = db.execute(
        text("select code, designation, department_code from org_user where lower(email) = lower(:e) and active"),
        {"e": email},
    ).first()
    if person is None:
        return False
    person_code = str(person.code)
    role = settings.value(db, ACTIVATION_ROLE, DEFAULT_ACTIVATION_ROLE)
    if role == DEFAULT_ACTIVATION_ROLE and not approval_rules.role_configured(db, role):
        if not approval_rules.role_configured(db, "purchase_head"):
            return str(person.designation or "").lower() == "purchase manager"
        role = "purchase_head"
    try:
        approval_rules.resolve_role(
            db, role, department=person.department_code, eligible=lambda code: code == person_code
        )
    except approval_rules.ApprovalRuleError:
        return False
    return True


def activate(db: Session, tenant: str, code: str, actor: Actor, reason: str, *, today: date) -> dict[str, Any]:
    """The configured activator makes a new supplier active in one audited step. Repeats are idempotent."""
    _activate_one(db, tenant, code, actor, _activation_reason(db, actor, reason), today)
    return {"supplier_code": code, "status": "active"}


def _activation_reason(db: Session, actor: Actor, reason: str) -> str:
    reason = reason.strip()
    if not reason:
        raise SupplierStatusError("a reason is needed", 422)
    uid = int(actor.id) if actor.kind == "user" and str(actor.id).isdigit() else None
    if uid is None or not can_activate(db, uid):
        raise SupplierStatusError(
            "only the company's configured supplier activation role can activate a supplier",
            403,
        )
    return reason


def _activate_one(db: Session, tenant: str, code: str, actor: Actor, reason: str, today: date) -> bool:
    current, _ = _supplier(db, code)
    if current == "active":
        db.rollback()
        return False
    if current not in NEW:
        raise SupplierStatusError(f"a supplier that is {current} is unblocked by asking for it, not activated")
    uid = int(actor.id) if actor.kind == "user" and str(actor.id).isdigit() else None
    if checked_identity(db, code, uid):
        db.rollback()
        raise SupplierStatusError(
            "segregation of duties: the person who checked the supplier's identity cannot activate it", 403
        )
    db.execute(text("select id from supplier_document where supplier_code = :c order by id for share"), {"c": code})
    _check_move(db, code, current, "active", today)
    _write(db, code, current, "active", reason, actor)
    from p2p.suppliers import portal  # noqa: PLC0415 - the portal builds on the supplier masters

    portal.open_on_activation(db, code, actor, business_now())
    db.commit()
    _order_waiting_awards(db, tenant, code)
    return True


def activate_many(
    db: Session, tenant: str, codes: list[str], actor: Actor, reason: str, *, today: date
) -> list[dict[str, Any]]:
    """Each selected supplier must pass the same checks as a single activation."""
    reason = _activation_reason(db, actor, reason)
    results = []
    for code in dict.fromkeys(codes):
        try:
            activated = _activate_one(db, tenant, code, actor, reason, today)
        except SupplierStatusError as exc:
            db.rollback()
            results.append({"supplier_code": code, "status": "refused", "reason": str(exc)})
        else:
            results.append({"supplier_code": code, "status": "active" if activated else "unchanged"})
    return results


def request_change(
    db: Session, code: str, to: str, actor: Actor, reason: str, *, today: date, tenant: str | None = None
) -> int:
    """Ask for a supplier to be blocked, unblocked or put under review: a proposal. Nothing changes until a person
    approves it. New suppliers go through `activate`."""
    reason = reason.strip()
    if not reason:
        raise SupplierStatusError("a reason is needed", 422)
    current, name = _supplier(db, code)
    _check_move(db, code, current, to, today)
    if to == "active" and current in NEW:
        raise SupplierStatusError("use direct activation for a new supplier")
    if pending_change(db, code):
        raise SupplierStatusError("a change for this supplier is already waiting for approval")
    pid = proposals.propose(
        db,
        actor,
        action="supplier.set_status",
        summary=f"{WORDS[to]}: {name} ({code}) is {current}. Reason: {reason}",
        payload={"supplier": code, "to": to, "reason": reason, **({"tenant": tenant} if tenant else {})},
        required_permission=ACTIVATE,
        risk="medium",
        document="supplier_activation",
    )
    return pid


def _write(db: Session, code: str, current: str, to: str, reason: str, actor: Actor) -> None:
    db.execute(text("update supplier set status = :s where code = :c"), {"s": to, "c": code})
    db.execute(
        text(
            "insert into supplier_status_history (supplier_code, at, from_status, to_status, reason, by_user) "
            "values (:c, :at, :f, :t, :r, :u)"
        ),
        {"c": code, "at": business_now(), "f": current, "t": to, "r": reason, "u": actor.id},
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
    if to == "active" and current in NEW:
        if problem := bank_check_problem(db, code):
            raise SupplierStatusError(f"cannot be activated: {problem}")
        raise SupplierStatusError("use direct activation by the configured role")
    _check_move(db, code, current, to, business_today())
    _write(db, code, current, to, reason, actor)
    open_orders, closed = _tell_open_orders(db, code) if to == "blocked" else ([], [])
    db.commit()
    if to == "active" and payload.get("tenant"):
        _order_waiting_awards(db, str(payload["tenant"]), code)
    return {
        "supplier": code,
        "status": to,
        **({"open_orders": open_orders} if open_orders else {}),
        **({"closed_proposals": closed} if closed else {}),
    }


OPEN_ORDER_STATUSES = ("submitted", "approved", "sent", "acknowledged", "part_received")
BLOCKED_ORDERS_TASK = "blocked_supplier_orders"


def open_orders(db: Session, code: str) -> list[str]:
    """The orders to a supplier that are still to be supplied (not yet received in full, closed or cancelled)."""
    return [
        str(no)
        for no in db.execute(
            text("select no from po where supplier_code = :c and status = any(:s) order by no"),
            {"c": code, "s": list(OPEN_ORDER_STATUSES)},
        ).scalars()
    ]


def _close_direct_buys(db: Session, code: str) -> list[int]:
    """The supplier was blocked: every pending agreement to buy from it directly is closed (stale, audited) and its
    lines go back to the buyer, who gets one Source again task for each request."""
    from p2p.orders import changes  # noqa: PLC0415 - orders build on the masters
    from p2p.platform import outbox, tasks, users  # noqa: PLC0415

    rows = db.execute(
        text(
            "select p.id, d.request_no, d.line_no from proposal p join sourcing_decision d "
            "on d.request_no = p.payload->>'request_no' and d.line_no = (p.payload->>'line_no')::int "
            "where p.action = 'sourcing.agree_direct' and p.status = 'pending' and d.supplier_code = :c "
            "order by p.id"
        ),
        {"c": code},
    ).all()
    why = f"{code} was blocked"
    by_request: dict[str, list[int]] = {}
    for pid, request_no, line_no in rows:
        proposals.withdraw(db, int(pid), None, f"{why}: the direct buy is no longer possible", commit=False, stale=True)
        by_request.setdefault(str(request_no), []).append(int(line_no))
    for request_no, line_nos in by_request.items():
        changes.hand_back(db, [(request_no, n) for n in line_nos], f"{why}: a buyer sources it again")
        tasks.create_task(
            db, outbox.tenant_of(db), kind="source_again",
            title=f"Source again: {why}, so the direct buy for {request_no} cannot go ahead"[:200],
            assignee=users.first_with_role(db, "Buyer"), sla_hours=24, email=False,
            payload={
                "supplier": code, "lines": [[request_no, n] for n in line_nos], "rfq_nos": [],
                "link": f"#/requisitions/{request_no}",
            },
            case_key=f"source-again:{code}:{request_no}",
        )  # fmt: skip
    return [int(r[0]) for r in rows]


def _tell_open_orders(db: Session, code: str) -> tuple[list[str], list[int]]:
    """A supplier was blocked: its pending direct-buy agreements are closed and handed back to the buyer, and its orders
    that are still open are listed in one task for the buyer, who decides on each (nothing is cancelled or moved by
    itself). Returns the open orders and the closed proposals."""
    from p2p.platform import outbox, tasks, users  # noqa: PLC0415 - the platform builds on the masters

    closed = _close_direct_buys(db, code)
    orders = open_orders(db, code)
    if not orders:
        return [], closed
    name = _supplier(db, code)[1]
    shown = f"{count(len(orders), 'open order')} to decide ({', '.join(orders)})"
    if closed:
        shown += f"; {count(len(closed), 'direct-buy proposal')} closed ({', '.join(f'#{n}' for n in closed)})"
    tasks.create_task(
        db, outbox.tenant_of(db), kind=BLOCKED_ORDERS_TASK, title=f"{name} is blocked: {shown}"[:200],
        assignee=users.first_with_role(db, "Buyer"), sla_hours=24,
        payload={
            "ref": code, "supplier": code, "orders": orders, "closed_proposals": closed, "link": "#/orders",
            "next": "Decide for each open order: keep it with the supplier's agreement, move the line to another "
            "supplier, or cancel it",
        },
        email=False,
    )  # fmt: skip
    return orders, closed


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
