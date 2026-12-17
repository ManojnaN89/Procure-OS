"""The budget check on a request: for each GL account on it, is there enough budget left, both where the line is
charged (its cost centre, else its department's cost centres at its location) and at its location as a whole?

A line with a cost centre is charged to that cost centre. A line without one (a planning request does not know who will
use the goods) is charged to the cost centres of the request's department at its delivery location, and to all the cost
centres there when the department has none. A location may also have its own budget (budget rows with a location and no
cost centre); then every line delivered there, or charged to a cost centre there, is checked against it as well.

The budget counts from the start of the financial year (1 April) to the end of the company's budget period
(`budget_period`: this month, this quarter or the year, decision 12; `window`). What is used of it (FR27,
task 3.7) comes from the view `budget_use`, in three parts: request lines not yet ordered on requests waiting or
approved (at the estimate), open order lines (at the order price, less what is already actual on them) and what is
actual this financial year up to the month (stocked lines when accepted at receipt, the rest when paid, D-10). Open
requests and orders count whenever they were made: at the year end they carry into the new year. The request checked
counts in none of the parts. A check warns at `budget_warn_pct` of the budget used (default 90) and is over above
`budget_block_pct` (default 100); what an over budget does follows `budget_policy` or the budget rows (warn or block).
The check runs at submit, at each approval step, and again when the order is made, on its final prices.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import system_requests
from p2p.formulas.budget import BLOCK_PCT, WARN_PCT, BudgetCheck, budget_applies, check_budget, recheck_needed
from p2p.formulas.fy import BUDGET_BASES, budget_period_label, budget_window
from p2p.formulas.money import format_inr, round_money
from p2p.platform import settings

CENTS = Decimal("0.01")
PARTS = ("request", "order", "spent")
NO_BUDGET = "No budget set for this cost centre."
NOT_BUDGETED = "Stock from the plan: not charged to a cost centre budget."

# the cost centres a line is charged to (aliases: a the line's allocation, l the line, r its request, cc a cost centre)
_CHARGED_TO = """(cc.code = coalesce(a.cost_centre_code, l.cost_centre_code)
    or (coalesce(a.cost_centre_code, l.cost_centre_code) is null and cc.active
    and cc.location_code = coalesce(l.delivery_location, r.ship_to_location)
    and (cc.department_code = r.department_code or not exists (select 1 from cost_centre d where d.active
        and d.location_code = cc.location_code and d.department_code = r.department_code))))"""
# the location a line spends at: its cost centre's, else where it is delivered
_LOCATION_OF = (
    "coalesce((select c.location_code from cost_centre c where c.code = coalesce(a.cost_centre_code, l.cost_centre_code)), "
    "l.delivery_location, r.ship_to_location)"
)
# a row of budget_use charged to one of the cost centres :cc (as _CHARGED_TO, for the row's own line and request)
_USE_CHARGED = """exists (select 1 from cost_centre cc where cc.code = any(:cc) and (cc.code = u.cost_centre_code
    or (u.cost_centre_code is null and cc.active and cc.location_code = u.charge_location
        and (cc.department_code = u.department_code or not exists (select 1 from cost_centre d where d.active
            and d.location_code = cc.location_code and d.department_code = u.department_code)))))"""
# what the other documents use of an account: the three parts, the requests checked left out
_USED = (
    "select u.part, coalesce(sum(u.amount), 0) from budget_use u where u.gl_code = :g "
    "and coalesce(u.request_no, '') <> all(:n) and (u.part <> 'spent' or u.period between :a and :b) and "
)
LEVELS = {
    "cost_centre": "cost centre",
    "department": "department",
    "cost_centres": "all cost centres",
    "location": "location",
}


@dataclass(frozen=True)
class GroupCheck:
    gl_code: str
    cost_centres: tuple[str, ...]
    check: BudgetCheck
    policy: str  # warn or block
    level: str = "cost_centre"  # see LEVELS
    location: str | None = None
    department: str | None = None
    period: str = ""  # the months the budget counts, in words
    window: tuple[str, str, str] = ("", "", "")  # basis, first and last month the check counted (rule 8: kept with it)
    warn_pct: Decimal = WARN_PCT
    parts: tuple[Decimal, Decimal, Decimal] = (Decimal(0), Decimal(0), Decimal(0))  # held by requests, by orders, spent
    allocations: tuple[str, ...] = ()  # the parts of the lines this check covers ("2", "3/1")

    @property
    def holder(self) -> str:
        """Whose budget it is, in words."""
        if self.level == "location":
            return f"location {self.location}"
        if self.level == "department":
            return f"department {self.department} at {self.location}"
        if self.level == "cost_centres":
            return f"cost centres at {self.location}"
        return f"cost centre {', '.join(self.cost_centres)}"

    @property
    def what(self) -> str:
        """Which lines and parts of the request a split line's check covers, in words."""
        out = []
        for a in self.allocations:
            bits = a.split("/")
            line, part = (f"{bits[0]} line {bits[1]}", bits[2]) if len(bits) == 3 else (f"line {bits[0]}", bits[1])
            out.append(f"{line} part {part}")
        return ", ".join(out)

    def as_json(self) -> dict[str, Any]:
        used = self.check.used_pct
        return {
            "gl_code": self.gl_code,
            "cost_centres": list(self.cost_centres),
            "level": self.level,
            "location": self.location,
            "department": self.department,
            "holder": self.holder,
            "period": self.period,
            "period_basis": self.window[0],
            "period_from": self.window[1],
            "period_to": self.window[2],
            "status": self.check.status,
            "budget": None if self.check.budget is None else str(self.check.budget.quantize(CENTS)),
            "held_by_requests": str(self.parts[0].quantize(CENTS)),
            "held_by_orders": str(self.parts[1].quantize(CENTS)),
            "spent": str(self.parts[2].quantize(CENTS)),
            "committed": str(self.check.committed.quantize(CENTS)),
            "requested": str(self.check.requested.quantize(CENTS)),
            "over_by": str(self.check.over_by),
            "used_pct": None if used is None else str(used.quantize(CENTS)),
            "warn_pct": str(self.warn_pct),
            "block_pct": str(self.check.block_pct),
            "policy": self.policy,
            "allocations": list(self.allocations),
            "covers": self.what,
        }


