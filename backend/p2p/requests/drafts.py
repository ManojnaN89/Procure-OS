"""Draft purchase requests made by the platform (replenishment, the shortfall of a material request): the request in
memory, what the approval rules will do with it, writing it with its audit row, and sending it into approval.

The callers decide what to buy and at what estimate; this module only writes and routes, so every automatic request is
written the same way.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import ai_jobs
from p2p.approvals import rules as approval_rules
from p2p.approvals import workflow
from p2p.formulas.calendar import IST, business_today
from p2p.formulas.money import round_money
from p2p.platform import audit, numbering, permissions, tasks
from p2p.platform.sod import Actor

STOCK_SHORTFALL = (
    "r.channel = 'planning' and r.requester is null and exists "
    "(select 1 from material_request_buy b where b.request_no = r.no)"
)
REQUESTER_LABEL = """
    coalesce(u.name, case when r.channel = 'planning' and r.requester is null then (
        select 'Autopilot (stock check ' || (a.after->>'check') || ')'
        from audit_event a
        where a.action = 'stock_check.confirm' and a.entity = 'material_request'
          and a.entity_id in (
              select m.mr_no from material_request_buy b
              join material_request_line m on m.id = b.mr_line_id where b.request_no = r.no
          )
          and a.after->'requests' @> jsonb_build_array(r.no)
        order by a.id desc limit 1
    ) end, (select d.name from department d where d.code = r.department_code))
"""


def can_submit_shortfall(db: Session, user_id: int, req: dict[str, Any], org_code: str | None) -> bool:
    """An assigned owner can send the system's draft into approval at its location and department."""
    if req["status"] not in ("draft", "returned"):
        return False
    scope = {"location": req["ship_to_location"], "department": req["department_code"]}
    if org_code and org_code == req["owner_code"]:
        return any(permissions.can(db, user_id, action, **scope) for action in permissions.REQUESTS)
    return permissions.can(db, user_id, "rfq.create", **scope) and permissions.can(
        db, user_id, "request.submit", **scope
    )


def submit_shortfall(db: Session, tenant: str, no: str, actor: Actor, *, now: datetime) -> str:
    """A confirmed stock need goes through the policy or to the approver named by the request rules."""
    from p2p.agents import autopilot_policy  # noqa: PLC0415 - only shortfalls use this submission path

    today = now.astimezone(IST).date()
    if not autopilot_policy.policy_in_force(db, today).enabled:
        return workflow.submit(db, tenant, no, actor, today=today, now=now).status
    decision = workflow.submit_autopilot(
        db, tenant, no, now=now, attempt_key="stock_check", source_facts={"source_kind": "planning"},
    )
    if decision is None:
        return str(db.execute(text("select status from request where no = :n"), {"n": no}).scalar_one())
    result = workflow.submit(db, tenant, no, actor, today=today, require_human=True, now=now)
    if decision.task_id is not None:
        tasks.complete_task(db, decision.task_id, None, now=now)
    return result.status


@dataclass
class DraftLine:
    item_code: str
    item_name: str
    qty: Decimal
    uom: str
    base_qty: Decimal
    est_price: Decimal
    value: Decimal
    need_by: date
    gl_code: str | None
    reason: str
    stock_status: str = ""
    category_code: str | None = None  # when the lines of one request differ (else the request's)
    stock_qty: Decimal = Decimal(0)  # stock unit: what the line buys for stock (the rest buys for material requests)
    est_source: str | None = None  # where the estimate came from (formulas/estimate.py Estimate.source)
    cost_centre_code: str | None = None  # where the money is charged (the requirement's department at its location)
    project_code: str | None = None


@dataclass
class DraftRequest:
    location_code: str
    category_code: str | None  # None when the lines are of several categories
    priority: str
    lines: list[DraftLine]
    no: str | None = None  # a dry run does not take a number
    department: str | None = None
    route_kind: str = ""  # auto (approves itself), approval (needs people) or blocked (the rules cannot route it)
    route: str = ""  # in words
    outcome: str | None = None  # after submitting: approved or submitted
    submit_error: str | None = None
    owner_code: str | None = None  # who answers for a request the platform raised
    requester: str | None = None

    @property
    def total_value(self) -> Decimal:
        return sum((line.value for line in self.lines), Decimal(0))


# ---- the items: price, unit, account ----------------------------------------------------------

_ITEMS = """
    select i.code, i.name, i.active, i.stocked, i.moq, i.purchase_uom, i.base_uom, i.pack_size, i.standard_price,
           i.default_lead_days, i.category_code, coalesce(i.default_gl, c.default_gl) as gl,
           (select u.factor from uom_conversion u
             where u.item_code = i.code and u.from_uom = i.purchase_uom and u.to_uom = i.base_uom) as factor
    from item i join item_category c on c.code = i.category_code
    where i.code = any(:codes)
"""


def item_info(db: Session, codes: list[str]) -> dict[str, dict[str, Any]]:
    """What a request line needs to know about each item: units, minimum order, standard price, lead time, account."""
    return {r["code"]: dict(r) for r in db.execute(text(_ITEMS), {"codes": sorted(set(codes))}).mappings()}


def purchase_unit(item: dict[str, Any]) -> tuple[str, Decimal]:
    """The unit the item is bought in and how many stock units one of it holds."""
    unit = item["purchase_uom"] or item["base_uom"]
    factor = item["factor"] or (Decimal(item["pack_size"] or 1) if unit != item["base_uom"] else Decimal(1))
    return unit, Decimal(factor)


