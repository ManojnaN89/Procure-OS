"""The Purchase Manager's Budgets and Reports pages (`#/budgets`, `#/reports`): budgets against what is used, spend,
savings and their opportunities, suppliers, time from request to order, contract compliance, and the team (workload,
stuck items, buyer performance, reassign, remind). Everything but the writes is read only.

Reading needs `reports.view` (budgets: `budget.view`, `budget.manage` or `reports.view`); a manager sees the plants their
role covers. Moving work between buyers and assigning an opportunity need `team.reassign`; asking for a budget change
needs `budget.manage` (it makes a proposal another holder decides). Money as strings with two places.
"""

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from p2p.approvals import budget_overview, budget_periods
from p2p.formulas.calendar import business_today
from p2p.orders import opportunities, reassign, savings
from p2p.platform import manager_reports, reference, routing, team_work
from p2p.platform.boards import manager as manager_board
from p2p.platform.boards.common import Env
from p2p.platform.permissions import require, require_any

router = APIRouter(prefix="/api/manager", tags=["manager"])
Db = Annotated[Session, Depends(routing.tenant_session)]
BudgetReader = Annotated[routing.TenantContext, Depends(require_any("budget.view", "budget.manage", "reports.view"))]
Reader = Annotated[routing.TenantContext, Depends(require("reports.view"))]
Mover = Annotated[routing.TenantContext, Depends(require("team.reassign"))]
BudgetManager = Annotated[routing.TenantContext, Depends(require("budget.manage"))]


def _refused(exc: Exception) -> HTTPException:
    return HTTPException(int(getattr(exc, "status", 409)), str(exc))


# ---- budgets ---------------------------------------------------------------------------------------------------------------


Period = Literal["month", "quarter", "year"] | None  # none: the company's budget period (decision 12)


@router.get("/budgets")
def budgets(db: Db, ctx: BudgetReader, period: Period = None) -> dict[str, Any]:
    """Every budget from 1 April to the end of the period: Waiting approval + On order + Spent + Left = Budget."""
    return budget_overview.overview(db, business_today(), period, ctx)


@router.get("/budgets/{holder}")
def budget_detail(holder: str, db: Db, ctx: BudgetReader, centre: bool = True, period: Period = None) -> dict[str, Any]:
    """One budget: its row, the period by month and the documents that used it."""
    found = budget_overview.detail(db, holder, centre, business_today(), period, ctx)
    if found is None:
        raise HTTPException(404, "No such budget")
    return found


class ChangeIn(BaseModel):
    holder: str
    centre: bool = True
    kind: str = "add"
    amount: str | None = None
    reason: str | None = None
    gl_code: str | None = None


@router.post("/budgets/change-request", status_code=201)
def request_change(body: ChangeIn, db: Db, ctx: BudgetManager) -> dict[str, Any]:
    try:
        pid = budget_overview.request_change(db, ctx.user_id, body.model_dump(), business_today())
    except budget_periods.PeriodError as exc:
        db.rollback()
        raise _refused(exc) from None
    return {"proposal_id": pid, "status": "pending"}


# ---- reports -----------------------------------------------------------------------------------------------------------------


def _scope(
    db: Db, ctx: routing.TenantContext, period: str, start: date | None, end: date | None, plant: str | None
) -> tuple[list[str] | None, date, date]:
    allowed = manager_reports.allowed_places(db, ctx.user_id)
    try:
        first, last = manager_reports.window(period, start, end, business_today())
        return manager_reports.places(allowed, plant), first, last
    except manager_reports.ReportError as exc:
        raise _refused(exc) from None


@router.get("/reports/plants")
def report_plants(db: Db, ctx: Reader) -> list[dict[str, str]]:
    return manager_reports.plants(db, manager_reports.allowed_places(db, ctx.user_id))


@router.get("/reports/spend")
def report_spend(
    db: Db,
    ctx: Reader,
    period: str = "fy",
    start: date | None = None,
    end: date | None = None,
    plant: str | None = None,
) -> dict[str, Any]:
    where, first, last = _scope(db, ctx, period, start, end, plant)
    return {"from": first, "to": last, **manager_reports.spend(db, where, first, last)}


@router.get("/reports/savings")
def report_savings(
    db: Db,
    ctx: Reader,
    period: str = "fy",
    start: date | None = None,
    end: date | None = None,
    plant: str | None = None,
) -> dict[str, Any]:
    where, first, last = _scope(db, ctx, period, start, end, plant)
    found = opportunities.collect(db, where, business_today())
    return {
        "from": first, "to": last, **savings.net_savings(db, where, first, last),
        "opportunities": found, "buyers": reassign.buyers(db, ctx.slug),
    }  # fmt: skip


