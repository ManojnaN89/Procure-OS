"""The Budgets page of the Purchase Manager: one row per cost centre (and per plant that has a budget of its own).

Read only. The figures come from the same place as the check on a request (`budget` and the view `budget_use`, see
`budget.py`), so a page, the Dashboard card and the check on an order never disagree:

- Budget: the year's budget (1 April to 31 March), every account added.
- Actual: what the year has really spent up to this month (stocked lines when accepted at receipt, the rest when paid).
- Committed: open order lines at the order price, less what is already actual on them, and approved requests not yet
  ordered at their estimates.
- Pending approval: requests that wait for an approval, at their estimates.
- Available: Budget less Actual, Committed and Pending. Used is the same three added, as a share of the budget.
- Projected year end: `formulas.budget.projected_year_end` (actual per elapsed month x 12, plus what is committed; pending
  requests are not commitments yet).

A change of budget is never made here: "request change" proposes an adjustment (`budget_periods.propose_adjustment`),
which a holder of `budget.manage` other than the proposer decides.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy.orm import Session

from p2p.approvals import budget, budget_periods
from p2p.formulas import budget as rules
from p2p.formulas.fy import financial_year, fy_bounds
from p2p.platform import settings
from p2p.platform.rows import rows as _rows

ZERO = Decimal("0.00")
PCT = Decimal("0.1")
OLD_DAYS = 90  # an open order with nothing received for this many days is an old commitment


@dataclass
class Use:
    actual: Decimal = ZERO
    ordered: Decimal = ZERO
    approved: Decimal = ZERO
    pending: Decimal = ZERO

    @property
    def committed(self) -> Decimal:
        return self.ordered + self.approved

    @property
    def used(self) -> Decimal:
        return self.actual + self.committed + self.pending


def _months(today: date) -> dict[str, str]:
    start, end = fy_bounds(today)
    return {"a": start.strftime("%Y-%m"), "z": end.strftime("%Y-%m"), "t": today.strftime("%Y-%m")}


def _usage(db: Session, today: date) -> dict[tuple[bool, str], Use]:
    """What each cost centre (True) and each place (False) has used this year, in the four parts."""
    window = _months(today)
    out: dict[tuple[bool, str], Use] = {}
    for centre, column in ((True, "cost_centre_code"), (False, "location_code")):
        for r in _rows(
            db,
            f"""select u.{column} as holder,
                   coalesce(sum(u.amount) filter (where u.part = 'spent' and u.period between :a and :t), 0) as actual,
                   coalesce(sum(u.amount) filter (where u.part = 'order'), 0) as ordered,
                   coalesce(sum(u.amount) filter (where u.part = 'request' and q.status = 'approved'), 0) as approved,
                   coalesce(sum(u.amount) filter (where u.part = 'request' and q.status = 'submitted'), 0) as pending
                from budget_use u left join request q on q.no = u.request_no and u.part = 'request'
                where u.{column} is not null group by 1""",  # noqa: S608 - a fixed column name
            a=window["a"],
            t=window["t"],
        ):
            out[(centre, str(r["holder"]))] = Use(
                Decimal(r["actual"]), Decimal(r["ordered"]), Decimal(r["approved"]), Decimal(r["pending"])
            )
    return out


def _planned(db: Session, today: date) -> list[dict[str, Any]]:
    window = _months(today)
    return _rows(
        db,
        """
        select coalesce(b.cost_centre_code, b.location_code) as holder, b.cost_centre_code is not null as centre,
               coalesce(c.name, l.name) as name, coalesce(c.location_code, b.location_code) as plant_code,
               sum(b.amount) as budget
        from budget b left join cost_centre c on c.code = b.cost_centre_code
        left join location l on l.code = b.location_code
        where b.period between :a and :z and (b.cost_centre_code is not null or b.location_code is not null)
        group by 1, 2, 3, 4 order by 2 desc, 3
        """,
        a=window["a"],
        z=window["z"],
    )


def _percent(value: Decimal, budget_: Decimal) -> Decimal | None:
    return (value * 100 / budget_).quantize(PCT, rounding=ROUND_HALF_UP) if budget_ > 0 else None


def _row(plan: dict[str, Any], use: Use, plants: dict[str, str], elapsed: Decimal, near: Decimal) -> dict[str, Any]:
    amount = Decimal(plan["budget"])
    projected = rules.projected_year_end(use.actual, use.committed, elapsed, amount) if amount > 0 else None
    return {
        "holder": plan["holder"],
        "centre": bool(plan["centre"]),
        "name": plan["name"] if plan["centre"] else "Plant budget",
        "plant_code": plan["plant_code"],
        "plant": plants.get(str(plan["plant_code"]), plan["plant_code"]),
        "budget": str(amount.quantize(ZERO)),
        "actual": str(use.actual.quantize(ZERO)),
        "committed": str(use.committed.quantize(ZERO)),
        "pending": str(use.pending.quantize(ZERO)),
        "available": str((amount - use.used).quantize(ZERO)),
        "used_pct": None if _percent(use.used, amount) is None else str(_percent(use.used, amount)),
        "projected": None if projected is None else str(projected),
        "projected_pct": None if projected is None else str(_percent(projected, amount)),
        "status": rules.budget_status(use.used, amount, near_pct=near),
    }


def _alerts(rows: list[dict[str, Any]], near: Decimal) -> list[dict[str, str]]:
    out = []
    for r in rows:
        label = f"{r['name']} · {r['plant']}"
        used, projected = Decimal(r["used_pct"] or 0), Decimal(r["projected_pct"] or 0)
        if r["status"] == "over":
            out.append({"tone": "danger", "holder": r["holder"], "text": f"{label}: {used}% used, over budget"})
        elif r["status"] == "near":
            out.append(
                {"tone": "warning", "holder": r["holder"], "text": f"{label}: {used}% used, past the {near:f}% alert"}
            )
        if r["status"] != "over" and projected > rules.OVER_PCT:
            out.append({"tone": "danger", "holder": r["holder"],
                        "text": f"{label}: projected {projected:.0f}% by year end, past the 100% alert"})  # fmt: skip
    return out


def _plants(db: Session) -> dict[str, str]:
    return {str(r["code"]): str(r["name"]) for r in _rows(db, "select code, name from location")}


def overview(db: Session, today: date) -> dict[str, Any]:
    """The table, its total (cost centres only: a plant budget would count the same money again) and the alerts."""
    near = settings.number(db, "budget_near_pct", str(rules.NEAR_PCT))
    elapsed = rules.months_elapsed(fy_bounds(today)[0], today)
    plants, usage = _plants(db), _usage(db, today)
    planned = _planned(db, today)
    rows = [_row(p, usage.get((bool(p["centre"]), str(p["holder"])), Use()), plants, elapsed, near) for p in planned]
    centres = [(p, usage.get((True, str(p["holder"])), Use())) for p in planned if p["centre"]]
    total_budget = sum((Decimal(p["budget"]) for p, _ in centres), Decimal(0))
    sums = Use(
        sum((u.actual for _, u in centres), ZERO), sum((u.ordered for _, u in centres), ZERO),
        sum((u.approved for _, u in centres), ZERO), sum((u.pending for _, u in centres), ZERO),
    )  # fmt: skip
    projected = rules.projected_year_end(sums.actual, sums.committed, elapsed) if centres else None
    return {
        "fy": financial_year(today),
        "from": fy_bounds(today)[0].isoformat(),
        "to": fy_bounds(today)[1].isoformat(),
        "near_pct": str(near),
        "rows": rows,
        "total": {
            "budget": str(total_budget.quantize(ZERO)), "actual": str(sums.actual.quantize(ZERO)),
            "committed": str(sums.committed.quantize(ZERO)), "pending": str(sums.pending.quantize(ZERO)),
            "available": str((total_budget - sums.used).quantize(ZERO)),
            "used_pct": None if _percent(sums.used, total_budget) is None else str(_percent(sums.used, total_budget)),
            "projected": None if projected is None else str(projected),
            "projected_pct": None if projected is None or not total_budget else str(_percent(projected, total_budget)),
        },
        "alerts": _alerts(rows, near),
    }  # fmt: skip


# ---- one row opened --------------------------------------------------------------------------------------------------


def _filter(centre: bool) -> str:
    return "u.cost_centre_code = :h" if centre else "u.location_code = :h"


def _commitments(db: Session, holder: str, centre: bool) -> list[dict[str, Any]]:
    """Orders and approved requests that hold this budget, newest first: one row per document."""
    return _rows(
        db,
        f"""
        select coalesce(u.po_no, u.request_no) as doc_no, case when u.part = 'order' then 'Order' else 'Request' end as kind,
               coalesce(max(coalesce(s.trade_name, s.legal_name)), '') as supplier, sum(u.amount) as amount,
               min(coalesce(p.sent_at, p.created_at, q.created_at)) as since
        from budget_use u left join po p on p.no = u.po_no left join supplier s on s.code = p.supplier_code
        left join request q on q.no = u.request_no and u.part = 'request'
        where {_filter(centre)} and (u.part = 'order' or (u.part = 'request' and q.status = 'approved'))
        group by 1, 2 having sum(u.amount) > 0 order by 5 desc nulls last, 1
        """,  # noqa: S608 - a fixed filter
        h=holder,
    )


def _waiting(db: Session, holder: str, centre: bool) -> list[dict[str, Any]]:
    """What waits for a decision against this budget: submitted requests, and budget changes proposed for it."""
    out = _rows(
        db,
        f"""
        select u.request_no as doc_no, 'Requisition' as kind, sum(u.amount) as amount, min(q.submitted_at) as since
        from budget_use u join request q on q.no = u.request_no
        where {_filter(centre)} and u.part = 'request' and q.status = 'submitted'
        group by 1 having sum(u.amount) > 0 order by 4, 1
        """,  # noqa: S608 - a fixed filter
        h=holder,
    )
    key = "cost_centre_code" if centre else "location_code"
    out += _rows(
        db,
        """
        select 'Proposal ' || p.id::text as doc_no, 'Budget change' as kind, (p.payload->>'amount')::numeric as amount,
               p.created_at as since, p.id as proposal_id, p.payload->>'kind' as change
        from proposal p where p.action = :a and p.status = 'pending' and (p.payload->'from'->>:k = :h
            or p.payload->'to'->>:k = :h) order by p.created_at
        """,
        a=budget_periods.ADJUST,
        k=key,
        h=holder,
    )
    return out


def _blocked(db: Session, holder: str, centre: bool, today: date) -> list[dict[str, Any]]:
    """Draft orders held for a person to accept because the budget policy blocks them, charged to this budget; short by
    what the check on the order's final prices says they go over by. A hold is the order's pending
    `po.accept_variance` proposal; the check, not the hold's words, says it is the budget that blocks it."""
    held = _rows(
        db,
        f"""
        select p.no as doc_no, p.taxable as amount,
               (select min(a.at) from audit_event a where a.action = 'po.budget_hold' and a.entity_id = p.no) as since,
               (select string_agg(distinct coalesce(i.name, l.description, l.item_code), ', ')
                  from po_line l left join item i on i.code = l.item_code where l.po_no = p.no) as items
        from po p join proposal q on q.id = p.hold_proposal_id and q.status = 'pending' and q.action = 'po.accept_variance'
        where p.status = 'draft' and exists (select 1 from budget_use u where u.po_no = p.no and {_filter(centre)})
        order by 3, 1
        """,  # noqa: S608 - a fixed filter
        h=holder,
    )
    out = []
    for r in held:
        over = [
            c for c in budget.check_order(db, r["doc_no"], today) if c.check.status == "over" and c.policy == "block"
        ]
        if over:
            r["short_by"] = str(sum((c.check.over_by for c in over), ZERO))
            out.append(r)
    return out


