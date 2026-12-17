"""Who may do what: role permissions with scope (FR42 lives here too: approval limits per user).

A role may be limited to one location or one department (`user_role.scope_location`/`scope_department`). `can` asks the
question for a place and a department; `need` says it at a business action, so a scope is not only honoured where an
approval happens. `can_anywhere` stays for gating a whole screen: a person whose store role covers one plant may open the
Store check screen, and is refused at another plant's check by `need`.
"""

from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Annotated, Any

from fastapi import Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import sod
from p2p.platform.routing import TenantContext, tenant_context, tenant_session


class PermissionDenied(Exception):
    pass


class Refused(HTTPException):
    """A 403 that says in a sentence what the person may not do and keeps the permission it needed in `permission`.

    main.py answers it as {"detail": sentence, "permission": code}, so a screen can show the reason and a person can
    tell an administrator exactly which permission is missing. `detail` stays a plain string (both front ends read it)."""

    def __init__(self, detail: str, permission: str) -> None:
        super().__init__(403, detail)
        self.permission = permission


# What each permission lets a person do, in words for "You need ...". A code not listed here is named by its code.
WHAT: dict[str, str] = {
    "track.view": "track documents",
    "reports.view": "see procurement reports",
    "decision_records.view": "read documents behind your approvals",
    "plant_operations.view": "see stock and inbound deliveries at your plant",
    "commitments.view": "see open order commitments",
    "request.view": "see purchase requests",
    "request.view_own": "see your own purchase requests",
    "request.create": "raise purchase requests",
    "request.approve": "approve purchase requests",
    "rfq.create": "prepare quotation requests",
    "rfq.send": "send quotation requests",
    "po.create": "prepare purchase orders",
    "po.approve": "approve purchase orders",
    "po.send": "send purchase orders",
    "contract.manage": "see and manage rate contracts",
    "contract.activate": "activate rate contracts",
    "grn.create": "receive goods",
    "grn.inspect": "inspect goods",
    "grn.unordered_approve": "approve goods received without an order",
    "stock.view": "see stock",
    "stock.issue": "issue stock",
    "stock.adjust": "correct stock counts",
    "stock.quality": "put stock on quality hold",
    "material.manage": "work on material requests and store checks",
    "demand.import": "load demand from the ERP",
    "mrp.run": "run material requirements planning",
    "mrp.firm": "firm and unfirm planned MRP orders",
    "invoice.view": "see supplier invoices",
    "invoice.book": "book supplier invoices",
    "invoice.match": "work on invoice matching",
    "invoice.approve": "approve supplier invoices",
    "payment.view": "see payments",
    "payment.propose": "propose payment runs",
    "payment.approve": "approve payments",
    "payment.record": "record payments",
    "budget.view": "see budgets",
    "budget.manage": "manage budgets",
    "team.reassign": "move purchase work between buyers",
    "sod.review": "review the monthly segregation-of-duties list",
    "sod.review_manager": "review the Manager's own exceptions",
    "budget.approve_large": "decide a budget top-up above Finance's limit",
    "budget.approve_small": "decide a budget top-up above the automatic limit, up to Finance's",
    "award.decide_late": "decide a late quote with stock cover beyond the buyer's limit",
    "gst.reconcile": "reconcile GST",
    "price.view": "see price reviews",
    "supplier.view": "see suppliers",
    "supplier.propose": "propose supplier changes",
    "supplier.documents": "keep supplier documents",
    "supplier.verify_docs": "verify supplier identities and documents",
    "supplier.activate": "activate suppliers",
    "supplier.verify_bank": "verify supplier bank details",
    "master.view": "see items, locations and bills of material",
    "master.edit": "add and change items and bills of material (where no ERP owns them)",
    "audit.view": "read the audit log",
    "admin.users": "manage users",
    "admin.rules": "manage rules",
    "admin.settings": "change settings",
    "admin.erp": "manage the ERP connection",
    "company.cutover": "load open documents during cutover",
}


def _sentence(actions: tuple[str, ...], what: str | None) -> str:
    if what is None:
        things = [WHAT.get(a, "use this work area") for a in actions[:3]]
        what = things[0] if len(things) == 1 else ", ".join(things[:-1]) + " or " + things[-1]
    return f"You need permission to {what}. Ask your administrator to add it to your role."


def refused(*actions: str, what: str | None = None) -> Refused:
    """The 403 for a read: a plain sentence (`what` is the thing the person may not do), and `permission`, the first
    permission that would have opened it, for the person to tell an administrator."""
    return Refused(_sentence(actions, what), actions[0])


def refusal(action: str, location: str | None, department: str | None) -> HTTPException:
    """The 403 a business action answers when the person's roles do not reach it."""
    where = " ".join(
        part for part in (f"at {location}" if location else "", f"in {department}" if department else "") if part
    )
    words = WHAT.get(action, "perform this action")
    return Refused(f"Your role does not allow you to {words}{' ' + where if where else ''}.", action)


