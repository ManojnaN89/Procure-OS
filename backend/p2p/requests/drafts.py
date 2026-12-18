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
from p2p.approvals import budget, system_requests, workflow
from p2p.approvals import rules as approval_rules
from p2p.formulas.calendar import IST, business_today
from p2p.formulas.estimate import line_value
from p2p.formulas.money import format_inr, format_qty
from p2p.formulas.mrp import offset
from p2p.formulas.sourcing import pick_contract_price
from p2p.platform import audit, numbering, permissions, reference, settings, tasks
from p2p.platform.sod import Actor

MOQ_EXCESS_POLICY = "moq_excess_policy"  # round_up (default): buy the supplier's minimum; ask_buyer: buy the need
STOCK_SHORTFALL = (
    "r.channel = 'planning' and r.requester is null and exists "
    "(select 1 from material_request_buy b where b.request_no = r.no)"
)
STOCK_CHECK_ORIGIN = """
    case when r.channel = 'planning' then (
        select a.after->>'check'
        from audit_event a
        where a.action = 'stock_check.confirm' and a.entity = 'material_request'
          and a.after->>'check' is not null
          and a.entity_id in (
              select m.mr_no from material_request_buy b
              join material_request_line m on m.id = b.mr_line_id where b.request_no = r.no
          )
          and (a.after->'requests' @> jsonb_build_array(r.no) or a.after->'created_requests' @> jsonb_build_array(r.no))
        order by (coalesce(a.after->'created_requests', '[]'::jsonb) @> jsonb_build_array(r.no)) desc, a.id limit 1
    ) end
"""
REQUESTER_LABEL = f"""
    coalesce(u.name, 'Stock check ' || ({STOCK_CHECK_ORIGIN}) ||
        coalesce(' · ' || (select owner.name from org_user owner where owner.code = r.owner_code), ''),
        (select d.name from department d where d.code = r.department_code))
"""  # noqa: S608 - fixed SQL fragment


def can_submit(db: Session, user_id: int, req: dict[str, Any], *, is_owner: bool) -> bool:
    """A request owner or someone with the submit grant can send a draft into approval."""
    if req["status"] not in ("draft", "returned"):
        return False
    scope = {"location": req["ship_to_location"], "department": req["department_code"]}
    return permissions.can(db, user_id, "request.submit", **scope) or (
        is_owner and any(permissions.can(db, user_id, action, **scope) for action in permissions.REQUESTS)
    )


def submit_shortfall(
    db: Session, tenant: str, no: str, actor: Actor, *, now: datetime, require_human: bool = False
) -> str:
    """A confirmed stock need goes through the policy or to the approver named by the request rules."""
    from p2p.agents import autopilot_policy  # noqa: PLC0415 - only shortfalls use this submission path

    today = now.astimezone(IST).date()
    if require_human:
        return workflow.submit(db, tenant, no, actor, today=today, require_human=True, now=now).status
    if not autopilot_policy.policy_in_force(db, today).enabled:
        return workflow.submit(db, tenant, no, actor, today=today, now=now).status
    decision = workflow.submit_autopilot(
        db, tenant, no, now=now, attempt_key="stock_check", source_facts={"source_kind": "planning"},
    )  # fmt: skip
    if decision is None:
        return str(db.execute(text("select status from request where no = :n"), {"n": no}).scalar_one())
    result = workflow.submit(db, tenant, no, actor, today=today, require_human=True, now=now)
    if decision.task_id is not None:
        tasks.complete_task(db, decision.task_id, None, now=now)
    return result.status


