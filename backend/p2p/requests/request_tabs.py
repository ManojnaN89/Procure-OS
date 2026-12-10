"""The Sourcing tab and the Approval & budget tab of the purchase requisition page. Read only, from existing tables.

The sourcing map joins, for each request line, the RFQ it went to, the purchase orders made for it (a line split between
suppliers has one order each, and a combined order carries only this line's part), what has come in against them and
where the supplier's invoices on each order stand (Invoiced, Part paid, Paid).
The approval payload says who decided and when, or that the system did and the reason stored, and the budget the
decision was made against (as stored when the request was decided; today's figures while it is still a draft)."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from p2p.approvals import rules as approval_rules
from p2p.formulas.budget import left_after
from p2p.formulas.money import format_qty, round_money
from p2p.invoices.doc_tree import invoice_words
from p2p.orders import line_view
from p2p.platform.rows import rows

ZERO = Decimal(0)

# the order lines made for this request: its own, and the part of a combined order line that belongs to it
_ORDERS = """
    select pl.request_line_no as line_no, pl.po_no, pl.line_no as po_line_no, pl.qty, pl.received_qty,
           pl.qty as line_qty, coalesce(pl.uom, '') as uom, p.status, coalesce(s.trade_name, s.legal_name, p.supplier_code) as supplier
    from po_line pl join po p on p.no = pl.po_no left join supplier s on s.code = p.supplier_code
    where pl.request_no = :n and pl.status <> 'cancelled' and p.status not in ('cancelled', 'rejected')
      and not exists (select 1 from po_line_source x where x.po_no = pl.po_no and x.po_line_no = pl.line_no
                      and x.request_no = pl.request_no and x.request_line_no = pl.request_line_no)
    union all
    select x.request_line_no, x.po_no, x.po_line_no, x.qty, x.received_qty, pl.qty, coalesce(pl.uom, ''), p.status,
           coalesce(s.trade_name, s.legal_name, p.supplier_code)
    from po_line_source x join po_line pl on pl.po_no = x.po_no and pl.line_no = x.po_line_no
    join po p on p.no = x.po_no left join supplier s on s.code = p.supplier_code
    where x.request_no = :n and x.status <> 'cancelled' and pl.status <> 'cancelled'
      and p.status not in ('cancelled', 'rejected')
    order by 1, 2, 3