def need(db: Session, user_id: int, action: str, *, location: str | None = None, department: str | None = None) -> None:
    """Refuse (403) unless one of the person's roles grants the action for this location and this department."""
    if not can(db, user_id, action, location=location, department=department):
        raise refusal(action, location, department)


def can(db: Session, user_id: int, action: str, *, location: str | None = None, department: str | None = None) -> bool:
    """True if one of the user's roles grants the action for this location and department.

    A role limited to a location or department only counts when the caller says which one is meant.
    """
    rows = db.execute(
        text(
            "select ur.scope_location, ur.scope_department from user_role ur "
            "join role_permission rp on rp.role = ur.role "
            "where ur.user_id = :u and rp.action = :a"
        ),
        {"u": user_id, "a": action},
    )
    return any((loc is None or loc == location) and (dep is None or dep == department) for loc, dep in rows)


def can_anywhere(db: Session, user_id: int, action: str) -> bool:
    """True if any role of the user grants the action, whatever its scope (used to gate whole screens)."""
    return bool(
        db.execute(
            text(
                "select 1 from user_role ur join role_permission rp on rp.role = ur.role "
                "where ur.user_id = :u and rp.action = :a limit 1"
            ),
            {"u": user_id, "a": action},
        ).first()
    )


def holders(db: Session, action: str) -> set[int]:
    """The logins any of whose roles grant the action, whatever its scope."""
    return {
        int(r[0])
        for r in db.execute(
            text(
                "select distinct ur.user_id from user_role ur join role_permission rp on rp.role = ur.role "
                "where rp.action = :a"
            ),
            {"a": action},
        )
    }


def can_any(db: Session, user_id: int, *actions: str) -> bool:
    """True if any role of the user grants at least one of the actions, whatever its scope."""
    return any(can_anywhere(db, user_id, a) for a in actions)


def granted(db: Session, user_id: int) -> list[str]:
    """Every action any of the user's roles grants, whatever its scope, in order."""
    return list(
        db.execute(
            text(
                "select distinct rp.action from user_role ur join role_permission rp on rp.role = ur.role "
                "where ur.user_id = :u order by rp.action"
            ),
            {"u": user_id},
        ).scalars()
    )


def approval_limit(
    db: Session, user_id: int, document: str, *, category: str | None = None, location: str | None = None
) -> Decimal | None:
    """The user's limit for this document type; the most specific row wins. None means no limit is set."""
    rows = db.execute(
        text(
            "select category_code, location_code, max_value from user_limit "
            "where user_id = :u and document = :d "
            "and (category_code is null or category_code = :c) "
            "and (location_code is null or location_code = :l)"
        ),
        {"u": user_id, "d": document, "c": category, "l": location},
    ).all()
    if not rows:
        return None
    best = max(rows, key=lambda r: ((r[0] is not None) + (r[1] is not None), r[2]))
    return Decimal(best[2])


def within_limit(
    db: Session,
    user_id: int,
    document: str,
    value: Decimal,
    *,
    category: str | None = None,
    location: str | None = None,
) -> bool:
    """No limit row means the user may not approve: a limit has to be given on purpose."""
    limit = approval_limit(db, user_id, document, category=category, location=location)
    return limit is not None and value <= limit


def authorize_approval(
    db: Session,
    user_id: int,
    *,
    action: str,
    document: str,
    value: Decimal,
    duty: str,
    case_actors: Mapping[str, sod.Actor],
    category: str | None = None,
    location: str | None = None,
    department: str | None = None,
) -> None:
    """All three checks for an approval: role, value limit, segregation of duties. Raises PermissionDenied."""
    if not can(db, user_id, action, location=location, department=department):
        raise PermissionDenied(f"role does not allow {action} here")
    if not within_limit(db, user_id, document, value, category=category, location=location):
        raise PermissionDenied(f"value {value} is above the user's limit for {document}")
    try:
        sod.check_segregation(case_actors, duty, sod.user(user_id))
    except sod.SegregationError as exc:
        raise PermissionDenied(str(exc)) from None


def need_any(db: Session, user_id: int, *actions: str, what: str | None = None) -> None:
    """Refuse (403) unless one of the user's roles grants one of the actions."""
    if not any(can_anywhere(db, user_id, a) for a in actions):
        raise refused(*actions, what=what)


def require(action: str) -> Callable[..., TenantContext]:
    """FastAPI dependency: the caller needs a role that grants this action (anywhere in the tenant)."""
    return require_any(action)


def require_any(*actions: str, what: str | None = None) -> Callable[..., TenantContext]:
    """FastAPI dependency: the caller needs a role that grants at least one of these actions (the first is named in
    the refusal). The codes are kept on the dependency as `permissions`, so tests can read what a route asks for."""

    def dependency(
        ctx: Annotated[TenantContext, Depends(tenant_context)],
        db: Annotated[Session, Depends(tenant_session)],
    ) -> TenantContext:
        need_any(db, ctx.user_id, *actions, what=what)
        return ctx

    dependency.permissions = actions  # type: ignore[attr-defined]
    return dependency


