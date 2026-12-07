"""The Manager board (approver and oversight): decisions waiting, cases stuck, supply at risk, budgets near their limit."""

from datetime import timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from p2p.agents import autopilot_activity
from p2p.formulas import boards as rules
from p2p.formulas.calendar import business_now
from p2p.formulas.fy import fy_bounds
from p2p.formulas.words import count
from p2p.orders import presentation
from p2p.platform import control_tower, settings, workspace_api
from p2p.platform.autopilot_api import LOG_READ
from p2p.platform.boards import supply
from p2p.platform.boards.common import SUPPLIER, Env, Row, as_date, day, inr, joined, kpi, money, rec, short_place
from p2p.platform.rows import rows as _rows

INBOX = "#/approvals/decisions?decisionType=all&search="
BUDGETS = "#/control-tower?tab=budgets"
BUDGET_READ = ("budget.view", "budget.manage", "reports.view")
READS_LOG: tuple[str, ...] = LOG_READ.permissions  # type: ignore[attr-defined]  # who may read the Autopilot log
# The control tower's stages, read in the seven steps a manager follows.
WAIT_STAGES = [
    ("Request approval", ("request_approval",)),
    ("Sourcing and quotes", ("sourcing", "rfq_out", "award")),
    ("Order approval", ("po_approval",)),
    ("Supplier to accept", ("po_sent",)),
    ("Delivery", ("awaiting_receipt",)),
    ("Invoice", ("awaiting_invoice", "invoice_blocked")),
    ("Payment", ("awaiting_payment",)),
]


def decisions(env: Env) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = workspace_api.decisions_inbox(env.db, env.ctx)["items"]
    return items


def decisions_figure(env: Env, items: list[dict[str, Any]]) -> dict[str, str]:
    total = sum((money(i.get("value")) or Decimal(0) for i in items), Decimal(0))
    oldest = max((int(i.get("age_days") or 0) for i in items), default=0)
    escalate = int(settings.number(env.db, "approval_escalation_days", "2"))
    tone = rules.age_tone(oldest, 1, escalate) if items else ""
    shown = f"{len(items)} · {inr(total)}" if items and total else str(len(items))
    sub = (
        ("oldest: today" if oldest == 0 else f"oldest: {count(oldest, 'working day')}")
        if items
        else "nothing waits for you"
    )
    return kpi("decisions", "Waiting for my decision", shown, sub, tone, INBOX)


def stages(env: Env) -> list[dict[str, Any]]:
    """Cases per manager stage in three age bands (0-2, 3-7, 8+ working days)."""
    tower = {
        s["stage"]: s
        for s in control_tower.tower(
            env.db, env.today, env.calendar, places=control_tower.places_for(env.db, env.uid, None)
        )["stages"]
    }
    out = []
    for title, keys in WAIT_STAGES:
        b = {"fresh": 0, "waiting": 0, "stuck": 0}
        for key in keys:
            buckets = tower.get(key, {}).get("buckets", {})
            b["fresh"] += buckets.get("0-2", 0)
            b["waiting"] += buckets.get("3-7", 0)
            b["stuck"] += buckets.get("8-14", 0) + buckets.get("15+", 0)
        out.append({"label": title, "values": b})
    return out


def stuck_figure(rows: list[dict[str, Any]]) -> dict[str, str]:
    stuck = sum(r["values"]["stuck"] for r in rows)
    worst = max(rows, key=lambda r: r["values"]["stuck"], default=None)
    sub = (
        f"{'at' if stuck == 1 else 'most at'} {worst['label'].lower()}"
        if stuck and worst
        else f"nothing waiting over {rules.STUCK_DAYS} working days"
    )
    return kpi("stuck", "Cases stuck", str(stuck), sub, rules.RED if stuck else "",
               f"#/control-tower?min_age={rules.STUCK_DAYS + 1}")  # fmt: skip


