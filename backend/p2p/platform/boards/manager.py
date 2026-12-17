"""The Manager board (approver and oversight): four counts and the decisions that need the person most.

Pending approvals, escalated deliveries, budgets at or above the warning share (90%) and savings this year; below them the nearest-due
decisions. No sentence above the figures, no charts and no recommendations. The approvals are `approval_inbox.entries`,
the same rows the menu badge, the bell and the inbox show, so the count never differs. Escalated deliveries and budgets
use the predicates in `formulas/boards.py`; savings is `orders/savings.py`.
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from p2p.approvals import budget, budget_overview
from p2p.formulas import boards as rules
from p2p.formulas.deliveries import working_days_late
from p2p.formulas.fy import financial_year
from p2p.formulas.money import format_compact_inr
from p2p.formulas.words import count
from p2p.orders import savings
from p2p.platform import approval_inbox, settings
from p2p.platform.boards import supply
from p2p.platform.boards.common import Env, Row, as_date, kpi, money
from p2p.platform.rows import rows as _rows

INBOX = "#/approvals/decisions"
BUDGETS = "#/budgets"
ESCALATED = "#/reports?report=team&team=stuck&stuck=escalated"
SAVINGS = "#/reports?report=savings"
BUDGET_READ = ("budget.view", "budget.manage", "reports.view")
SAVINGS_READ = ("reports.view", "price.view")
QUEUE_SHOWN = 5


def decisions_figure(env: Env, rows: list[dict[str, Any]]) -> dict[str, str]:
    oldest = max((int(r["waiting"]) for r in rows), default=0)
    escalate = int(settings.number(env.db, "approval_escalation_days", "2"))
    tone = rules.age_tone(oldest, 1, escalate) if rows else ""
    sub = (
        ("Oldest today" if oldest == 0 else f"Oldest {count(oldest, 'working day')}")
        if rows
        else "Nothing waits for you"
    )
    return kpi("decisions", "Pending my approval", str(len(rows)), sub, tone, INBOX)


def escalated_lines(env: Env, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The open order lines 3 or more working days late, or holding up a production order that starts within 10 days."""
    return [
        r
        for r in supply.visible_risks(env, lines)
        if rules.delivery_escalated(
            r["due"],
            r["promised_date"],
            r["need_by"],
            env.today,
            env.place_calendar(r["ship_to_location"]),
            r["build_need_by"],
        )  # fmt: skip
    ]


def escalated_figure(env: Env, lines: list[dict[str, Any]]) -> dict[str, str]:
    found = escalated_lines(env, lines)
    late = [days_late(env, r) for r in found if days_late(env, r)]
    sub = (
        f"Longest {count(max(late), 'working day')} late"
        if late
        else "None late"
        if not found
        else "Holding up production"
    )
    return kpi("escalated", "Escalated deliveries", str(len(found)), sub, rules.RED if found else "", ESCALATED)


def days_late(env: Env, line: dict[str, Any]) -> int:
    """Working days since the line was due, at the place the goods go to; 0 when it is not yet due."""
    return working_days_late(line["due"], env.today, env.place_calendar(line["ship_to_location"]))


def escalated_rows(env: Env) -> list[dict[str, Any]]:
    """The lines the Escalated deliveries figure counts, one row each, for its list (Reports, Team, Stuck)."""
    lines = supply.open_lines(env) if env.can(*supply.RISK_READ) else []
    return [
        {
            "po_no": r["po_no"], "line_no": r["line_no"], "item": r["description"] or r["item_code"],
            "supplier": r["supplier"], "buyer": r["owner"], "due": r["due"].isoformat() if r["due"] else None,
            "days_late": days_late(env, r), "build_need_by": r["build_need_by"].isoformat() if r["build_need_by"] else None,
            "value": str(r["value"]),
        }
        for r in sorted(escalated_lines(env, lines), key=lambda r: (-days_late(env, r), r["po_no"], r["line_no"]))
    ]  # fmt: skip