def draft_handoffs(db: Session, nos: list[str], today: date) -> dict[str, dict[str, str | None]]:
    """The people who have these drafts and the first approval step under today's rules."""
    if not nos:
        return {}
    found = db.execute(
        text("""
            select r.no, r.requester, coalesce(r.requester, r.owner_code) as owner_code,
              u.name as owner_name, d.name as department_name, r.department_code, r.ship_to_location,
              r.total_value, r.type, r.requester is null and u.code = d.head_user as department_head,
              (select array_agg(distinct l.category_code) from request_line l
               where l.request_no = r.no and l.status <> 'cancelled') as categories
            from request r left join org_user u on u.code = coalesce(r.requester, r.owner_code)
            left join department d on d.code = r.department_code
            where r.no = any(:nos) and r.status in ('draft', 'returned')
        """),
        {"nos": nos},
    ).mappings()
    return {
        row["no"]: {
            "owner_code": row["owner_code"],
            "owner": row["owner_name"],
            "department": row["department_name"] if row["department_head"] else None,
            "estimate": format_inr(row["total_value"]),
            **_approval_handoff(db, row, today),
        }
        for row in found
    }


def _approval_handoff(db: Session, row: Any, today: date) -> dict[str, str]:
    scope = {
        "spend_type": "capex" if row["type"] == "capex" else "opex",
        "categories": tuple(row["categories"] or ()),  # a mixed request meets every category's rules
        "department": row["department_code"],
        "location": row["ship_to_location"],
    }
    try:
        rule = approval_rules.find_rule(db, "request", row["total_value"], today, **scope)
        checks = budget.check_request(db, row["no"], today)
        if budget.blocked(checks):
            return {"approval_note": "The budget blocks submission."}
        if system_requests.waived_origin(db, row["no"]) and not workflow.budget_needs_person(db, row["no"], checks):
            return {"approval_note": "Made by the system: needs no approval."}
        if (
            rule.is_automatic and any(c.check.status == "over" for c in checks) and workflow._requires_budget(db)  # noqa: SLF001 - the same budget gate as submitting
        ):
            rule = approval_rules.human_rule(db, "request", row["total_value"], today, **scope)
        steps = approval_rules.resolve_chain(
            db, rule.roles, requester=row["requester"], department=scope["department"],
            on_date=today, location=scope["location"], sources=rule.sources,
        )  # fmt: skip
    except approval_rules.ApprovalRuleError:
        return {"approval_note": "Check the company’s approval rules before submitting."}
    if steps:
        return {"approver": workflow.name_of(db, steps[0].delegate or steps[0].approver)}
    return {"approval_note": "This value is in the automatic approval band."}


@dataclass
class DraftLine:
    item_code: str
    item_name: str
    qty: Decimal
    uom: str
    base_qty: Decimal
    est_price: (
        Decimal | None
    )  # None: nothing to estimate it with; the approver is told, and the value counts as nothing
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
    order_by: date | None = None  # the last day to order it and still have it by need-by (worked out on writing)
    excess: Decimal = Decimal(0)  # stock unit: what a minimum order or pack buys above the need
    excess_reason: str | None = None  # 'moq' or 'pack'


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
    system_source: str | None = None  # the system's source of the request (system_requests.SOURCE_WORDS), if any

    @property
    def total_value(self) -> Decimal:
        return sum((line.value for line in self.lines), Decimal(0))


# ---- the items: price, unit, account ----------------------------------------------------------

_ITEMS = """
    select i.code, i.name, i.active, i.stocked, i.moq, i.purchase_uom, i.base_uom, i.pack_size, i.standard_price,
           i.default_lead_days, i.category_code, i.attributes, coalesce(i.default_gl, c.default_gl) as gl,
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


def rounds_up_moq(db: Session) -> bool:
    """Whether a planned line is lifted to the supplier's minimum order (`moq_excess_policy` round_up, the default) or
    drafted at the need with a note for the buyer (ask_buyer)."""
    return settings.value(db, MOQ_EXCESS_POLICY, "round_up").strip().lower() != "ask_buyer"


def minimum_note(moq_qty: Decimal, qty: Decimal, unit: str) -> str:
    """What a line drafted below the supplier's minimum says, for the buyer to decide."""
    return (
        f"supplier minimum order is {format_qty(moq_qty)} {unit} ({format_qty(moq_qty - qty)} more than needed): "
        "the buyer decides whether to order the minimum"
    )


# ---- when a line must be ordered by -----------------------------------------------------------