def _old(db: Session, holder: str, centre: bool, today: date) -> list[dict[str, Any]]:
    """Open orders with nothing received yet, sent `OLD_DAYS` days ago or earlier: the commitment may be released."""
    return _rows(
        db,
        f"""
        select p.no as doc_no, coalesce(s.trade_name, s.legal_name) as supplier, p.sent_at, sum(u.amount) as balance,
               (select string_agg(distinct coalesce(i.name, l.description, l.item_code), ', ')
                  from po_line l left join item i on i.code = l.item_code where l.po_no = p.no) as items
        from budget_use u join po p on p.no = u.po_no join supplier s on s.code = p.supplier_code
        where u.part = 'order' and {_filter(centre)} and p.status in ('sent', 'acknowledged')
          and (p.sent_at at time zone 'Asia/Kolkata')::date <= :cut
          and not exists (select 1 from po_line l where l.po_no = p.no and l.received_qty > 0)
        group by p.no, s.trade_name, s.legal_name, p.sent_at having sum(u.amount) > 0 order by p.sent_at, p.no
        """,  # noqa: S608 - a fixed filter
        h=holder,
        cut=today - timedelta(days=OLD_DAYS),
    )


def accounts(db: Session, holder: str, centre: bool, today: date) -> list[dict[str, Any]]:
    """The accounts a budget change can name: the holder's accounts with a budget this year, the biggest first."""
    window = _months(today)
    column = "cost_centre_code" if centre else "location_code"
    return _rows(
        db,
        f"""select b.gl_code as code, g.name, sum(b.amount) as budget from budget b join gl_account g on g.code = b.gl_code
            where b.{column} = :h and b.period between :a and :z group by 1, 2 order by 3 desc, 1""",  # noqa: S608
        h=holder,
        a=window["a"],
        z=window["z"],
    )


