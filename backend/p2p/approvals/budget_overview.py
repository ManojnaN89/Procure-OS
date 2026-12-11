"""The Budgets page of the Purchase Manager: one row per cost centre (and per plant that has a budget of its own).

Read only. The figures come from the same place as the check on a request (`budget` and the view `budget_use`, see
`budget.py`), over the same months (`budget.window`: 1 April to the end of the company's budget period, decision 12), so
the page, the Dashboard card and the check never disagree. A page may also ask for the whole year.

Columns that add up (owner, 12 Dec): Waiting approval + On order + Spent + Left = Budget, each in paise:

- Budget: the budget rows of the window, every account added.
- Waiting approval: requests waiting for an approval, at their estimates.
- On order: open order lines at the order price (less what is already actual on them), approved requests not yet ordered
  at their estimates, and bills without an order once they wait for authorisation.
- Spent: what is actual in the window (stocked lines when accepted at receipt, the rest when paid).
- Left: Budget less the other three. Used is the three as a share of the budget.

A row opens on the window by month and the documents that used the budget, whose amounts add up to the row's columns.
A change of budget is never made here: "request change" proposes an adjustment (`budget_periods.propose_adjustment`),
which a holder of `budget.manage` other than the proposer decides.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy.orm import Session

from p2p.approvals import budget, budget_periods
from p2p.formulas import boards as tones
from p2p.formulas import budget as rules
from p2p.formulas.fy import financial_year
from p2p.platform import routing
from p2p.platform.rows import rows as _rows

ZERO = Decimal("0.00")
PAISE = Decimal("0.01")
PCT = Decimal("0.1")
OLD_DAYS = 90  # an open order with nothing received for this many days is an old commitment
PARTS = ("waiting", "on_order", "spent")


def paise(value: Decimal) -> Decimal:
    return Decimal(value).quantize(PAISE, rounding=ROUND_HALF_UP)


@dataclass
class Use:
    actual: Decimal = ZERO  # spent in the window
    ordered: Decimal = ZERO  # open order lines and bills without an order
    approved: Decimal = ZERO  # approved requests not yet ordered
    pending: Decimal = ZERO  # requests waiting for an approval

    @property
    def committed(self) -> Decimal:
        return self.ordered + self.approved

    @property
    def used(self) -> Decimal:
        return self.actual + self.committed + self.pending


def usage(db: Session, today: date, *, period: str | None = None) -> dict[tuple[bool, str], Use]:
    """What each cost centre (True) and each place (False) has used in the budget window, in the four parts."""
    window = budget.window(db, today, period).months
    out: dict[tuple[bool, str], Use] = {}
    for centre, column in ((True, "cost_centre_code"), (False, "location_code")):
        for r in _rows(
            db,
            f"""select u.{column} as holder,
                   coalesce(sum(u.amount) filter (where u.part = 'spent' and u.period between :a and :b), 0) as actual,
                   coalesce(sum(u.amount) filter (where u.part = 'order'), 0) as ordered,
                   coalesce(sum(u.amount) filter (where u.part = 'request' and q.status = 'approved'), 0) as approved,
                   coalesce(sum(u.amount) filter (where u.part = 'request' and q.status = 'submitted'), 0) as pending
                from budget_use u left join request q on q.no = u.request_no and u.part = 'request'
                where u.{column} is not null group by 1""",  # noqa: S608 - a fixed column name
            **window,
        ):
            out[(centre, str(r["holder"]))] = Use(
                Decimal(r["actual"]), Decimal(r["ordered"]), Decimal(r["approved"]), Decimal(r["pending"])
            )
    return out


def _planned(db: Session, today: date, *, period: str | None = None) -> list[dict[str, Any]]:
    return _rows(
        db,
        """
        select coalesce(b.cost_centre_code, b.location_code) as holder, b.cost_centre_code is not null as centre,
               coalesce(c.name, l.name) as name, coalesce(c.location_code, b.location_code) as plant_code,
               sum(b.amount) as budget
        from budget b left join cost_centre c on c.code = b.cost_centre_code
        left join location l on l.code = b.location_code
        where b.period between :a and :b and (b.cost_centre_code is not null or b.location_code is not null)
        group by 1, 2, 3, 4 order by 2 desc, 3
        """,
        **budget.window(db, today, period).months,
    )


def _percent(value: Decimal, budget_: Decimal) -> Decimal | None:
    return (value * 100 / budget_).quantize(PCT, rounding=ROUND_HALF_UP) if budget_ > 0 else None


def figures(amount: Decimal, use: Use, near: Decimal) -> dict[str, Any]:
    """The columns of one row, in paise: the three parts quantized first and Left what remains, so they add up."""
    total = paise(amount)
    waiting, on_order, spent = paise(use.pending), paise(use.committed), paise(use.actual)
    return _shown(total, waiting, on_order, spent, near)


def _shown(total: Decimal, waiting: Decimal, on_order: Decimal, spent: Decimal, near: Decimal) -> dict[str, Any]:
    used = waiting + on_order + spent
    pct = _percent(used, total)
    return {
        "budget": str(total), "waiting": str(waiting), "on_order": str(on_order), "spent": str(spent),
        "left": str(total - used), "used_pct": None if pct is None else str(pct),
        "status": rules.budget_status(used, total, near_pct=near), "tone": tones.budget_tone(used, total, near),
    }  # fmt: skip


def _row(plan: dict[str, Any], use: Use, plants: dict[str, str], near: Decimal) -> dict[str, Any]:
    return {
        "holder": plan["holder"],
        "centre": bool(plan["centre"]),
        "name": plan["name"] if plan["centre"] else plants.get(str(plan["plant_code"]), plan["plant_code"]),
        "plant_code": plan["plant_code"],
        "plant": plants.get(str(plan["plant_code"]), plan["plant_code"]),
        **figures(Decimal(plan["budget"]), use, near),
        "change_href": None,
    }


def total_of(rows: Iterable[dict[str, Any]], near: Decimal) -> dict[str, Any]:
    """The sum of rows already in paise, each column under its own; Left again what remains."""
    sums = {key: Decimal(0) for key in ("budget", *PARTS)}
    for r in rows:
        for key in sums:
            sums[key] += Decimal(r[key])
    shown = _shown(sums["budget"], sums["waiting"], sums["on_order"], sums["spent"], near)
    return {k: shown[k] for k in ("budget", *PARTS, "left", "used_pct", "tone")}


def _plants(db: Session) -> dict[str, str]:
    return {str(r["code"]): str(r["name"]) for r in _rows(db, "select code, name from location")}


def changes_waiting(db: Session, viewer: routing.TenantContext | None) -> dict[tuple[bool, str], str]:
    """The budgets a budget change waits on this viewer for, with its decision page: from the viewer's own approvals
    inbox, so the Review button follows whoever the change is routed to (and segregation)."""
    if viewer is None:
        return {}
    from p2p.platform import approval_inbox  # noqa: PLC0415 - the inbox builds on the workspace, which builds on this

    hrefs = {
        int(r["proposal_id"]): str(r["href"])
        for r in approval_inbox.entries(db, viewer)
        if r["type"] == approval_inbox.BUDGET_CHANGE and r.get("proposal_id") is not None
    }
    if not hrefs:
        return {}
    out: dict[tuple[bool, str], str] = {}
    for r in _rows(
        db,
        "select p.id, side.value->>'cost_centre_code' as cc, side.value->>'location_code' as loc from proposal p, "
        "jsonb_each(p.payload) side where p.id = any(:i) and side.key in ('from', 'to') "
        "and jsonb_typeof(side.value) = 'object' order by p.id",
        i=list(hrefs),
    ):
        key = (True, str(r["cc"])) if r["cc"] else (False, str(r["loc"]))
        out.setdefault(key, hrefs[int(r["id"])])
    return out


def periods(db: Session, today: date) -> list[dict[str, str]]:
    """What the Period picker offers: the company's own period (the one the check counts) and the whole year."""
    own = budget.basis(db)
    keys = [own] if own == "year" else [own, "year"]
    return [{"key": k, "label": budget.window(db, today, k).label} for k in keys]