"""


def _invoices_by_order(db: Session, po_nos: list[str]) -> dict[str, str]:
    """Where the supplier's invoices on each order stand, in the Tracker's words (`doc_tree.invoice_words`)."""
    if not po_nos:
        return {}
    bills: dict[str, list[dict[str, Any]]] = {}
    for bill in rows(
        db,
        "select distinct il.po_no, i.no, i.type, i.status from invoice_line il join invoice i on i.no = il.invoice_no "
        "where il.po_no = any(:p)",
        p=po_nos,
    ):
        bills.setdefault(str(bill["po_no"]), []).append(bill)
    return {po_no: invoice_words(found) for po_no, found in bills.items()}


def _iso(value: datetime | date | None) -> str | None:
    return value.isoformat() if value else None


def sourcing_map(db: Session, request_no: str) -> list[dict[str, Any]]:
    """One entry per request line: its RFQ (the latest that is not cancelled) and its purchase orders, each with the
    quantity ordered for this line and the quantity received."""
    lines = rows(
        db,
        "select rl.line_no, coalesce(i.name, rl.free_text) as name, rl.qty, rl.uom, rl.status from request_line rl "
        "left join item i on i.code = rl.item_code where rl.request_no = :n order by rl.line_no",
        n=request_no,
    )
    rfqs: dict[int, dict[str, Any]] = {}
    for rfq in rows(
        db,
        "select l.request_line_no as line_no, q.no, q.status from rfq_line l join rfq q on q.no = l.rfq_no "
        "where l.request_no = :n and q.status <> 'cancelled' order by q.created_at, q.no",
        n=request_no,
    ):
        rfqs[int(rfq["line_no"])] = {"no": rfq["no"], "status": rfq["status"]}  # the latest wins
    orders: dict[int, list[dict[str, Any]]] = {}
    rejected: dict[str, dict[int, Decimal]] = {}  # per order, read once
    found = rows(db, _ORDERS, n=request_no)
    invoiced = _invoices_by_order(db, sorted({str(order["po_no"]) for order in found}))
    for order in found:
        got = order["received_qty"] or ZERO
        if order["po_no"] not in rejected:
            rejected[order["po_no"]] = line_view.rejected_by_line(db, order["po_no"])
        # what was turned away is known per order line: a combined line's share of it is not, so it is left out there
        turned_away = (
            rejected[order["po_no"]].get(int(order["po_line_no"]), ZERO) if order["qty"] == order["line_qty"] else ZERO
        )
        orders.setdefault(int(order["line_no"]), []).append(
            {
                "po_no": order["po_no"],
                "status": order["status"],
                "supplier": order["supplier"],
                "qty": format_qty(order["qty"]),
                "received": format_qty(got),
                "rejected": format_qty(turned_away),
                "to_come": format_qty(max(order["qty"] - got, ZERO)),
                "uom": order["uom"],
                "invoice": invoiced.get(str(order["po_no"]), ""),
            }
        )
    return [
        {
            "line_no": int(line["line_no"]),
            "name": line["name"],
            "qty": format_qty(line["qty"]),
            "uom": line["uom"],
            "status": line["status"],
            "rfq": rfqs.get(int(line["line_no"])),
            "orders": orders.get(int(line["line_no"]), []),
        }
        for line in lines
    ]


def budget_rows(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The budget lines of the stored check: cost centre, budget, spent, held by other requests and orders, this
    request and what is left after it (the figures add up to the budget)."""
    out = []
    for check in checks:
        if check.get("budget") is None:
            continue
        budget, requested = Decimal(check["budget"]), Decimal(check["requested"])
        if check.get("spent") is None:  # a check stored before spent was kept apart: all of it counts as committed
            spent, committed = ZERO, Decimal(check["committed"])
        else:
            spent = Decimal(check["spent"])
            committed = Decimal(check.get("held_by_requests") or 0) + Decimal(check.get("held_by_orders") or 0)
        names = check.get("cost_centre_names") or check.get("cost_centres") or []
        out.append(
            {
                "cost_centre": ", ".join(names) or check.get("location_name") or check.get("holder") or "",
                "scope": "cost_centre" if names else "location",
                "budget": str(round_money(budget)),
                "spent": str(round_money(spent)),
                "committed": str(round_money(committed)),
                "this_request": str(round_money(requested)),
                "available_after": str(left_after(budget, spent, committed, requested)),
                "status": check.get("status"),
            }
        )
    return out


def _level(db: Session, step: dict[str, Any]) -> str:
    """The step's approval level in words: who it is for and the value band of the rule version that routed it."""
    role = step.get("designation") or str(step.get("role") or "").replace("_", " ").capitalize()
    band = approval_rules.band_label(db, "request", step.get("rule_code"), step.get("rule_version"))
    return " · ".join(part for part in (role, band) if part)


def approval_budget(
    db: Session,
    head: dict[str, Any],
    steps: list[dict[str, Any]],
    budget_checks: list[dict[str, Any]],
    *,
    automatic: bool,
    budget_is_now: bool,
) -> dict[str, Any]:
    """Who decided and when, and the budget at that time. `automatic` is true when the system approved it; the reason
    is whatever the decision stored."""
    levels = [
        {
            "level": _level(db, step),
            "approver": step.get("approver_name") or step.get("approver"),
            "stand_in": step.get("delegate_name"),
            "status": step["status"],
            "at": _iso(step.get("acted_at")),
            "comment": step.get("comment") or None,
        }
        for step in steps
    ]
    return {
        "automatic": automatic,
        "reason": head.get("decision_reason") or None,
        "decided_at": _iso(head.get("decided_at")),
        "levels": [] if automatic else levels,
        "budget": {"as_of": "now" if budget_is_now else "approval", "rows": budget_rows(budget_checks)},
    }