def planning_department(db: Session) -> str | None:
    """The department a planning request is raised for (a company setting): its head is the nearest manager."""
    value = db.execute(text("select value from app_setting where key = 'replenishment_department'")).scalar()
    return str(value) if value else None


def department_head(db: Session, department: str | None) -> str | None:
    """The person who answers for a department (the owner of a request the platform raised for it)."""
    if not department:
        return None
    found = db.execute(text("select head_user from department where code = :d"), {"d": department}).scalar()
    return str(found) if found else None


def cost_centre(db: Session, department: str | None, location: str | None) -> str | None:
    """The cost centre of one department at one location, when the masters name it. A department can have more than one
    there (production and maintenance share a plant): its own cost centre (CC-PRD for PRD) wins, else the first by code."""
    if not department or not location:
        return None
    found = db.execute(
        text(
            "select code from cost_centre where department_code = :d and location_code = :l and active "
            "order by (code like 'CC-' || cast(:d as text) || '%') desc, code limit 1"
        ),
        {"d": department, "l": location},
    ).scalar()
    return str(found) if found else None


# ---- routing, writing and submitting ----------------------------------------------------------


def route(db: Session, req: DraftRequest, as_of: date) -> None:
    """Say, without writing anything, what the approval rules will do with this request."""
    try:
        rule = approval_rules.find_rule(
            db,
            "request",
            req.total_value,
            as_of,
            spend_type="opex",
            category=req.category_code,
            department=req.department,
            location=req.location_code,
        )
        steps = approval_rules.resolve_chain(
            db,
            rule.roles,
            requester=req.requester,
            department=req.department,
            on_date=as_of,
            location=req.location_code,
        )
    except approval_rules.ApprovalRuleError as exc:
        req.route_kind, req.route = "blocked", str(exc)
        return
    if rule.is_automatic:
        req.route_kind, req.route = "auto", f"Approved automatically ({rule.code} v{rule.version})"
    else:
        who = " then ".join(workflow.name_of(db, st.approver) for st in steps)
        req.route_kind, req.route = "approval", f"Approval by {who} ({rule.code} v{rule.version})"


def write(
    db: Session,
    actor: Actor,
    req: DraftRequest,
    *,
    as_of: date,
    source_ref: str,
    justification: str,
    audit_extra: dict[str, Any] | None = None,
) -> str:
    """Number the request and write a draft with its lines. The caller commits. Returns the number."""
    req.no = numbering.next_number(db, "request", as_of, location_code=req.location_code)
    db.execute(
        text(
            "insert into request (no, ship_to_location, type, priority, need_by, channel, source_ref, justification, "
            "status, total_value, department_code, owner_code, requester) "
            "values (:no, :loc, 'goods', :prio, :need, 'planning', :src, :why, 'draft', :total, :dep, :owner, :requester)"
        ),
        {
            "no": req.no,
            "loc": req.location_code,
            "prio": req.priority,
            "need": min(line.need_by for line in req.lines),
            "src": source_ref,
            "why": justification,
            "total": req.total_value,
            "dep": req.department,
            "owner": req.owner_code,
            "requester": req.requester,
        },
    )
    for n, line in enumerate(req.lines, start=1):
        db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, qty, uom, base_qty, est_price, need_by, "
                "delivery_location, gl_code, category_code, reason, status, stock_qty, est_source, cost_centre_code, project_code) "
                "values (:no, :n, :item, :qty, :uom, :base, :price, :need, :loc, :gl, :cat, :why, 'open', :stock, :src, :cc, :project)"
            ),
            {
                "no": req.no,
                "n": n,
                "item": line.item_code,
                "qty": line.qty,
                "uom": line.uom,
                "base": line.base_qty,
                "price": line.est_price,
                "need": line.need_by,
                "loc": req.location_code,
                "gl": line.gl_code,
                "cat": line.category_code or req.category_code,
                "why": line.reason,
                "stock": line.stock_qty,
                "src": line.est_source,
                "cc": line.cost_centre_code,
                "project": line.project_code,
            },
        )
    audit.record(
        db,
        actor,
        "request.create",
        "request",
        req.no,
        after={
            "status": "draft",
            "channel": "planning",
            "location": req.location_code,
            "category": req.category_code,
            "priority": req.priority,
            "lines": len(req.lines),
            "total_value": str(req.total_value),
            **(audit_extra or {}),
        },
    )
    ai_jobs.monitor_after(db, business_today())
    return req.no


def refresh(db: Session, req: DraftRequest, as_of: date) -> None:
    """After lines were combined into a written request: its lines as they now stand, and the route for its new value."""
    rows = db.execute(
        text(
            "select qty, base_qty, need_by from request_line where request_no = :n and status <> 'cancelled' "
            "order by line_no"
        ),
        {"n": req.no},
    ).all()
    for line, row in zip(req.lines, rows, strict=True):
        line.qty, line.base_qty, line.need_by = row.qty, row.base_qty, row.need_by
        line.value = round_money(line.qty * line.est_price)
    route(db, req, as_of)


def submit(db: Session, tenant: str, requests: list[DraftRequest], actor: Actor, as_of: date) -> None:
    """Send written drafts through approval. One the rules cannot route, or the budget blocks, stays a draft with the
    reason on it."""
    for req in requests:
        assert req.no is not None
        try:
            req.outcome = workflow.submit(db, tenant, req.no, actor, today=as_of).status
        except (approval_rules.ApprovalRuleError, workflow.ApprovalError) as exc:
            db.rollback()
            req.submit_error = str(exc)