def budgets(env: Env) -> list[dict[str, Any]]:
    """Each cost centre (or place) with a budget this financial year: the year's budget and what requests and orders
    hold plus what was spent so far."""
    start, end = fy_bounds(env.today)
    window = {"a": start.strftime("%Y-%m"), "z": end.strftime("%Y-%m"), "t": env.today.strftime("%Y-%m")}
    planned = _rows(
        env.db,
        """
        select coalesce(b.cost_centre_code, b.location_code) as holder, b.cost_centre_code is not null as centre,
               coalesce(c.name, l.name) as name, sum(b.amount) as budget, o.name as owner
        from budget b left join cost_centre c on c.code = b.cost_centre_code left join location l on l.code = b.location_code
        left join org_user o on o.code = c.owner_user and o.active
        where b.period between :a and :z and (b.cost_centre_code is not null or b.location_code is not null)
        group by 1, 2, 3, 5
        """,
        **window,
    )
    used: dict[tuple[bool, str], Decimal] = {}
    for centre, column in ((True, "cost_centre_code"), (False, "location_code")):
        for r in _rows(
            env.db,
            f"select {column} as holder, sum(amount) as used from budget_use where {column} is not null "  # noqa: S608 - fixed column
            "and (part <> 'spent' or period between :a and :t) group by 1",
            **window,
        ):
            used[(centre, str(r["holder"]))] = Decimal(r["used"])
    out = []
    for r in planned:
        spent = used.get((bool(r["centre"]), str(r["holder"])), Decimal(0))
        budget = Decimal(r["budget"])
        share = rules.budget_used_share(spent, budget)
        out.append(
            {
                **r,
                "used": spent,
                "budget": budget,
                "share": share,
                "tone": rules.budget_tone(spent, budget),
            }
        )
    return sorted(out, key=lambda r: -(r["share"] or Decimal(0)))


def budget_percent(share: Decimal | None) -> str | None:
    return str((share * 100).quantize(Decimal("0.01"))) if share is not None else None


def budget_figure(env: Env, rows: list[dict[str, Any]], href: str) -> dict[str, str]:
    watched = [r for r in rows if r["tone"]]
    if watched:
        top = watched[0]
        sub = f"{top['name']} at {budget_percent(top['share'])}%"
    else:
        sub = "no budget set" if not rows else "every budget below 90% used"
    return kpi(
        "budgets", "Budgets at or above 90%", str(len(watched)), sub, rules.worst(*(r["tone"] for r in watched)), href
    )


def budget_chart(env: Env) -> dict[str, Any]:
    """The year's budget month by month against what is spent, plus what is held today, and the year at that rate."""
    start, end = fy_bounds(env.today)
    centres = bool(_rows(env.db, "select 1 from budget where cost_centre_code is not null limit 1"))
    column = "cost_centre_code" if centres else "location_code"
    months = [(start.replace(day=1) + timedelta(days=31 * n)).replace(day=1) for n in range(12)]
    keys = [m.strftime("%Y-%m") for m in months]
    budget_by = {
        r["period"]: Decimal(r["amount"])
        for r in _rows(env.db, f"select period, sum(amount) as amount from budget where {column} is not null "  # noqa: S608
                       "and period = any(:p) group by 1", p=keys)
    }  # fmt: skip
    spent_by = {
        r["period"]: Decimal(r["amount"])
        for r in _rows(env.db, f"select period, sum(amount) as amount from budget_use where {column} is not null "  # noqa: S608
                       "and part = 'spent' and period = any(:p) group by 1", p=keys)
    }  # fmt: skip
    held = Decimal(
        _rows(env.db, f"select coalesce(sum(amount), 0) as a from budget_use where {column} is not null "  # noqa: S608
              "and part <> 'spent'")[0]["a"]
    )  # fmt: skip
    now = env.today.strftime("%Y-%m")
    plan, actual, running_plan, running = [], [], Decimal(0), Decimal(0)
    for key in keys:
        running_plan += budget_by.get(key, Decimal(0))
        plan.append(str(running_plan))
        if key <= now:
            running += spent_by.get(key, Decimal(0))
            actual.append(str(running + (held if key == now else 0)))
    used = Decimal(actual[-1]) if actual else Decimal(0)
    elapsed = (env.today - start).days + 1
    year_end = used / elapsed * ((end - start).days + 1) if used > 0 else Decimal(0)
    return {
        "key": "budget", "kind": "line", "title": "Budget use this year",
        "sub": f"{'all cost centres' if centres else 'all places'}, April to March", "unit": "Rs",
        "labels": [m.strftime("%b") for m in months], "plan": plan, "actual": actual,
        "projection": str(year_end.quantize(Decimal("0.01"))) if used > 0 else None,
        "notes": {"plan": f"budget {inr(running_plan)}", "actual": f"{inr(used)} today",
                  "projection": f"{inr(year_end)} at this rate" if used > 0 else ""},
        "series": [
            {"key": "actual", "label": "spent + held by requests and orders", "color": "#0F6F6B"},
            {"key": "plan", "label": "budget", "color": "#798B99", "dash": True},
        ],
        "empty": "No budget is set for this financial year." if running_plan == 0 else "",
    }  # fmt: skip