def overview(
    db: Session, today: date, period: str | None = None, viewer: routing.TenantContext | None = None
) -> dict[str, Any]:
    """The table: rows of cost centres and of plants, the total of each kind (never both together: a plant budget holds
    the same money as its cost centres) and, per plant, the total of its cost centres."""
    span = budget.window(db, today, period)
    near = budget.warn_pct(db)
    asked = {"period": period} if period else {}  # none: the company's period, which both read for themselves
    plants, used = _plants(db), usage(db, today, **asked)
    waiting_for = changes_waiting(db, viewer)
    rows = [
        _row(p, used.get((bool(p["centre"]), str(p["holder"])), Use()), plants, near)
        for p in _planned(db, today, **asked)
    ]
    for r in rows:
        r["change_href"] = waiting_for.get((r["centre"], str(r["holder"])))
    centres = [r for r in rows if r["centre"]]
    by_plant: dict[str, list[dict[str, Any]]] = {}
    for r in centres:
        by_plant.setdefault(str(r["plant_code"]), []).append(r)
    plant_rows = [r for r in rows if not r["centre"]]
    return {
        "fy": financial_year(today),
        "basis": budget.basis(db),
        "period": span.basis,
        "label": span.label,
        "from": span.first,
        "to": span.last,
        "periods": periods(db, today),
        "near_pct": str(near),
        "rows": rows,
        "total": total_of(centres, near),
        "plant_total": total_of(plant_rows, near) if plant_rows else None,
        "plant_totals": {code: total_of(group, near) for code, group in by_plant.items()},
    }