def warn_pct(db: Session) -> Decimal:
    """The one share of a budget, in percent, at which everything warns: a request's check, the Manager's card and the
    Budgets page, the alerts (the setting `budget_warn_pct`, 90 unless the company changed it)."""
    return settings.number(db, "budget_warn_pct", str(WARN_PCT))


def unbudgeted(db: Session, no: str) -> bool:
    """A request for stock from the ERP's MRP or purchase requisitions, or from a reorder point: it is not checked
    against a cost centre budget and counts in none (`formulas.budget.budget_applies`)."""
    return not budget_applies(system_requests.sources(db, no))


def _policy_setting(db: Session) -> str:
    return "block" if settings.value(db, "budget_policy", "warn") == "block" else "warn"


@dataclass(frozen=True)
class Window:
    """The months a budget counts on a day: from 1 April to the end of the company's budget period (decision 12)."""

    basis: str  # month, quarter or year
    first: str  # '2026-04'
    last: str  # '2026-12'
    label: str  # 'FY 2026-27 Q3'

    @property
    def months(self) -> dict[str, str]:
        """The bind values `:a` and `:b` of the queries here."""
        return {"a": self.first, "b": self.last}

    @property
    def kept(self) -> tuple[str, str, str]:
        return (self.basis, self.first, self.last)


def basis(db: Session) -> str:
    """The company's budget period (`budget_period`: month, quarter or year; month unless the company set it)."""
    found = settings.value(db, "budget_period", "month")
    return found if found in BUDGET_BASES else "month"


def window(db: Session, today: date, period: str | None = None) -> Window:
    """The budget window of a day: the company's period, or `period` (month, quarter or year) when a page asks."""
    chosen = period if period in BUDGET_BASES else basis(db)
    first, last = budget_window(today, chosen)
    return Window(chosen, first, last, budget_period_label(today, chosen))