# Who may read what. Each group is the permissions of the menu item that opens the screen (ui/index.html, `data-needs`;
# tests/test_read_permissions.py fails when the two drift), plus the people whose own screens read the same data, plus
# `audit.view`: the administrator reads the whole flow, and writes none of it.
SUPPLIERS = ("supplier.view", "supplier.propose", "supplier.documents", "supplier.activate", "supplier.verify_bank")
REQUESTS = ("request.view", "request.view_own", "request.create")
INVOICES = ("invoice.view", "invoice.book", "invoice.match", "invoice.approve")
PAYMENTS = ("payment.view", "payment.propose", "payment.approve")
CONTRACTS = ("contract.manage", "contract.activate")
QUOTATIONS = ("rfq.create", "rfq.send", "po.approve")
ORDERS = ("po.create", "po.approve", "po.send", "grn.create", "invoice.view")
RECEIVING = ("grn.create", "po.create", "grn.inspect")
STOCK = ("stock.view", "replenishment.run")
CONTROL_TOWER = ("po.approve", "payment.approve", "request.approve", "po.create", "payment.propose", "audit.view")
PLAN = (
    "mrp.run", "mrp.release", "demand.import", "material.manage", "rfq.create", "po.create", "request.approve",
    "po.approve",
)  # fmt: skip
TRAIL = ("audit.view", "request.approve", "po.approve", "invoice.approve", "payment.approve")
AUDIT = "audit.view"

# group: (permissions, what a person without them may not do)
_GROUPS: dict[str, tuple[tuple[str, ...], str]] = {
    "suppliers": (SUPPLIERS, "see suppliers"),
    # a supplier's name to pick from (an invoice, a statement, a budget line), without spend, contacts or tax numbers
    "supplier_names": (
        (*SUPPLIERS, *INVOICES, *PAYMENTS, "gst.reconcile", "budget.manage", "price.view", "po.create", "rfq.create"),
        "see suppliers",
    ),
    "requests": (REQUESTS, "see purchase requests"),
    "quotations": ((*QUOTATIONS, *CONTRACTS), "see quotation requests"),
    "orders": (ORDERS, "see purchase orders"),
    # the order register is also read by the people who work from an order: suppliers, invoices, payments, the close
    "orders_read": (
        (*ORDERS, *SUPPLIERS, *INVOICES, *PAYMENTS, "budget.manage", "gst.reconcile", "price.view"),
        "see purchase orders",
    ),
    "receiving": (RECEIVING, "see receipts and returns"),
    "unordered": ((*RECEIVING, "grn.unordered_approve"), "see goods received without an order"),
    "contracts": ((*CONTRACTS, *SUPPLIERS), "see rate contracts"),
    "stock": (STOCK, "see stock"),
    # a requester sees what is on hand where they ask for it, on the request page
    "stock_read": ((*STOCK, "material.manage", "master.view", "grn.create", *REQUESTS), "see stock"),
    "control_tower": (CONTROL_TOWER, "see the control tower and the key figures"),
    # the Dashboard's company figures (orders, spend, invoices): whoever works on the flow, not a requester or planner
    "dashboard": (
        (*CONTROL_TOWER, *INVOICES, *PAYMENTS, *RECEIVING, *CONTRACTS, *QUOTATIONS, "budget.manage", "gst.reconcile"),
        "see the company figures",
    ),
    "plan": (PLAN, "see the plan to quotation"),
    # a record page's flow strip: whoever can open a record
    "trace": (
        (*REQUESTS, *PLAN, *ORDERS, *INVOICES, *PAYMENTS, *SUPPLIERS, *CONTRACTS, *QUOTATIONS),
        "see where a record stands in the flow",
    ),
    "trail": (TRAIL, "see what the agents did"),
    "invoices": (INVOICES, "see supplier invoices"),
    "payments": (PAYMENTS, "see payments"),
}
SCREENS: dict[str, tuple[str, ...]] = {
    name: tuple(dict.fromkeys((*perms, AUDIT))) for name, (perms, _) in _GROUPS.items()
}
WORDS: dict[str, str] = {name: what for name, (_, what) in _GROUPS.items()}
# who may open a purchase order's page (the page also serves the people who work from the order)
ORDER_PAGE = (*SCREENS["orders_read"], "grn.inspect", "mrp.run", "material.manage")


def reads(screen: str) -> Any:
    """`dependencies=[reads("orders")]` on a route: the caller needs a permission of that screen's group."""
    return Depends(require_any(*SCREENS[screen], what=WORDS[screen]))


def need_screen(db: Session, user_id: int, screen: str) -> None:
    """The same question asked inside a handler (an export reads a list by calling its function, not its route)."""
    need_any(db, user_id, *SCREENS[screen], what=WORDS[screen])