def lead_days(db: Session, item_code: str, location: str, unit: str | None, qty: Decimal, as_of: date) -> int | None:
    """The supplier lead time of an item bought at a place: the contract price that applies, when it names one; else
    the place's override or the item's default lead days. None when nothing says."""
    from p2p.sourcing.service import contract_options  # noqa: PLC0415 - sourcing reads requests; read it lazily

    contract = pick_contract_price(contract_options(db, item_code, unit, as_of, location), qty)
    if contract is not None and contract.lead_days is not None:
        return int(contract.lead_days)
    found = db.execute(
        text(
            "select coalesce(il.lead_days_override, i.default_lead_days) from item i "
            "left join item_location il on il.item_code = i.code and il.location_code = :l where i.code = :i"
        ),
        {"i": item_code, "l": location},
    ).scalar()
    return int(found) if found is not None else None


def order_by(
    db: Session, item_code: str, location: str, unit: str | None, qty: Decimal, need_by: date, as_of: date
) -> tuple[date | None, int | None]:
    """The last day a line can be ordered and still arrive by its need-by: the need-by less the lead time in working
    days of the delivery place's calendar (the MRP offset). (None, None) when the item has no lead time."""
    lead = lead_days(db, item_code, location, unit, qty, as_of)
    if lead is None:
        return None, None
    return offset(need_by, lead, reference.calendar_for_location(db, location)), lead


def late_note(order_by_day: date, lead: int, as_of: date) -> str:
    """What a line says when its order-by day has already passed."""
    return f"order-by date {order_by_day.isoformat()} already passed ({lead} working days lead time)"


def _date_line(db: Session, line: DraftLine, location: str, as_of: date) -> None:
    """Set the line's order-by day, and flag it in its reason when that day is already past."""
    if line.order_by is not None or not line.item_code:
        return
    line.order_by, lead = order_by(db, line.item_code, location, line.uom, line.qty, line.need_by, as_of)
    if line.order_by is not None and lead is not None and line.order_by < as_of:
        line.reason = (
            f"{line.reason}; {late_note(line.order_by, lead, as_of)}"
            if line.reason
            else late_note(line.order_by, lead, as_of)
        )


# ---- routing, writing and submitting ----------------------------------------------------------


def route(db: Session, req: DraftRequest, as_of: date) -> None:
    """Say, without writing anything, what the approval rules will do with this request. A request the system makes
    needs no approval when the company says so (system_requests), as submitting it then decides."""
    if req.system_source and not system_requests.need_approval(db) and req.system_source in system_requests.listed(db):
        words = system_requests.SOURCE_WORDS.get(req.system_source, req.system_source)
        req.route_kind, req.route = "auto", f"No approval needed: made by the system from {words}"
        return
    try:
        rule = approval_rules.find_rule(
            db,
            "request",
            req.total_value,
            as_of,
            spend_type="opex",
            categories=tuple({line.category_code or req.category_code for line in req.lines}),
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
        _date_line(db, line, req.location_code, as_of)
        db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, qty, uom, base_qty, est_price, need_by, "
                "delivery_location, gl_code, category_code, reason, status, stock_qty, est_source, cost_centre_code, "
                "project_code, order_by) values (:no, :n, :item, :qty, :uom, :base, :price, :need, :loc, :gl, :cat, "
                ":why, 'open', :stock, :src, :cc, :project, :order_by)"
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
                "order_by": line.order_by,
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
        line.value = line_value(line.qty, line.est_price)
    route(db, req, as_of)


def record_outcomes(db: Session, requests: list[DraftRequest]) -> None:
    """After Autopilot submitted the requests itself: each one's outcome as it now stands (approved or submitted;
    one still a draft has none)."""
    nos = [req.no for req in requests if req.no]
    rows = db.execute(text("select no, status from request where no = any(:nos)"), {"nos": nos}).all()
    status: dict[str, str] = {no: state for no, state in rows}
    for req in requests:
        state = status.get(req.no or "")
        if state in ("approved", "submitted"):
            req.outcome = state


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