def stage_chart(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "key": "stages", "kind": "hbars", "title": "Where cases wait", "sub": "cases per stage, by working days waiting",
        "series": [
            {"key": "fresh", "label": "0-2 days", "color": "#0F6F6B"},
            {"key": "waiting", "label": "3-7", "color": "#D9A441"},
            {"key": "stuck", "label": "8+", "color": "#B42318"},
        ],
        "bars": rows, "empty": "No case is open." if not any(sum(r["values"].values()) for r in rows) else "",
    }  # fmt: skip


def recommendations(env: Env, items: list[dict[str, Any]], budget_rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    out = []
    start, end = fy_bounds(env.today)
    for r in budget_rows:
        passes = rules.passes_budget_on(r["used"], r["budget"], start, env.today)
        if passes and passes <= end:
            out.append(rec("Budget run rate", f"Passes budget about {day(passes, env.today)}",
                           f"{r['name']} is at {budget_percent(r['share'])}% of {inr(r['budget'])} for the year.",
                            "Review the budget", f"{BUDGETS}&{urlencode({'holder': r['holder'], 'centre': str(r['centre']).lower()})}"))  # fmt: skip
            break
    old = [i for i in items if (i.get("age_days") or 0) >= 1]
    if len(items) >= 2:
        total = sum((money(i.get("value")) or Decimal(0) for i in items), Decimal(0))
        out.append(rec("Decide together", f"{count(len(items), 'decision')} · {inr(total)}",
                       f"{joined(sorted({str(i['kind_label']) for i in items}))}"
                       + (f"; {count(len(old), 'decision')} waiting since before today." if old else "."),
                       "Open Approval Inbox", INBOX))  # fmt: skip
    month = autopilot_activity.activity(env.db, env.uid, business_now(), "month", None)["summary"] if env.can(
        *READS_LOG) else {"done": 0, "handed": 0}  # fmt: skip
    if month["done"] or month["handed"]:
        out.append(rec("Autopilot this month", f"{count(month['done'], 'action')} on its own",
                       f"{inr(month['done_value'])} of work done by policy; {count(month['handed'], 'case')} handed to "
                       f"people, {month['open']} still open.", "See each with its reason", "#/automated-report"))  # fmt: skip
    return out[:4]


def decision_rows(env: Env, items: list[dict[str, Any]]) -> list[Row]:
    """Requests and orders waiting for this person, with what they are for and the budget they reach."""
    requests = {
        r["no"]: r
        for r in _rows(
            env.db,
            "select r.no, r.source_ref, r.budget_check, d.name as department, l.name as place, "
            "(select count(*) from request_line x where x.request_no = r.no and x.status <> 'cancelled') as lines "
            "from request r left join department d on d.code = r.department_code "
            "left join location l on l.code = r.ship_to_location where r.no = any(:n)",
            n=[i["record"] for i in items if i["kind"] == "request_approval"],
        )
    }
    orders = {
        r["no"]: r
        for r in _rows(
            env.db,
            f"select p.no, {SUPPLIER} as supplier "  # noqa: S608
            "from po p join supplier s on s.code = p.supplier_code where p.no = any(:n)",
            n=[i["record"] for i in items if i["kind"] == "order_approval"],
        )
    }
    titles = presentation.line_titles(env.db, list(orders))
    out = []
    for i in items:
        no, age = str(i["record"]), int(i.get("age_days") or 0)
        waited = "raised today" if age == 0 else f"waiting {count(age, 'working day')}"
        row = Row(title="", record=no, href=str(i["link"]), amount=money(i.get("value")), note=waited, action="Review",
                  since=as_date(i.get("since")))  # fmt: skip
        if no in requests:
            r = requests[no]
            used = max((Decimal(str(b.get("used_pct") or 0)) for b in r["budget_check"] or []), default=Decimal(0))
            over = any(b.get("status") == "over" for b in r["budget_check"] or [])
            automatic = str(r["source_ref"] or "").startswith("replenishment:")
            place = short_place(str(r["place"] or ""))
            row.title = f"Automatic reorder, {place} stores" if automatic else f"Request for {r['department'] or place}"
            row.detail = f"{count(int(r['lines']), 'line')} · {r['department'] or ''}".rstrip(" ·")
            row.reason = (
                f"Budget {int(used)}% used"
                if used >= 90 or over
                else "Reorder point"
                if automatic
                else "Request approval"
            )
            row.tone = rules.RED if over else rules.AMBER if used >= 90 else ""
            out.append(row)
        elif no in orders:
            o = orders[no]
            row.title, row.detail = titles.get(no, "Purchase order"), o["supplier"]
            row.reason, row.icon = "Order approval", "shopping-cart"
            out.append(row)
    return out


def headline(env: Env, items: list[dict[str, Any]], rows: list[dict[str, Any]], watched: int) -> str:
    stuck = sum(r["values"]["stuck"] for r in rows)
    parts = []
    if items:
        total = sum((money(i.get("value")) or Decimal(0) for i in items), Decimal(0))
        parts.append(f"{count(len(items), 'decision')} {'waits' if len(items) == 1 else 'wait'} for you"
                     + (f", {inr(total)}." if total else "."))  # fmt: skip
    parts.append(
        f"{count(stuck, 'case')} stuck over {rules.STUCK_DAYS} working days." if stuck else "Nothing is stuck."
    )
    if watched:
        parts.append(f"{count(watched, 'budget')} above 90%.")
    return " ".join(parts)


def board(env: Env) -> dict[str, Any]:
    items = decisions(env)
    rows = stages(env) if env.may_read("control_tower") else []
    reads_budget = env.can(*BUDGET_READ)
    budget_rows = budgets(env) if reads_budget else []
    lines = supply.open_lines(env) if env.can(*supply.RISK_READ) else []
    figures = [
        decisions_figure(env, items),
        stuck_figure(rows),
        supply.risk_figure(env, lines, label="Deliveries at risk", by_value=True),
        budget_figure(env, budget_rows, f"{BUDGETS}&watch=true" if reads_budget else ""),
    ]
    return {
        "headline": headline(env, items, rows, int(figures[3]["value"])),
        "action": {"label": "Open Approval Inbox", "href": INBOX},
        "kpis": figures,
        "rows": decision_rows(env, items),
        "recommendations": recommendations(env, items, budget_rows),
        "charts": [stage_chart(rows), *([budget_chart(env)] if reads_budget else [])],
    }