def period_words(db: Session, today: date) -> str:
    """'FY 2026-27 Q3' (or 'FY 2026-27 to Nov 2026'): the months a check made today counts."""
    return window(db, today).label


def _lines(db: Session, requests: Sequence[str], final_prices: bool) -> list[dict[str, Any]]:
    """The requests' lines: value, where each is charged and where it spends.

    A line with allocations gives one row for each part, at that part's cost centre, GL account and amount, so the
    budget is checked against the cost centre that will actually pay. The amounts are the ones `structure` shared
    out (to the paisa), and at the order's prices they are the parts the order itself carries.

    A consolidated order line serves several request lines (`po_line_source`), so the order's price and its allocations
    are found through the source, never through `po_line.request_no` (NULL when a line serves several)."""
    price = (
        "coalesce((select pl.unit_price from po_line_source s join po_line pl on pl.po_no = s.po_no "
        "and pl.line_no = s.po_line_no where s.request_no = l.request_no and s.request_line_no = l.line_no "
        "and s.status <> 'cancelled' and pl.status <> 'cancelled' limit 1), l.est_price, 0)"
        if final_prices
        else "coalesce(l.est_price, 0)"
    )
    carried = (
        # a line the order carries whole keeps its own allocation; one merged with others takes its share by value
        "coalesce((select pla.amount from po_line_allocation pla join po_line pl3 on pl3.po_no = pla.po_no "  # noqa: S608
        "and pl3.line_no = pla.line_no "
        "join po_line_source s3 on s3.po_no = pl3.po_no and s3.po_line_no = pl3.line_no "
        "where s3.request_no = l.request_no and s3.request_line_no = l.line_no and pl3.status <> 'cancelled' "
        "and (select count(*) from po_line_source x where x.po_no = pl3.po_no and x.po_line_no = pl3.line_no "
        "and x.status <> 'cancelled') = 1 and pla.seq = a.seq limit 1), "
        "case when l.est_price > 0 then round(a.amount * "
        f"({price}) / l.est_price, 2) else a.amount end)"
        if final_prices
        else "a.amount"
    )
    sql = (
        f"select coalesce(a.gl_code, l.gl_code) as gl_code, "  # noqa: S608 - fixed fragments only
        f"coalesce(a.cost_centre_code, l.cost_centre_code) as cost_centre_code, r.department_code, "
        f"{_LOCATION_OF} as location, l.request_no, l.line_no, a.seq as allocation_seq, "
        f"case when a.seq is null then l.qty * {price} else {carried} end as value, "
        f"array(select cc.code from cost_centre cc where {_CHARGED_TO} order by cc.code) as scope, "
        "exists (select 1 from cost_centre d where d.active and d.department_code = r.department_code "
        "and d.location_code = coalesce(l.delivery_location, r.ship_to_location)) as department_has_one "
        "from request_line l join request r on r.no = l.request_no "
        "left join pr_line_allocation a on a.request_no = l.request_no and a.line_no = l.line_no "
        "where l.request_no = any(:n) and l.status <> 'cancelled' order by l.request_no, l.line_no, a.seq"
    )
    return [dict(r) for r in db.execute(text(sql), {"n": list(requests)}).mappings()]


def _charge_key(line: dict[str, Any]) -> tuple[str, tuple[str, ...], str, str | None, str | None]:
    level = (
        "cost_centre" if line["cost_centre_code"] else "department" if line["department_has_one"] else "cost_centres"
    )
    return (line["gl_code"], tuple(line["scope"]), level,
            line["department_code"] if level == "department" else None, line["location"])  # fmt: skip