def detail(db: Session, holder: str, centre: bool, today: date) -> dict[str, Any] | None:
    page = overview(db, today)
    found = next((r for r in page["rows"] if r["holder"] == holder and r["centre"] == centre), None)
    if found is None:
        return None
    return {
        "row": found,
        "fy": page["fy"],
        "commitments": [_money(r) for r in _commitments(db, holder, centre)],
        "waiting": [_money(r) for r in _waiting(db, holder, centre)],
        "blocked": [_money(r, "short_by") for r in _blocked(db, holder, centre, today)],
        "old": [_money(r, "balance") for r in _old(db, holder, centre, today)],
        "old_days": OLD_DAYS,
        "accounts": [{"code": a["code"], "name": a["name"]} for a in accounts(db, holder, centre, today)],
    }


def _money(row: dict[str, Any], *columns: str) -> dict[str, Any]:
    for key in ("amount", *columns):
        if key in row and row[key] is not None:
            row[key] = str(Decimal(row[key]).quantize(ZERO))
    return row


def request_change(db: Session, user_id: int, body: dict[str, Any], today: date) -> int:
    """Propose a change of a budget (add to it or take off it) for the current month; the proposal is what Finance, or
    another holder of `budget.manage`, decides. The account is the holder's biggest unless one is named."""
    holder, centre = str(body.get("holder") or ""), bool(body.get("centre", True))
    named = [a["code"] for a in accounts(db, holder, centre, today)]
    if not named:
        raise budget_periods.PeriodError("this budget has no account to change")
    gl = str(body.get("gl_code") or named[0])
    if gl not in named:
        raise budget_periods.PeriodError(f"account {gl} has no budget here")
    kind = {"add": "supplement", "take_off": "return"}.get(str(body.get("kind") or "add"))
    if kind is None:
        raise budget_periods.PeriodError("the change is to add to the budget or to take off it")
    payload = {
        "kind": kind, "amount": body.get("amount"), "reason": body.get("reason"), "gl_code": gl,
        "period": today.strftime("%Y-%m"), "cost_centre_code": holder if centre else None,
        "location_code": None if centre else holder,
    }  # fmt: skip
    return budget_periods.propose_adjustment(db, user_id, payload)