def budgets(env: Env) -> list[dict[str, Any]]:
    """Each cost centre (or place) with a budget in the budget window (1 April to the end of the company's budget
    period, decision 12) and what is used, counted the way the check and the Budgets page count it
    (`budget_overview.usage`: spent in the window, on order, approved and waiting requests)."""
    planned = _rows(
        env.db,
        """
        select coalesce(b.cost_centre_code, b.location_code) as holder, b.cost_centre_code is not null as centre,
               coalesce(c.name, l.name) as name, sum(b.amount) as budget, o.name as owner
        from budget b left join cost_centre c on c.code = b.cost_centre_code left join location l on l.code = b.location_code
        left join org_user o on o.code = c.owner_user and o.active
        where b.period between :a and :b and (b.cost_centre_code is not null or b.location_code is not null)
        group by 1, 2, 3, 5
        """,
        **budget.window(env.db, env.today).months,
    )
    used = budget_overview.usage(env.db, env.today)
    warn = budget.warn_pct(env.db)
    out = []
    for r in planned:
        use = used.get((bool(r["centre"]), str(r["holder"])))
        spent = use.used if use else Decimal(0)
        limit = Decimal(r["budget"])
        share = rules.budget_used_share(spent, limit)
        out.append(
            {
                **r,
                "used": spent,
                "budget": limit,
                "share": share,
                "tone": rules.budget_tone(spent, limit, warn),
            }
        )
    return sorted(out, key=lambda r: -(r["share"] or Decimal(0)))


def budget_percent(share: Decimal | None) -> str | None:
    return str((share * 100).quantize(Decimal("0.01"))) if share is not None else None


def shown_percent(share: Decimal) -> str:
    """The used share as the Budgets page writes it: one decimal, half up (92.0%)."""
    return str((share * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def budget_figure(env: Env, rows: list[dict[str, Any]], href: str = BUDGETS) -> dict[str, str]:
    warn = budget.warn_pct(env.db)
    watched = [r for r in rows if rules.budget_needs_attention(r["used"], r["budget"], warn)]
    top = max(watched, key=lambda r: r["share"], default=None)
    sub = (
        f"Highest {shown_percent(top['share'])}% used"
        if top
        else "no budget set"
        if not rows
        else f"Every budget below {warn:f}% used"
    )
    tone = rules.worst(*(r["tone"] or rules.AMBER for r in watched))
    return kpi("budgets", f"Budgets above {warn:f}%", str(len(watched)), sub, tone, href)


def savings_figure(env: Env) -> dict[str, str]:
    if not env.can(*SAVINGS_READ):
        return kpi("savings", "Savings this year", "—", "", "", SAVINGS)
    net = savings.net_this_year(env.db, env.today)
    value = format_compact_inr(net)
    return kpi("savings", "Savings this year", value, f"FY {financial_year(env.today)}, net of increases", "", SAVINGS)


def queue_rows(rows: list[dict[str, Any]]) -> list[Row]:
    """The decisions nearest their due date first (those with no date after them, oldest first)."""
    far = date.max
    ordered = sorted(rows, key=lambda r: (as_date(r["due"]) or far, -int(r["waiting"]), r["doc_no"]))
    return [
        Row(
            title=r["doc_no"], record=r["doc_no"], href=r["href"],
            detail=" · ".join(x for x in (r["what"], r["requested_by"]) if x), reason=r["type_label"],
            amount=money(r["value"]), due=as_date(r["due"]), action=r["action"], since=None,
        )
        for r in ordered
    ]  # fmt: skip


def board(env: Env) -> dict[str, Any]:
    pending = approval_inbox.entries(env.db, env.ctx)
    budget_rows = budgets(env) if env.can(*BUDGET_READ) else []
    lines = supply.open_lines(env) if env.can(*supply.RISK_READ) else []
    return {
        "headline": "",  # the figures say it
        "action": None,
        "kpis": [
            decisions_figure(env, pending),
            escalated_figure(env, lines),
            budget_figure(env, budget_rows),
            savings_figure(env),
        ],
        "rows": queue_rows(pending),
        "recommendations": [],
        "charts": [],
        "activity": False,
        "queue_limit": QUEUE_SHOWN,
        "queue_href": INBOX,
    }