@router.get("/reports/suppliers")
def report_suppliers(
    db: Db,
    ctx: Reader,
    period: str = "fy",
    start: date | None = None,
    end: date | None = None,
    plant: str | None = None,
) -> dict[str, Any]:
    where, first, last = _scope(db, ctx, period, start, end, plant)
    return {"from": first, "to": last, **manager_reports.suppliers(db, where, first, last)}


@router.get("/reports/cycle")
def report_cycle(
    db: Db,
    ctx: Reader,
    period: str = "fy",
    start: date | None = None,
    end: date | None = None,
    plant: str | None = None,
) -> dict[str, Any]:
    where, first, last = _scope(db, ctx, period, start, end, plant)
    return {"from": first, "to": last, **manager_reports.cycle(db, where, first, last)}


@router.get("/reports/compliance")
def report_compliance(
    db: Db,
    ctx: Reader,
    period: str = "fy",
    start: date | None = None,
    end: date | None = None,
    plant: str | None = None,
) -> dict[str, Any]:
    where, first, last = _scope(db, ctx, period, start, end, plant)
    return {"from": first, "to": last, **manager_reports.compliance(db, where, first, last)}


class AssignIn(BaseModel):
    key: str
    to: str
    note: str = ""


@router.post("/opportunities/assign", status_code=201)
def assign_opportunity(body: AssignIn, db: Db, ctx: Mover) -> dict[str, Any]:
    try:
        task_id = opportunities.assign(db, ctx.slug, body.key, body.to, body.note, ctx.user_id, business_today())
    except opportunities.AssignError as exc:
        db.rollback()
        raise _refused(exc) from None
    return {"task_id": task_id}


# ---- team --------------------------------------------------------------------------------------------------------------------


@router.get("/team/workload")
def team_workload(db: Db, ctx: Reader) -> dict[str, Any]:
    manager_reports.allowed_places(db, ctx.user_id)
    return team_work.workload(db, ctx.slug, business_today(), reference.company_calendar(db))


@router.get("/team/person/{code}")
def team_person(code: str, db: Db, ctx: Reader) -> dict[str, Any]:
    manager_reports.allowed_places(db, ctx.user_id)
    try:
        return team_work.person_items(db, ctx.slug, code, business_today(), reference.company_calendar(db))
    except team_work.TeamError as exc:
        raise _refused(exc) from None


@router.get("/team/stuck")
def team_stuck(db: Db, ctx: Reader) -> dict[str, Any]:
    manager_reports.allowed_places(db, ctx.user_id)
    today, calendar = business_today(), reference.company_calendar(db)
    rows = team_work.stuck(db, today, calendar)
    # the lines the Manager board's Escalated deliveries figure counts, from the same function, so the two always agree
    escalated = manager_board.escalated_rows(Env(db, ctx, today, calendar))
    return {"rows": rows, "escalated": escalated, "buyers": reassign.buyers(db, ctx.slug)}


@router.get("/team/performance")
def team_performance(
    db: Db,
    ctx: Reader,
    period: str = "90",
    start: date | None = None,
    end: date | None = None,
    plant: str | None = None,
) -> dict[str, Any]:
    where, first, last = _scope(db, ctx, period, start, end, plant)
    return team_work.buyer_performance(db, ctx.slug, where, first, last)


class ReassignIn(BaseModel):
    kind: str
    no: str
    to: str
    reason: str = ""
    owner_only: bool = False


@router.post("/team/reassign")
def team_reassign(body: ReassignIn, db: Db, ctx: Mover) -> dict[str, Any]:
    try:
        return reassign.reassign(
            db, ctx.slug, body.kind, body.no, body.to, body.reason, ctx.user_id, owner_only=body.owner_only
        )
    except reassign.ReassignError as exc:
        db.rollback()
        raise _refused(exc) from None


class RemindIn(BaseModel):
    kind: str
    ref: str


@router.post("/team/remind")
def team_remind(body: RemindIn, db: Db, ctx: Reader) -> dict[str, Any]:
    manager_reports.allowed_places(db, ctx.user_id)
    try:
        return team_work.remind(
            db, ctx.slug, body.kind, body.ref, ctx.user_id, business_today(), reference.company_calendar(db)
        )
    except team_work.TeamError as exc:
        db.rollback()
        raise _refused(exc) from None