def outside_request(db: Session, no: str, checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Lines or parts that neither a charge budget nor a location budget covered at submission."""
    if unbudgeted(db, no):
        return []
    charged = {
        (c["gl_code"], tuple(c.get("cost_centres", [])), c.get("level"), c.get("department"), c.get("location"))
        for c in checks
        if c.get("budget") is not None and c.get("level") != "location"
    }
    locations = {
        (c["gl_code"], c.get("location"))
        for c in checks
        if c.get("budget") is not None and c.get("level") == "location"
    }
    return [
        {
            "line_no": line["line_no"],
            "part": line["allocation_seq"],
            "amount": str(round_money(line["value"])),
            "reason": f"No budget for GL {line['gl_code']}" if line["gl_code"] else "No GL account",
        }
        for line in _lines(db, [no], False)
        if _charge_key(line) not in charged and (line["gl_code"], line["location"]) not in locations
    ]


def _used(db: Session, where: str, params: dict[str, Any]) -> tuple[Decimal, Decimal, Decimal]:
    """Held by requests, held by orders and spent, for one account and holder."""
    rows = db.execute(text(_USED + where + " group by u.part"), params)  # noqa: S608 - fixed fragments only
    got = {r[0]: Decimal(r[1]) for r in rows}
    return got.get("request", Decimal(0)), got.get("order", Decimal(0)), got.get("spent", Decimal(0))


def check_request(db: Session, request_no: str, today: date, *, final_prices: bool = False) -> list[GroupCheck]:
    """One result per GL account and cost-centre scope on the request, and one per GL account and location that has a
    budget of its own (lines without a GL account cannot be checked and are left out).

    With `final_prices` a line that has been ordered is valued at the order's price instead of the estimate: that is the
    check an order makes on its final amount."""
    return _check(db, [request_no], today, final_prices=final_prices)


def request_display(
    db: Session, request_no: str, status: str, saved: list[dict[str, Any]] | None, today: date
) -> tuple[list[dict[str, Any]], bool]:
    """Price an editable estimate against today's budgets. Keep the actual decision on submitted requests."""
    if status in ("draft", "returned"):
        return _with_names(db, [check.as_json() for check in check_request(db, request_no, today)]), True
    return _with_names(db, saved or []), False


def _with_names(db: Session, checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each check also carries the names of its cost centres, so a screen shows them instead of their codes."""
    codes = {code for check in checks for code in check.get("cost_centres", [])}
    names: dict[str, str] = {}
    if codes:
        found = db.execute(text("select code, name from cost_centre where code = any(:c)"), {"c": list(codes)})
        names = {code: name for code, name in found if name}
    return [
        {**check, "cost_centre_names": [names.get(code) or code for code in check.get("cost_centres", [])]}
        for check in checks
    ]


def _check(db: Session, requests: Sequence[str], today: date, *, final_prices: bool = False) -> list[GroupCheck]:
    """The same check over one request or every request an order serves (a consolidated order serves several)."""
    requests = [no for no in requests if not unbudgeted(db, no)]
    if not requests:
        return []
    span = window(db, today)
    months = span.months
    warn = warn_pct(db)
    block_pct = settings.number(db, "budget_block_pct", str(BLOCK_PCT))
    period = span.label
    common = {"n": list(requests), **months}
    setting_blocks = _policy_setting(db) == "block"
    many = len(requests) > 1

    charged: dict[tuple[str, tuple[str, ...], str, str | None, str | None], Decimal] = {}
    covered: dict[tuple[str, tuple[str, ...], str, str | None, str | None], list[str]] = {}
    at_location: dict[tuple[str, str], Decimal] = {}
    for ln in _lines(db, requests, final_prices):
        if ln["gl_code"] is None:
            continue
        key = _charge_key(ln)
        charged[key] = charged.get(key, Decimal(0)) + Decimal(ln["value"])
        # which line, and which of its parts, this check covers: a split line is reported part by part
        if ln["allocation_seq"] is not None:
            # the same line number can be on two requests an order serves: name the request then
            which = f"{ln['request_no']}/{ln['line_no']}" if many else str(ln["line_no"])
            covered.setdefault(key, []).append(f"{which}/{ln['allocation_seq']}")
        if ln["location"]:
            at_location[(ln["gl_code"], ln["location"])] = at_location.get(
                (ln["gl_code"], ln["location"]), Decimal(0)
            ) + Decimal(ln["value"])

    out: list[GroupCheck] = []
    for (gl, scope, level, department, location), requested in sorted(charged.items(), key=lambda kv: str(kv[0])):
        if not scope:
            out.append(GroupCheck(gl, (), check_budget(None, Decimal(0), requested), "warn", level, location))
            continue
        held = (
            db.execute(
                text(
                    "select sum(amount) as total, bool_or(policy = 'block') as blocks, count(*) as n from budget "
                    "where gl_code = :g and cost_centre_code = any(:cc) and period between :a and :b"
                ),
                {"g": gl, "cc": list(scope), **months},
            )
            .mappings()
            .one()
        )
        parts = _used(db, _USE_CHARGED, {**common, "g": gl, "cc": list(scope)})
        check = check_budget(
            Decimal(held["total"]) if held["n"] else None,
            sum(parts, Decimal(0)),
            requested,
            warn_pct=warn,
            block_pct=block_pct,
        )
        policy = "block" if held["blocks"] or setting_blocks else "warn"
        out.append(
            GroupCheck(
                gl, scope, check, policy, level, location, department, period, span.kept, warn, parts,
                tuple(covered.get((gl, scope, level, department, location), ())),
            )
        )  # fmt: skip

    for (gl, location), requested in sorted(at_location.items()):
        held = (
            db.execute(
                text(
                    "select sum(amount) as total, bool_or(policy = 'block') as blocks, count(*) as n from budget "
                    "where gl_code = :g and location_code = :l and cost_centre_code is null "
                    "and period between :a and :b"
                ),
                {"g": gl, "l": location, **months},
            )
            .mappings()
            .one()
        )
        if not held["n"]:
            continue  # the location has no budget of its own for this account
        parts = _used(db, "u.location_code = :l", {**common, "g": gl, "l": location})
        check = check_budget(
            Decimal(held["total"]),
            sum(parts, Decimal(0)),
            requested,
            warn_pct=warn,
            block_pct=block_pct,
        )
        policy = "block" if held["blocks"] or setting_blocks else "warn"
        out.append(GroupCheck(gl, (), check, policy, "location", location, None, period, span.kept, warn, parts))
    return out


def _order_requests(db: Session, po_no: str) -> list[str]:
    """The requests an order serves (`po_request`; the leading request when a line has no source yet)."""
    requests = [
        str(r[0])
        for r in db.execute(
            text("select request_no from po_request where po_no = :n order by request_no"), {"n": po_no}
        )
    ]
    if not requests:  # an order line with no source yet: the leading request, as before
        lead = db.execute(text("select request_no from po where no = :n"), {"n": po_no}).scalar()
        requests = [str(lead)] if lead else []
    return requests


def order_unbudgeted(db: Session, po_no: str) -> bool:
    """An order every request of which is stock from the plan: it has no budget check, as its requests have none."""
    requests = _order_requests(db, po_no)
    return bool(requests) and all(unbudgeted(db, no) for no in requests)


def check_order(db: Session, po_no: str, today: date) -> list[GroupCheck]:
    """The budget check again, on the order's final prices, over every request the order serves (`po_request`: a
    consolidated order serves several; each request's other lines count at their estimates).

    Only a budget whose commitment the final price raises above what the requests held (their estimates) is checked
    again: the others are returned as they stand, with no new warning (`formulas.budget.recheck_needed`)."""
    requests = _order_requests(db, po_no)
    if not requests:
        return []
    held = {_group(c): c.check.requested for c in _check(db, requests, today)}
    return [
        c if recheck_needed(c.check.requested, held.get(_group(c), Decimal(0))) else _calm(c)
        for c in _check(db, requests, today, final_prices=True)
    ]


def _group(c: GroupCheck) -> tuple[str, tuple[str, ...], str, str | None, str | None]:
    return (c.gl_code, c.cost_centres, c.level, c.department, c.location)


def _calm(c: GroupCheck) -> GroupCheck:
    """The check as it stands, but with no warning: the order does not raise what this budget holds."""
    if c.check.status not in ("warn", "over"):
        return c
    return replace(c, check=replace(c.check, status="ok"))


BILL_HELD = ("awaiting_approval", "approved", "part_paid")  # a bill counts in budget_use in these states


def check_invoice(db: Session, invoice_no: str, today: date) -> list[GroupCheck]:
    """The budget check for a bill without an order (block 10, 10.4): one result per GL and cost centre on it, and one
    per GL and location that has a budget of its own, at the line's taxable value.

    The bill checked counts in none of the parts: while it is still waiting for authorisation it is not in `budget_use`,
    and once it is, its own value is taken out of what the other documents use. A bill is never refused for budget alone
    by this function; the caller asks the last decider for a reason when the policy blocks."""
    inv = db.execute(text("select kind, status from invoice where no = :n"), {"n": invoice_no}).first()
    if inv is None or inv[0] != "non_po":
        return []
    in_view = inv[1] in BILL_HELD
    span = window(db, today)
    months = span.months
    warn = warn_pct(db)
    block_pct = settings.number(db, "budget_block_pct", str(BLOCK_PCT))
    period = span.label
    setting_blocks = _policy_setting(db) == "block"
    own = {
        (r[0], r[1]): (Decimal(r[2]), r[3])
        for r in db.execute(
            text(
                "select gl_code, cost_centre_code, sum(taxable), min(location_code) from invoice_line "
                "where invoice_no = :n and gl_code is not null group by 1, 2"
            ),
            {"n": invoice_no},
        )
    }
    out: list[GroupCheck] = []
    for (gl, cc), (amount, location) in sorted(own.items()):
        held_rows = (
            db.execute(
                text(
                    "select sum(amount) as total, bool_or(policy = 'block') as blocks, count(*) as n from budget "
                    "where gl_code = :g and cost_centre_code = :cc and period between :a and :b"
                ),
                {"g": gl, "cc": cc, **months},
            )
            .mappings()
            .one()
        )
        parts = _used(db, _USE_CHARGED, {"n": [invoice_no], "g": gl, "cc": [cc], **months})
        if in_view:
            parts = (parts[0], max(parts[1] - amount, Decimal(0)), parts[2])
        check = check_budget(
            Decimal(held_rows["total"]) if held_rows["n"] else None,
            sum(parts, Decimal(0)),
            amount,
            warn_pct=warn,
            block_pct=block_pct,
        )
        policy = "block" if held_rows["blocks"] or setting_blocks else "warn"
        out.append(GroupCheck(gl, (cc,), check, policy, "cost_centre", location, None, period, span.kept, warn, parts))
    for (gl, _cc), (amount, location) in sorted(own.items()):
        if not location:
            continue
        held_loc = (
            db.execute(
                text(
                    "select sum(amount) as total, bool_or(policy = 'block') as blocks, count(*) as n from budget "
                    "where gl_code = :g and location_code = :l and cost_centre_code is null "
                    "and period between :a and :b"
                ),
                {"g": gl, "l": location, **months},
            )
            .mappings()
            .one()
        )
        if not held_loc["n"]:
            continue
        parts = _used(db, "u.location_code = :l", {"n": [invoice_no], "g": gl, "l": location, **months})
        if in_view:
            parts = (parts[0], max(parts[1] - amount, Decimal(0)), parts[2])
        check = check_budget(
            Decimal(held_loc["total"]),
            sum(parts, Decimal(0)),
            amount,
            warn_pct=warn,
            block_pct=block_pct,
        )
        policy = "block" if held_loc["blocks"] or setting_blocks else "warn"
        out.append(GroupCheck(gl, (), check, policy, "location", location, None, period, span.kept, warn, parts))
    return out


def blocked(checks: list[GroupCheck]) -> bool:
    """Over a budget whose policy blocks."""
    return any(c.check.status == "over" and c.policy == "block" for c in checks)


def request_note(db: Session, no: str, checks: list[GroupCheck]) -> str:
    """`summary` of a request's checks; a request for stock from the plan says it is not budgeted."""
    return NOT_BUDGETED if unbudgeted(db, no) else summary(checks)


def summary(checks: list[GroupCheck]) -> str:
    """One plain sentence for the decision reason: which budget (whose, which account, which months) was hit."""
    if not checks or all(c.check.status == "unchecked" for c in checks):
        return NO_BUDGET
    over = [c for c in checks if c.check.status == "over"]
    if over:
        parts = "; ".join(f"GL {c.gl_code} by {format_inr(c.check.over_by)} ({c.holder}, {c.period})" for c in over)
        return f"Over budget: {parts}."
    near = [c for c in checks if c.check.status == "warn"]
    if near:
        parts = "; ".join(
            f"GL {c.gl_code} {c.check.used_pct or 0:.2f}% used ({c.holder}, {c.period}"
            + (f", {c.what}" if c.allocations else "")
            + ")"
            for c in near
        )
        return f"Within budget, but nearly used up: {parts}."
    return "Within budget."


def _money(value: Decimal) -> str:
    return str(value.quantize(Decimal("0.01")))


def variance(db: Session, today: date) -> dict[str, Any]:
    """Budget against what is used, from the start of the financial year to the end of the budget period (`window`).

    One row per cost centre and GL account that has a budget: the budget for those months, what requests and orders
    still hold, what was spent (actuals of the year so far) and what is left. Requests and orders with no cost centre are
    held against all the cost centres of their location, so they are listed apart rather than guessed onto one. Location
    budgets get their own rows, with everything delivered or charged there."""
    span = window(db, today)
    first, last = span.first, span.last
    months = span.months

    def used_by(column: str) -> dict[tuple[str, str], dict[str, Decimal]]:
        out: dict[tuple[str, str], dict[str, Decimal]] = {}
        sql = (
            f"select u.{column}, u.gl_code, u.part, sum(u.amount) from budget_use u where u.{column} is not null "  # noqa: S608 - a fixed column name
            "and (u.part <> 'spent' or u.period between :a and :b) group by 1, 2, 3"
        )
        for holder, gl, part, amount in db.execute(text(sql), months):
            out.setdefault((holder, gl), {})[part] = Decimal(amount)
        return out

    by_cc, by_location = used_by("cost_centre_code"), used_by("location_code")
    warn = warn_pct(db)

    def row(budget_: Decimal, used: dict[str, Decimal]) -> dict[str, Any]:
        req, order, spent = (used.get(p, Decimal(0)) for p in PARTS)
        held = req + order + spent
        return {
            "budget": _money(budget_),
            "held_by_requests": _money(req),
            "held_by_orders": _money(order),
            "spent": _money(spent),
            "committed": _money(req + order),
            "left": _money(budget_ - held),
            "over": held > budget_,
            "near": held <= budget_ and budget_ > 0 and held * 100 >= budget_ * warn,
        }

    rows: list[dict[str, Any]] = []
    for cc, gl, name, amount, blocks in db.execute(
        text(
            "select b.cost_centre_code, b.gl_code, c.name, sum(b.amount), bool_or(b.policy = 'block') from budget b "
            "left join cost_centre c on c.code = b.cost_centre_code where b.period between :a and :b "
            "and b.cost_centre_code is not null group by 1, 2, 3 order by 1, 2"
        ),
        months,
    ):
        rows.append(
            {
                "cost_centre": cc,
                "cost_centre_name": name,
                "gl_code": gl,
                **row(Decimal(amount), by_cc.get((cc, gl), {})),
                "policy": "block" if blocks else "warn",
            }
        )
    locations: list[dict[str, Any]] = []
    for loc, gl, amount, blocks in db.execute(
        text(
            "select b.location_code, b.gl_code, sum(b.amount), bool_or(b.policy = 'block') from budget b "
            "where b.period between :a and :b and b.cost_centre_code is null and b.location_code is not null "
            "group by 1, 2 order by 1, 2"
        ),
        months,
    ):
        locations.append(
            {
                "location": loc,
                "gl_code": gl,
                **row(Decimal(amount), by_location.get((loc, gl), {})),
                "policy": "block" if blocks else "warn",
            }
        )
    unassigned = [
        {"gl_code": r[0], "location": r[1], "committed": _money(Decimal(r[2]))}
        for r in db.execute(
            text(
                "select u.gl_code, u.charge_location, sum(u.amount) from budget_use u where u.cost_centre_code is null "
                "and u.part <> 'spent' group by 1, 2 having sum(u.amount) <> 0 order by 1, 2"
            )
        )
    ]
    return {
        "from": first,
        "to": last,
        "period": span.label,
        "basis": span.basis,
        "rows": rows,
        "locations": locations,
        "unassigned": unassigned,
    }