# ---- one row opened --------------------------------------------------------------------------------------------------


def _filter(centre: bool) -> str:
    return "u.cost_centre_code = :h" if centre else "u.location_code = :h"


def spread(amounts: list[Decimal]) -> list[Decimal]:
    """Amounts in paise that add up to the paise of their sum: each is the rounded running total less the one before."""
    out, before, running = [], ZERO, Decimal(0)
    for amount in amounts:
        running += amount
        upto = paise(running)
        out.append(upto - before)
        before = upto
    return out


def months(db: Session, holder: str, centre: bool, span: budget.Window) -> list[dict[str, Any]]:
    """Each month of the window: its budget and what was spent in it (they add up to the row's Budget and Spent)."""
    column = "cost_centre_code" if centre else "location_code"
    planned = {
        str(r["period"]): Decimal(r["amount"])
        for r in _rows(
            db,
            f"select period, sum(amount) as amount from budget where {column} = :h "  # noqa: S608 - a fixed column
            + ("" if centre else "and cost_centre_code is null ")
            + "and period between :a and :b group by 1",
            h=holder,
            **span.months,
        )
    }
    spent = {
        str(r["period"]): Decimal(r["amount"])
        for r in _rows(
            db,
            f"select u.period, sum(u.amount) as amount from budget_use u where {_filter(centre)} "  # noqa: S608
            "and u.part = 'spent' and u.period between :a and :b group by 1",
            h=holder,
            **span.months,
        )
    }
    locked = set(budget_periods.locks(db))
    keys = [p for p in rules.fy_periods(rules.fy_of(span.first)) if span.first <= p <= span.last]
    budgets = spread([planned.get(p, Decimal(0)) for p in keys])
    spends = spread([spent.get(p, Decimal(0)) for p in keys])
    return [
        {"period": p, "label": budget_periods.month_words(p), "budget": str(b), "spent": str(s), "locked": p in locked}
        for p, b, s in zip(keys, budgets, spends, strict=True)
    ]


# the document behind a row of budget_use, the column it is counted in, and what it is in words
_DOCUMENTS = """
select case when u.part = 'request' then u.request_no
            when u.part = 'order' then coalesce(u.po_no, u.invoice_no)
            else coalesce(u.invoice_no, u.gr_no, u.po_no, u.request_no) end as doc_no,
       case when u.part = 'request' and q.status = 'submitted' then 'waiting'
            when u.part = 'spent' then 'spent' else 'on_order' end as part,
       case when u.part = 'request' then 'request'
            when u.part = 'order' and u.po_no is not null then 'order'
            when u.part = 'order' then 'bill'
            when u.invoice_no is not null then 'paid'
            else 'received' end as kind,
       min(u.po_no) as po_no, sum(u.amount) as amount
from budget_use u left join request q on q.no = u.request_no and u.part = 'request'
where {holder} and (u.part <> 'spent' or u.period between :a and :b)
group by 1, 2, 3 having sum(u.amount) <> 0
"""
KIND_WORDS = {
    "request": "Requisition",
    "order": "Purchase order",
    "bill": "Bill without an order",
    "paid": "Invoice paid",
    "received": "Goods received",
}
HREFS = {"request": "#/requisitions/", "order": "#/purchase-orders/", "bill": "#/invoices/", "paid": "#/invoices/",
         "received": "#/receiving/"}  # fmt: skip


def documents(db: Session, holder: str, centre: bool, span: budget.Window) -> list[dict[str, Any]]:
    """Every document that used this budget in the window: requests (PR), orders (PO), bills and invoices (PI), receipts,
    each in the column it counts in, adding up to the row's figures; then the budget changes (approved ones are in the
    Budget, waiting ones count nowhere until decided)."""
    out = []
    for r in _rows(db, _DOCUMENTS.format(holder=_filter(centre)), h=holder, **span.months):
        what = KIND_WORDS[r["kind"]]
        if r["kind"] == "request":
            what += " · waiting approval" if r["part"] == "waiting" else " · approved, not ordered"
        out.append({
            "doc_no": r["doc_no"], "kind": r["kind"], "what": what, "part": r["part"], "po_no": r["po_no"],
            "amount": str(paise(Decimal(r["amount"]))), "href": HREFS[r["kind"]] + str(r["doc_no"]),
        })  # fmt: skip
    order = {"waiting": 0, "on_order": 1, "spent": 2}
    out.sort(key=lambda d: (order[d["part"]], d["doc_no"]))
    return out + _changes(db, holder, centre, span)


