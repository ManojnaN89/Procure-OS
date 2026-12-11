""" "Coming up" beside a dashboard's work list (owner, 11 Dec, the strict rule): only future things that will come to this
person. What is already with them is in "Needs you now" (a record there is left out here) and other people's work is
never shown. The window is after today, up to 7 working days. Read only; each row is {date, what, record, href}.

Each kind of row comes to a person by a rule that names them, never by a guess:
- quotes closing on a quotation request: to its buyer (`rfq.buyer`), who then selects the supplier;
- quotes closing on a period RFQ: to the person the `po` band names for its award at the RFQ's estimate (the buyer
  never decides their own award), the way `award_approval.approver_for` will name them;
- the end of the budget period (the quarter) when it falls in the window: to whoever manages budgets (`budget.manage`);
- invoices falling due for payment: to whoever proposes payment runs (`payment.propose`);
- deliveries promised on open orders: to whoever receives goods (`grn.create`).
An award that only reaches the Manager for too few quotes or a failed must-have cannot be known before the quotes are in,
so it is not shown here.
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from p2p.approvals.rules import ApprovalRuleError
from p2p.approvals.workflow import org_code_of
from p2p.formulas.boards import DELIVERY_LINE_STATES, DELIVERY_ORDER_STATES
from p2p.formulas.fy import budget_period_label, quarter_end
from p2p.platform.boards.common import Env
from p2p.platform.rows import rows as _rows

WORKING_DAYS = 7
SHOWN = 8


def window(env: Env) -> tuple[date, date]:
    """The first and the last day of "Coming up": tomorrow to the 7th working day after today."""
    return env.today + timedelta(days=1), env.calendar.add_working_days(env.today, WORKING_DAYS)


def _row(when: date, what: str, record: str, href: str) -> dict[str, str]:
    return {"date": when.isoformat(), "what": what, "record": record, "href": href}


def _rfqs(env: Env, me: str | None, start: date, end: date, *, awards: bool) -> list[dict[str, str]]:
    """Quotation requests closing in the window: the buyer's own, which they then select (`awards` False), or the period
    awards the `po` band will name this person for (`awards` True)."""
    from p2p.sourcing import award_approval  # noqa: PLC0415 - sourcing builds on the platform

    out = []
    for r in _rows(
        env.db,
        "select f.no, f.due_date, f.kind, f.buyer, (select coalesce(sum(l.qty * coalesce(rl.est_price, i.standard_price, "
        "0)), 0) from rfq_line l left join request_line rl on rl.request_no = l.request_no "
        "and rl.line_no = l.request_line_no left join item i on i.code = l.item_code where l.rfq_no = f.no) as estimate "
        "from rfq f where f.status = 'sent' and f.due_date between :a and :z order by f.due_date, f.no",
        a=start,
        z=end,
    ):
        if awards:
            if r["kind"] != "period":
                continue
            try:
                _, step = award_approval.approver_for(env.db, Decimal(r["estimate"]), env.today, r["buyer"])
            except ApprovalRuleError:
                continue
            if not me or me not in {step.approver, step.delegate}:
                continue
            what = f"Quotes close on {r['no']}; its award comes to you"
        elif me and r["buyer"] == me:
            what = f"Quotes close on {r['no']}; select the supplier"
        else:
            continue
        out.append(_row(r["due_date"], what, str(r["no"]), f"#/rfqs/{r['no']}"))
    return out


def _budget_end(env: Env, start: date, end: date) -> list[dict[str, str]]:
    """The last day of the quarter, the budget period the owner names ('FY 2026-27 Q3')."""
    last = quarter_end(env.today)
    if not start <= last <= end:
        return []
    label = budget_period_label(last)
    return [_row(last, f"The budget period {label} ends", label, "#/budgets")]


def _dues(env: Env, start: date, end: date) -> list[dict[str, str]]:
    return [
        _row(r["pay_by"], f"Due for payment · {r['supplier']}", str(r["no"]), f"#/invoices/{r['no']}")
        for r in _rows(
            env.db,
            "select i.no, coalesce(i.pay_by, i.due_date) as pay_by, coalesce(nullif(s.trade_name, ''), s.legal_name) "
            "as supplier from invoice i join supplier s on s.code = i.supplier_code where i.type = 'invoice' "
            "and i.status = 'approved' and i.payment_block = 'none' and i.booked_at is not null and i.in_run is null "
            "and coalesce(i.pay_by, i.due_date) between :a and :z order by 2, 1",
            a=start,
            z=end,
        )
    ]


def _deliveries(env: Env, start: date, end: date) -> list[dict[str, str]]:
    return [
        _row(r["due"], f"Delivery due · {r['supplier']}", str(r["no"]), f"#/purchase-orders/{r['no']}")
        for r in _rows(
            env.db,
            "select p.no, min(coalesce(l.promised_date, l.need_by)) as due, "
            "coalesce(nullif(s.trade_name, ''), s.legal_name) as supplier from po p "
            "join po_line l on l.po_no = p.no join supplier s on s.code = p.supplier_code "
            "where p.status = any(:os) and l.status = any(:ls) and l.received_qty < l.qty "
            "and coalesce(l.promised_date, l.need_by) between :a and :z group by p.no, 3 order by 2, 1",
            a=start,
            z=end,
            os=list(DELIVERY_ORDER_STATES),  # the open deliveries, as the supply card counts them
            ls=list(DELIVERY_LINE_STATES),
        )
    ]


def coming_up(env: Env, board: str, queue: list[dict[str, Any]]) -> list[dict[str, str]]:
    """What will come to this person in the next 7 working days, soonest first, at most 8 rows; a record already in
    their queue is left out (a thing appears in one list only). Each board shows its own kinds only, so a permission a
    role also holds (Finance may receive goods in a small company) never brings another person's work in."""
    start, end = window(env)
    me = org_code_of(env.db, env.uid)
    found: list[dict[str, str]] = []
    if board == "buyer" and env.can("rfq.create"):
        found += _rfqs(env, me, start, end, awards=False)
    if board == "manager" and env.can("po.approve"):
        found += _rfqs(env, me, start, end, awards=True)
    if board == "manager" and env.can("budget.manage"):
        found += _budget_end(env, start, end)
    if board == "finance" and env.can("payment.propose"):
        found += _dues(env, start, end)
    if board == "operations" and env.can("grn.create"):
        found += _deliveries(env, start, end)
    taken = {str(r.get("record") or "") for r in queue} - {""}
    return sorted((r for r in found if r["record"] not in taken), key=lambda r: (r["date"], r["record"]))[:SHOWN]