def change_no(proposal_id: int, number: str | None = None) -> str:
    """A budget change by its BC number; one made before the series existed keeps its proposal number."""
    return number or f"Proposal {proposal_id}"


def number_of(db: Session, proposal_id: int) -> str | None:
    found = _rows(db, "select payload->>'number' as n from proposal where id = :i", i=proposal_id)
    return found[0]["n"] if found else None


def plant_used_after(db: Session, location: str | None, amount: Decimal, today: date) -> Decimal | None:
    """How much of a plant's budget would be used once a top-up of `amount` is taken from it (its own budget row, else
    its cost centres together), in percent, not rounded (the limit compares it exactly); None when the plant or its
    budget is not known."""
    if not location:
        return None
    page = overview(db, today)
    row = next((r for r in page["rows"] if not r["centre"] and r["holder"] == location), None)
    figures_ = row or page["plant_totals"].get(location)
    if not figures_:
        return None
    budget_ = Decimal(str(figures_["budget"]))
    used = sum((Decimal(str(figures_[k])) for k in PARTS), Decimal(0))
    return (used + amount) * 100 / budget_ if budget_ > 0 else None


def _changes(db: Session, holder: str, centre: bool, span: budget.Window) -> list[dict[str, Any]]:
    """Budget changes of this budget: approved ones whose rows fall in the window, then the ones waiting for a decision."""
    column = "cost_centre_code" if centre else "location_code"
    done = _rows(
        db,
        f"select proposal_id, sum(amount) as amount from budget where kind = 'adjustment' and {column} = :h "  # noqa: S608
        + ("" if centre else "and cost_centre_code is null ")
        + "and proposal_id is not null and period between :a and :b group by 1 order by 1",
        h=holder,
        **span.months,
    )
    out = [
        {"doc_no": change_no(int(r["proposal_id"]), number_of(db, int(r["proposal_id"]))), "kind": "budget_change", "part": "budget",
         "what": "Budget change · " + ("added" if Decimal(r["amount"]) > 0 else "taken off"),
         "amount": str(paise(Decimal(r["amount"]))), "href": None}
        for r in done
    ]  # fmt: skip
    key = "cost_centre_code" if centre else "location_code"
    for r in _rows(
        db,
        """
        select p.id, p.payload->>'kind' as change, (p.payload->>'amount')::numeric as amount,
               p.payload->'to'->>:k = :h as receives
        from proposal p where p.action = :a and p.status = 'pending'
          and (p.payload->'from'->>:k = :h or p.payload->'to'->>:k = :h) order by p.id
        """,
        a=budget_periods.ADJUST,
        k=key,
        h=holder,
    ):
        adds = r["change"] == "supplement" or (r["change"] == "transfer" and r["receives"])
        amount = paise(Decimal(r["amount"]))
        out.append({
            "doc_no": change_no(int(r["id"]), number_of(db, int(r["id"]))), "kind": "budget_change", "part": "pending",
            "what": "Budget change · waiting for a decision", "amount": str(amount if adds else -amount),
            "href": f"#/decision/budget_change/{r['id']}",
        })  # fmt: skip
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
    column = "cost_centre_code" if centre else "location_code"
    return _rows(
        db,
        f"""select b.gl_code as code, g.name, sum(b.amount) as budget from budget b join gl_account g on g.code = b.gl_code
            where b.{column} = :h and b.period between :a and :b group by 1, 2 order by 3 desc, 1""",  # noqa: S608
        h=holder,
        **budget.window(db, today, "year").months,
    )


def detail(
    db: Session,
    holder: str,
    centre: bool,
    today: date,
    period: str | None = None,
    viewer: routing.TenantContext | None = None,
) -> dict[str, Any] | None:
    page = overview(db, today, period, viewer)
    found = next((r for r in page["rows"] if r["holder"] == holder and r["centre"] == centre), None)
    if found is None:
        return None
    span = budget.window(db, today, page["period"])
    return {
        "row": found,
        "fy": page["fy"],
        "label": page["label"],
        "from": page["from"],
        "to": page["to"],
        "months": months(db, holder, centre, span),
        "documents": documents(db, holder, centre, span),
        "blocked": [_money(r, "short_by") for r in _blocked(db, holder, centre, today)],
        "old": [_money(r, "balance") for r in _old(db, holder, centre, today)],
        "old_days": OLD_DAYS,
        "accounts": [{"code": a["code"], "name": a["name"]} for a in accounts(db, holder, centre, today)],
    }


def _money(row: dict[str, Any], *columns: str) -> dict[str, Any]:
    for key in ("amount", *columns):
        if key in row and row[key] is not None:
            row[key] = str(paise(Decimal(row[key])))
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
